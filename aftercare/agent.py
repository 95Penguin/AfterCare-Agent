"""两种规划器共享同一个受限决策协议。没有任何规划器能直接执行确认。"""

import json
import os
import re
from time import monotonic

import httpx

from .domain import POLICY, Decision, Edit, lines


def local_decide(text, orders, plan, trace):
    """演示用中文规则，仅覆盖样例目录，不冒充语义模型。"""
    text = text.strip().strip("。！？?!")
    if text in ("清空方案", "取消全部", "都不换了", "都不要了", "全部取消", "算了"):
        return Decision(kind="clear")
    if text in ("查看方案", "重新核对", "恢复草案"):
        return Decision(kind="review")
    if "政策" in text or "规则" in text:
        return Decision(kind="policy")
    if text in ("查看订单", "查订单", "我的订单", "有哪些订单", "查询订单"):
        trace.append("list_orders")
        return Decision(kind="orders")

    catalog = lines(orders)
    aliases = {"键盘": "K1", "温控器": "T1", "耳机": "H1", "鼠标": "M1"}
    chunks = re.split(r"[，,；;。\n]|然后|还有|以及", text)
    edits = []
    trace.append("list_orders")
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk or chunk in ("等一下", "等等", "帮我", "谢谢"):
            continue
        matches = [v for k, v in aliases.items() if k in chunk]
        if not matches and len(plan) == 1:
            matches = [plan[0]["line"]]
        if len(matches) != 1 or matches[0] not in catalog:
            return Decision(kind="clarify", question="请分别说出商品和操作，多件商品用逗号隔开。")
        line = matches[0]
        _, status, item = catalog[line]
        if "照旧" in chunk or "保持不变" in chunk:
            continue
        if re.search(r"不换|不退|不改|不要换|先别|取消|去掉", chunk):
            edits.append(Edit(line=line, action="remove"))
        elif "退" in chunk:
            edits.append(Edit(line=line, action="return"))
        else:
            choices = sorted(item["options"], key=len, reverse=True)
            target = next((s for s in choices if s.lower() in chunk.lower()), None)
            if not target or "还是" in chunk or "或者" in chunk:
                return Decision(
                    kind="clarify", question=f"{item['name']}要换成什么规格？请查看订单中的可选项。"
                )
            edits.append(
                Edit(
                    line=line, action="modify" if status == "pending" else "exchange", target=target
                )
            )
    return Decision(kind="edit", edits=edits)


def tool(name, description, parameters=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters
            or {"type": "object", "properties": {}, "additionalProperties": False},
        },
    }


TOOLS = [
    tool("list_orders", "查看本会话的订单、规格、库存和价格（分）。"),
    tool("read_plan", "读取用户上轮的方案，可能已暂停。"),
    tool("policy", "查看售后规则。"),
    tool("decide", "结束本轮。输出结构化意图，只能生成待审草案。", Decision.model_json_schema()),
]
SYSTEM = """你是模拟商店的售后规划助手。只通过工具调用完成本轮，最后必须调用 decide。
先 list_orders，涉及之前的方案先 read_plan。不明白规则用 policy。
kind=orders 查单，policy 问规则，clear 明确全部撤销，review 用户要求重新查看现有方案。
kind=edit 时 edits 只写变化的订单行，line 用实际行 ID，exchange 为已送达换货，modify 为待发货改单，
return 为退货，remove 为撤销原草案中某件。target 仅换货和改单时填精确规格。
保留未变项目，尊重用户新意图。识别不清时 kind=clarify 并在 question 中用中文追问。
不能替用户确认、宣称已申请、编造商品或复用历史授权。文字确认也需要用户点击确认按钮。"""


class ModelError(Exception):
    pass


def model_decide(text, state, trace, client=None):
    """OpenAI 兼容的 Chat Completions 工具循环。只发送当前会话，禁止无界重试。"""
    base = os.environ.get("AFTERCARE_BASE_URL", "").rstrip("/")
    model = os.environ.get("AFTERCARE_MODEL")
    key = os.environ.get("AFTERCARE_API_KEY")
    if not base or not model:
        raise ModelError("模型未配置")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    extra = {}
    if base in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
        if not key:
            raise ModelError("缺少模型密钥")
        extra["thinking"] = {"type": "disabled"}
    messages = [{"role": "system", "content": SYSTEM}]
    for event in state["events"][-6:]:
        if event["role"] in ("assistant", "user"):
            messages.append({"role": event["role"], "content": event["text"]})
    messages.append({"role": "user", "content": text})
    read = {"list_orders": state["orders"], "read_plan": state["plan"], "policy": POLICY}
    start = monotonic()
    for _ in range(6):
        remaining = 45 - (monotonic() - start)
        if remaining <= 0:
            break
        response = (client or httpx).post(
            base + "/chat/completions",
            headers=headers,
            timeout=min(remaining, 20),
            json={
                **extra,
                "model": model,
                "messages": messages,
                "tools": TOOLS,
                "tool_choice": "auto",
                "temperature": 0,
                "max_tokens": 600,
            },
        )
        response.raise_for_status()
        body = response.json()
        usage = body.get("usage") or {}
        trace.append(f"LLM · {usage.get('total_tokens', '?')} tokens")
        calls = body["choices"][0]["message"].get("tool_calls") or []
        if not calls or len(calls) > 5:
            raise ModelError("模型未按工具协议响应")
        messages.append({"role": "assistant", "content": None, "tool_calls": calls})
        for call in calls:
            name = call["function"]["name"]
            if name not in read and name != "decide":
                raise ModelError("未知工具")
            trace.append(name)
            if name == "decide":
                if len(calls) != 1:
                    raise ModelError("请单独提交决策")
                return Decision.model_validate_json(call["function"]["arguments"])
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(read[name], ensure_ascii=False),
                }
            )
    raise ModelError("超过本轮工具预算")
