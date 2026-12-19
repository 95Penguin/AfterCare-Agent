"""短事务保存会话状态和回执，模型等待期间不持有数据库锁。"""

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from . import memory
from .agent import ModelError
from .catalog import action_label, mentioned, order_summary, recommend
from .constraints import alternative, enforce_budget
from .domain import POLICY, Decision, describe, lines, quote, revise, sample_orders
from .local import control, local_decide
from .trace import Trace, step


class Conflict(Exception):
    """过期版本或已暂停的草案。"""


class Missing(Exception):
    """会话不存在。"""


def dump(value):
    return json.dumps(value, ensure_ascii=False)


def event(state, role, text, trace=None, *, private=False):
    state["events"].append(
        {
            "role": role,
            "text": text,
            "revision": state["revision"],
            "time": int(time.time()),
            "trace": list(trace or []),
            **({"private": True} if private else {}),
            **({"phase": state["phase"], "plan": state["plan"]} if role == "assistant" else {}),
            **(
                {"steps": trace.steps, "metrics": trace.metrics()}
                if isinstance(trace, Trace)
                else {}
            ),
        }
    )


def apply_decision(state, decision, trace, was_ready, text, recalled):
    orders = state["orders"]
    state["phase"] = "paused" if state["plan"] else "idle"
    if decision.kind == "clear":
        state["plan"] = []
        state["phase"] = "idle"
        return "已撤销待确认方案。已受理的申请不受影响。"
    if decision.kind == "clarify":
        return decision.question or "请再说明商品、操作和目标规格。"
    if decision.kind in ("orders", "policy", "recommend"):
        if was_ready:
            state["phase"] = "ready"
        if decision.kind == "policy":
            step(trace, "policy", result={"rules": POLICY})
            return POLICY
        if decision.kind == "recommend":
            if recalled:
                step(trace, "memory", result={"preferences": recalled})
            return recommend(text, orders, recalled, trace, state.get("focus"))
        answer = order_summary(orders)
        step(trace, "orders", result={"summary": answer})
        return answer
    trace.append("validate_plan")
    if decision.kind == "review":
        if not state["plan"]:
            return "还没有待核对的方案。"
        updated = quote(orders, {r["line"]: r for r in state["plan"]})
    else:
        # 暂停中的旧草案只能显式重新核对，新的编辑不能悄悄复活旧商品。
        updated = revise(state["plan"] if was_ready else [], decision.edits, orders)
    enforce_budget(updated, text, trace)
    step(trace, "validate_plan", result={"plan": updated})
    state["plan"] = updated
    state["phase"] = "ready" if updated else "idle"
    if not updated:
        return "已移除全部待办商品。"
    return f"请核对以下申请：{describe(updated)}。\n同一订单只能申请一次，确认前仍可修改。"


class Service:
    def __init__(self, path, planner=None):
        self.path = Path(path)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        self.planner = planner
        with self.transaction() as db:
            memory.init(db)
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

    def create(self, orders=None, *, previous_sid=None):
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
            profile = memory.new_profile()
            if previous_sid:
                previous = self.load(db, previous_sid)
                if "profile" not in previous:
                    previous["profile"] = profile
                    self.save(db, previous_sid, previous)
                profile = previous["profile"]
            state["profile"] = profile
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
            profile = state.pop("profile", None)
            state["memories"] = memory.preferences(db, profile) if profile else []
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
        trace = Trace()
        with self.transaction() as db:
            state = self.load(db, sid, expected)
            profile = state.setdefault("profile", memory.new_profile())
            was_ready = state["phase"] == "ready"
            state["revision"] = expected + 1
            managed = memory.handle(db, profile, text)
            if managed is not None:
                # Preference commands are local. A rejected value must not enter chat history.
                event(
                    state,
                    "user",
                    "偏好设置" if managed.startswith("未保存") else text,
                    private=True,
                )
                if state["phase"] == "thinking":
                    state["phase"] = "paused" if state["plan"] else "idle"
                step(trace, "memory", result={"count": len(memory.preferences(db, profile))})
                trace.append("memory")
                event(state, "assistant", managed, trace, private=True)
            else:
                # Commit revocation before inference. A crash here must leave nothing executable.
                state["phase"] = "thinking"
                event(state, "user", text)
                focus = state.get("focus")
                named = mentioned(text, state["orders"])
                query = text
                if not named and focus in lines(state["orders"]):
                    query = lines(state["orders"])[focus][2]["name"] + text
                recalled = memory.recall(db, profile, query)
            self.save(db, sid, state)
        if managed is not None:
            return self.get(sid)
        try:
            command = control(text)
            reason = ""
            branch = alternative(text, state["orders"], named, trace)
            if command:
                decision = Decision(kind=command)
            elif self.planner:
                # Allowlist context; do not put session/profile identifiers in model requests.
                context = {
                    "orders": state["orders"],
                    "plan": state["plan"],
                    "focus": focus,
                    "events": [
                        {"role": e["role"], "text": e["text"]}
                        for e in state["events"][:-1]
                        if not e.get("private")
                    ][-6:],
                    "editable": was_ready,
                }
                decision = self.planner(text, context, trace)
            else:
                decision = local_decide(text, state["orders"], state["plan"], trace, focus)
            if branch and decision.kind in ("edit", "clarify"):
                edit, reason = branch
                if all(item.line == edit.line for item in decision.edits):
                    decision = Decision(kind="edit", edits=[edit])
                else:
                    reason = ""
                    decision = Decision(
                        kind="clarify", question="备选规格中涉及其他商品，请再确认需要处理的商品。"
                    )
            trace.append(decision.kind)
            if not self.planner or command:
                step(
                    trace,
                    "decide",
                    args={
                        "kind": decision.kind,
                        "edits": [action_label(e) for e in decision.edits],
                    },
                )
            try:
                message = reason + apply_decision(state, decision, trace, was_ready, text, recalled)
            except ValueError as exc:
                trace.append("invalid_selection")
                step(trace, "validate_plan", status="blocked", result={"reason": str(exc)})
                message = str(exc)
            if decision.kind == "clear":
                state["focus"] = None
            elif len(named) == 1:
                state["focus"] = named[0]
            elif len(state["plan"]) == 1:
                state["focus"] = state["plan"][0]["line"]
            elif len(named) > 1:
                state["focus"] = None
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
            if isinstance(exc, httpx.HTTPStatusError):
                code = f"http_{exc.response.status_code}"
            elif isinstance(exc, ModelError):
                code = str(exc)
            else:
                code = type(exc).__name__
            step(trace, "model", status="error", result={"code": code})
            state["phase"] = "paused" if state["plan"] else "idle"
            if code in ("http_401", "http_403", "not_configured"):
                message = "模型服务未通过授权，请检查本机配置。"
            elif code in ("http_429", "http_503") or isinstance(exc, httpx.RequestError):
                message = "模型服务暂时不可用，请稍后重试。"
            else:
                message = "我没能可靠地识别这次操作。请分开说明每件商品和目标规格。"
            message += "本轮没有提交申请。"
        if state["phase"] == "paused":
            message += " 旧方案已暂停。请重述全部需求，或点「重新核对」恢复旧草案。"
        trace.append(f"{trace.metrics()['ms']} ms")
        event(state, "assistant", message, trace, private=bool(recalled and "recommend" in trace))
        with self.transaction() as db:
            fresh = self.load(db, sid, expected + 1)
            # Never overwrite a newer order snapshot if inventory changed during inference.
            state["orders"] = fresh["orders"]
            self.save(db, sid, state)
        return self.get(sid)

    def confirm(self, sid, revision):
        """在同一事务内完成报价核对、订单关闭与回执插入。"""
        trace = Trace()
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
                trace.append("quote_changed")
                step(trace, "check_quote", status="blocked", result={"reason": "quote_changed"})
                event(
                    state,
                    "assistant",
                    "库存、价格或订单状态有变化，请重新核对。",
                    trace,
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
                state.update(phase="idle", plan=[], focus=None)
                trace.extend(["check_quote", "commit"])
                step(trace, "check_quote", result={"items": len(plan)})
                step(trace, "commit", result={"receipt": receipt["id"], "items": plan})
                event(
                    state,
                    "assistant",
                    f"申请已受理 · {describe(plan)}。回执 {receipt['id']}",
                    trace,
                )
                self.save(db, sid, state)
                return receipt
        raise Conflict("报价已失效，未提交。请重新核对。")
