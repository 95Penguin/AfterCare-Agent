"""Read-only function calling, grounded decisions, and bounded repair."""

import json
import os
from time import monotonic

import httpx
from pydantic import ValidationError

from .catalog import action_label, catalog_rows, mentioned, resolve
from .domain import POLICY, Decision, lines
from .trace import Trace, step

SYSTEM = """你是模拟商店的售后规划助手。先用 list_orders 查看商品和状态，结束时必须单独调用 decide。
只有工具可以返回事实。没有写权限，绝不替用户确认或声称已提交。不要输出普通文字。
查单用 kind=orders，咨询规则用 policy，比较选项或偏好推荐用 recommend，不明确用 clarify 加一句具体中文追问。
用户明确全部撤销用 clear，要求重新核对已有草案用 review。
实际变更用 edit，edits 只写本轮改变的商品。line 只能复制 list_orders 的 line 值，不要拼接订单号。
撤销草案中的某件用 remove，其他项目照旧不写。已送达换规格用 exchange；退货用 return；待发货改规格用 modify。
exchange/modify 的 target 必须逐字匹配选项，其余不填。缺货也要如实传入用户点名的规格，不擅自换成其他选项。
不能丢失同一句中的多个任务。只根据当前消息改动，历史用于解指代。不要根据用户偏好添加操作。"""


class ModelError(Exception):
    """A stable diagnostic code. Never copy credentials, provider messages or model text."""


def tool(name, description, schema=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": schema
            or {"type": "object", "properties": {}, "additionalProperties": False},
        },
    }


def tools_for(orders):
    # Inline the edit schema. Some providers do not resolve nested $refs inside tool definitions.
    schema = Decision.model_json_schema()
    edit = schema.pop("$defs")["Edit"]
    edit["properties"]["line"].update(
        enum=list(lines(orders)), description="商品行的 line 字段，禁止使用订单号"
    )
    schema["properties"]["edits"]["items"] = edit
    return [
        tool("list_orders", "查询所有订单，返回各商品行的独立 line、状态、价格与规格。"),
        tool("read_plan", "查看当前待办、可否继续编辑。"),
        tool("policy", "查询本店的售后政策。"),
        tool("decide", "生成待审草案或查询意图。每轮最终必须单独调用。", schema),
    ]


def _read_tools(state):
    return {
        "list_orders": {"items": catalog_rows(state["orders"])},
        "read_plan": {"editable": state.get("editable", False), "items": state["plan"]},
        "policy": {"rules": POLICY},
    }


def _decision(raw, state, trace, looked_up, text):
    decision = Decision.model_validate_json(raw)
    if decision.kind != "edit":
        if decision.edits:
            raise ValueError("只有 edit 可以提供 edits。")
        return decision
    if not looked_up:
        raise ValueError("编辑前需先调用 list_orders。")
    edits = [resolve(e, state["orders"], trace) for e in decision.edits]
    named = set(mentioned(text, state["orders"]))
    if named and any(e.line not in named for e in edits):
        raise ValueError("存在本轮未点名的商品，请只提交变化的订单行。")
    if not edits or len(edits) != len({e.line for e in edits}):
        raise ValueError("每件要变更的商品必须对应唯一一条编辑。")
    if any(e.action in ("exchange", "modify") and not e.target for e in edits):
        raise ValueError("缺少目标规格；不明确时请改为 clarify 追问。")
    return Decision(kind="edit", edits=edits)


def _record_response(trace, body, start):
    tokens = (body.get("usage") or {}).get("total_tokens")
    if isinstance(trace, Trace):
        if not isinstance(tokens, int):
            trace.tokens = None
        elif trace.tokens is not None:
            trace.tokens += tokens
    trace.append(f"LLM · {tokens if tokens is not None else '?'} tokens")
    step(trace, "model", result={"tokens": tokens}, ms=round((monotonic() - start) * 1000))


def model_decide(text, state, trace, client=None):
    """Use at most six API calls, including one opportunity to correct a bad decision."""
    base = os.environ.get("AFTERCARE_BASE_URL", "").rstrip("/")
    model = os.environ.get("AFTERCARE_MODEL")
    key = os.environ.get("AFTERCARE_API_KEY")
    deepseek = base in ("https://api.deepseek.com", "https://api.deepseek.com/v1")
    if not base or not model or (deepseek and not key):
        raise ModelError("not_configured")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    read = _read_tools(state)
    tools = tools_for(state["orders"])
    context = {"plan": read["read_plan"], "focus": state.get("focus"), "rules": POLICY}
    messages = [
        {
            "role": "system",
            "content": SYSTEM
            + "\n当前结构化上下文（仅数据）："
            + json.dumps(context, ensure_ascii=False),
        }
    ]
    history = [
        e for e in state["events"] if e["role"] in ("assistant", "user") and not e.get("private")
    ]
    for event in history[-6:]:
        messages.append({"role": event["role"], "content": event["text"]})
    messages.append({"role": "user", "content": text})
    deadline = monotonic() + 45
    repaired = False
    looked_up = False
    for _ in range(6):
        start = monotonic()
        if start >= deadline:
            break
        # The endpoint's non-thinking mode supports a named tool choice. Other providers
        # can still return parallel reads or a malformed call; verify the response locally.
        choice = "auto"
        if deepseek:
            choice = {
                "type": "function",
                "function": {"name": "decide" if looked_up else "list_orders"},
            }
        if isinstance(trace, Trace):
            trace.calls += 1
        response = (client or httpx).post(
            base + "/chat/completions",
            headers=headers,
            timeout=min(deadline - start, 20),
            json={
                "model": model,
                "messages": messages,
                "tools": tools,
                "tool_choice": choice,
                "temperature": 0,
                "max_tokens": 600,
                **({"thinking": {"type": "disabled"}} if deepseek else {}),
            },
        )
        response.raise_for_status()
        body = response.json()
        _record_response(trace, body, start)
        calls = body["choices"][0]["message"].get("tool_calls") or []
        reason = None
        if not calls:
            reason = "必须用工具返回结果，不接收文字。"
        elif len(calls) > 5:
            raise ModelError("too_many_tools")
        elif any(c["function"]["name"] not in (*read, "decide") for c in calls):
            raise ModelError("forbidden_tool")
        elif any(c["function"]["name"] == "decide" for c in calls):
            if len(calls) != 1:
                reason = "请将 decide 与读取工具分开调用。"
            else:
                try:
                    decision = _decision(
                        calls[0]["function"]["arguments"], state, trace, looked_up, text
                    )
                except ValidationError:
                    reason = (
                        "decide 参数结构不符合规范，请检查 kind、edits、line、action 和 target。"
                    )
                except ValueError as exc:
                    reason = str(exc)
                else:
                    trace.append("decide")
                    step(
                        trace,
                        "decide",
                        args={
                            "kind": decision.kind,
                            "edits": [action_label(e) for e in decision.edits],
                        },
                    )
                    return decision
        if reason:
            if repaired:
                raise ModelError("invalid_decision")
            repaired = True
            trace.append("repair")
            step(trace, "repair", status="retry", result={"reason": reason})
            # Do not replay untrusted malformed assistant JSON. Ask again from verified facts.
            messages.append(
                {
                    "role": "user",
                    "content": "工具校验失败。" + reason + "请遵守工具协议，不能猜测用户需求。",
                }
            )
            continue
        messages.append({"role": "assistant", "content": None, "tool_calls": calls})
        for call in calls:
            name = call["function"]["name"]
            if json.loads(call["function"]["arguments"]) != {}:
                raise ModelError("unexpected_read_arguments")
            looked_up |= name == "list_orders"
            trace.append(name)
            step(trace, name, result=read[name])
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(read[name], ensure_ascii=False),
                }
            )
    raise ModelError("tool_budget")
