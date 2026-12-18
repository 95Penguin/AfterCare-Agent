"""短事务保存会话状态和回执，模型等待期间不持有数据库锁。"""

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from .agent import ModelError, local_decide
from .domain import POLICY, STATUS, describe, quote, revise, sample_orders


class Conflict(Exception):
    """过期版本或已暂停的草案。"""


class Missing(Exception):
    """会话不存在。"""


def dump(value):
    return json.dumps(value, ensure_ascii=False)


def event(state, role, text, trace=None):
    state["events"].append(
        {
            "role": role,
            "text": text,
            "revision": state["revision"],
            "time": int(time.time()),
            "trace": trace or [],
        }
    )


def apply_decision(state, decision, trace, was_ready):
    orders = state["orders"]
    state["phase"] = "paused" if state["plan"] else "idle"
    if decision.kind == "clear":
        state["plan"] = []
        state["phase"] = "idle"
        return "已撤销待确认方案。已受理的申请不受影响。"
    if decision.kind == "clarify":
        return decision.question or "请再说明商品、操作和目标规格。"
    if decision.kind in ("orders", "policy"):
        if was_ready:
            state["phase"] = "ready"
        if decision.kind == "policy":
            return POLICY
        return "；".join(
            f"{oid} · {STATUS[o['status']]} · " + "、".join(i["name"] for i in o["items"].values())
            for oid, o in orders.items()
        )
    trace.append("validate_plan")
    if decision.kind == "review":
        if not state["plan"]:
            return "还没有待核对的方案。"
        updated = quote(orders, {r["line"]: r for r in state["plan"]})
    else:
        # 暂停中的旧草案只能显式重新核对，新的编辑不能悄悄复活旧商品。
        updated = revise(state["plan"] if was_ready else [], decision.edits, orders)
    state["plan"] = updated
    state["phase"] = "ready" if updated else "idle"
    if not updated:
        return "已移除全部待办商品。"
    return f"请核对全部项目。{describe(updated)}。确认后每个订单只能申请一次。"


class Service:
    def __init__(self, path, planner=None):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        self.planner = planner
        with self.transaction() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, state TEXT NOT NULL)"
            )
            db.execute("""CREATE TABLE IF NOT EXISTS receipts (
                        session TEXT, revision INTEGER, id TEXT UNIQUE, payload TEXT NOT NULL,
                        PRIMARY KEY(session,revision))""")

    @contextmanager
    def transaction(self, write=True):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def create(self, orders=None):
        sid = secrets.token_urlsafe(24)
        state = {
            "orders": sample_orders() if orders is None else orders,
            "plan": [],
            "phase": "idle",
            "revision": 0,
            "events": [],
            "mode": "模型" if self.planner else "离线规则",
        }
        event(state, "assistant", "你好，想处理哪件商品？可以一起说，也可以先查看订单。")
        with self.transaction() as db:
            db.execute("INSERT INTO sessions VALUES (?,?)", (sid, dump(state)))
        return sid

    @staticmethod
    def load(db, sid, expected=None):
        row = db.execute("SELECT state FROM sessions WHERE id=?", (sid,)).fetchone()
        if row is None:
            raise Missing("会话不存在，请新建演示。")
        state = json.loads(row[0])
        if expected is not None and state["revision"] != expected:
            raise Conflict("方案已变化，请刷新后核对最新版本。")
        return state

    @staticmethod
    def save(db, sid, state):
        db.execute("UPDATE sessions SET state=? WHERE id=?", (dump(state), sid))

    def get(self, sid):
        with self.transaction(False) as db:
            state = self.load(db, sid)
            state["receipts"] = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM receipts WHERE session=? ORDER BY revision DESC", (sid,)
                )
            ]
            state["mode"] = "模型" if self.planner else "离线规则"
            return state

    def turn(self, sid, expected, text):
        text = text.strip()
        if not text:
            raise ValueError("请填写消息。")
        # 每一条新消息先撤销旧版确认权限。即使推理超时或进程中断也不能执行旧版。
        with self.transaction() as db:
            state = self.load(db, sid, expected)
            was_ready = state["phase"] == "ready"
            state.update(revision=expected + 1, phase="thinking")
            event(state, "user", text)
            self.save(db, sid, state)
        trace = []
        start = time.monotonic()
        try:
            if text in ("清空方案", "重新核对", "查看订单", "售后政策") or not self.planner:
                decision = local_decide(text, state["orders"], state["plan"], trace)
            else:
                context = {**state, "events": state["events"][:-1]}
                decision = self.planner(text, context, trace)
            trace.append(decision.kind)
            try:
                message = apply_decision(state, decision, trace, was_ready)
            except ValueError as exc:
                trace.append("invalid_selection")
                message = str(exc)
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            httpx.HTTPError,
            ModelError,
        ) as exc:
            trace.append(type(exc).__name__)
            state["phase"] = "paused" if state["plan"] else "idle"
            message = "本轮未能生成有效方案。请检查模型配置或重新说明需求。"
        if state["phase"] == "paused":
            message += " 旧方案已暂停。请重述全部需求，或点「重新核对」恢复旧草案。"
        trace.append(f"{round((time.monotonic() - start) * 1000)} ms")
        event(state, "assistant", message, trace)
        with self.transaction() as db:
            self.load(db, sid, expected + 1)  # 丢弃晚到的模型响应
            self.save(db, sid, state)
        return self.get(sid)

    def confirm(self, sid, revision):
        """在同一事务内完成报价核对、订单关闭与回执插入。"""
        with self.transaction() as db:
            row = db.execute(
                "SELECT payload FROM receipts WHERE session=? AND revision=?", (sid, revision)
            ).fetchone()
            if row:
                return json.loads(row[0])
            state = self.load(db, sid, revision)
            plan = state["plan"]
            if not plan or state["phase"] != "ready":
                raise Conflict("没有可提交的方案，请重新核对。")
            try:
                refreshed = quote(state["orders"], {r["line"]: r for r in plan})
            except ValueError:
                refreshed = None
            if refreshed != plan:
                state["phase"] = "paused"
                event(
                    state,
                    "assistant",
                    "库存、价格或订单状态有变化，请重新核对。",
                    ["quote_changed"],
                )
                self.save(db, sid, state)
            else:
                receipt = {"id": secrets.token_hex(8), "revision": revision, "items": plan}
                db.execute(
                    "INSERT INTO receipts VALUES(?,?,?,?)",
                    (sid, revision, receipt["id"], dump(receipt)),
                )
                for item in plan:
                    state["orders"][item["order"]]["status"] = "requested"
                state.update(phase="idle", plan=[])
                event(
                    state,
                    "assistant",
                    f"申请已受理 · {describe(plan)}。回执 {receipt['id']}",
                    ["check_quote", "commit"],
                )
                self.save(db, sid, state)
                return receipt
        raise Conflict("报价已失效，未提交。请重新核对。")
