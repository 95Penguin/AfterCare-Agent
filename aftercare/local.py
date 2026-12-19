"""Transparent control commands and a deterministic baseline for the demo catalog."""

import re

from .catalog import catalog_rows, mentioned
from .constraints import ceiling, named_options
from .domain import Decision, Edit, lines
from .trace import step


def control(text):
    """Only explicit UI commands bypass the planner in both modes."""
    return {
        "清空方案": "clear",
        "重新核对": "review",
        "查看订单": "orders",
        "售后政策": "policy",
    }.get(text.strip())


def local_decide(text, orders, plan, trace, focus=None):
    """演示用中文规则，保留与模型相同的输出协议。"""
    text = text.strip().strip("。！？?!")
    command = control(text)
    if command:
        return Decision(kind=command)
    if text in ("取消全部", "都不换了", "都不要了", "全部取消", "算了"):
        return Decision(kind="clear")
    if text in ("查看方案", "恢复草案"):
        return Decision(kind="review")
    if "政策" in text or "规则" in text:
        return Decision(kind="policy")
    if re.search("推荐|什么轴|安静|办公室|噪声|太吵|有什么规格|有哪几种|怎么选|可选", text):
        return Decision(kind="recommend")

    trace.append("list_orders")
    step(trace, "list_orders", result={"items": catalog_rows(orders)})
    if (
        "订单" in text
        and re.search("看|查|列出|哪些|我的", text)
        and not re.search("退|换|改|取消", text)
    ):
        return Decision(kind="orders")
    catalog = lines(orders)
    # “只换机械键盘，换成茶轴” keeps the subject in the next clause.
    text = re.sub(r"(?<=键盘)[，,]\s*(?=换成|改成)", "", text)
    chunks = re.split(r"[，,；;。\n]|然后|还有|以及", text)
    edits = []
    for chunk in chunks:
        chunk = chunk.strip()
        if (
            not chunk
            or (
                ceiling(chunk) is not None
                and not mentioned(chunk, orders)
                and not re.search("换|改|退", chunk)
            )
            or chunk in ("等一下", "等一等", "等等", "帮我", "谢谢")
        ):
            continue
        matches = mentioned(chunk, orders)
        if not matches and re.search(r"轴|颜色|色|换成|改成|退货|不换|不退|不改", chunk):
            if focus and focus in catalog:
                matches = [focus]
            elif len(plan) == 1:
                matches = [plan[0]["line"]]
        if len(matches) != 1:
            return Decision(
                kind="clarify", question="要处理哪件商品？请告诉我商品和操作，多件用逗号隔开。"
            )
        line = matches[0]
        _, status, item = catalog[line]
        if "照旧" in chunk or "保持不变" in chunk:
            continue
        if re.search(r"不换|不退|不改|不要换|先别|取消|去掉", chunk):
            edits.append(Edit(line=line, action="remove"))
        elif "退" in chunk:
            edits.append(Edit(line=line, action="return"))
        else:
            found = named_options(chunk, item)
            if len(found) != 1:
                return Decision(
                    kind="clarify",
                    question=f"{item['name']}要换成哪种规格？可选："
                    + "、".join(k for k, v in item["options"].items() if v is not None),
                )
            edits.append(
                Edit(
                    line=line,
                    action="modify" if status == "pending" else "exchange",
                    target=found[0],
                )
            )
    if not edits:
        return Decision(kind="clarify", question="要修改哪件商品，还是查看当前方案？")
    return Decision(kind="edit", edits=edits)
