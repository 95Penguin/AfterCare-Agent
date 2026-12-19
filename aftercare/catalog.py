"""Grounding and recommendations for the small, simulated catalog."""

import re

from .constraints import ceiling, norm
from .domain import ACTIONS, STATUS, lines
from .trace import step

# Attributes of the demo products only. No inference about an actual manufacturer's switches.
SOUND = {"青轴": "清脆", "茶轴": "轻段落", "静音茶轴": "安静", "静音红轴": "安静"}


def catalog_rows(orders):
    return [
        {
            "line": key,
            "order": oid,
            "name": item["name"],
            "status": status,
            "current": item["current"],
            "options_cents": item["options"],
            "price_cents": item["price"],
        }
        for key, (oid, status, item) in lines(orders).items()
    ]


def mentioned(text, orders):
    """Identify explicitly mentioned order lines; never pick between two matching orders."""
    return [
        key
        for key, (_, _, item) in lines(orders).items()
        if item["name"] in text or item["name"].removeprefix("机械").removeprefix("无线") in text
    ]


def resolve(edit, orders, trace):
    """Only fix a lossless alias. A supplied order prefix must match the actual owner."""
    catalog = lines(orders)
    raw = edit.line.strip()
    prefix, sep, short = raw.rpartition("/")
    matches = [
        key
        for key, (oid, _, item) in catalog.items()
        if norm(short) in (norm(key), norm(item["name"])) and (not sep or norm(prefix) == norm(oid))
    ]
    if len(matches) != 1:
        raise ValueError("商品行标识无效或有歧义，请使用 list_orders 返回的 line 字段。")
    key = matches[0]
    options = catalog[key][2]["options"]
    target = edit.target.strip()
    if edit.action in ("return", "remove") and target:
        raise ValueError("撤销和退货必须省略目标规格。")
    if target:
        candidates = [opt for opt in options if norm(opt) == norm(target)]
        if len(candidates) != 1:
            raise ValueError("目标规格不在商品目录中，请使用所选行列出的规格或追问。")
        target = candidates[0]
    if edit.line != key or edit.target != target:
        step(trace, "normalize", args={"line": raw}, result={"line": key, "target": target})
    return edit.model_copy(update={"line": key, "target": target})


def order_summary(orders):
    return "\n".join(
        f"{oid} · {STATUS[order['status']]}　"
        + "、".join(f"{i['name']}（{i['current']}）" for i in order["items"].values())
        for oid, order in orders.items()
    )


def recommend(text, orders, memories, trace, focus=None):
    choices = mentioned(text, orders)
    if not choices and focus:
        choices = [focus]
    if len(choices) != 1 or choices[0] not in lines(orders):
        return "想比较哪件商品的规格？请告诉我商品名。"
    key = choices[0]
    oid, status, item = lines(orders)[key]
    if status == "requested":
        return f"{oid} 已受理，请查看回执。"
    pref = {m["key"]: m["value"] for m in memories}
    explicit = ceiling(text)
    budget = (
        str(explicit // 100) if explicit is not None else pref.get("budget", "").removesuffix("元")
    )
    quiet = bool(re.search("安静|静音|办公室|噪声|太吵", text))
    sound = "安静" if quiet else ("清脆" if "清脆" in text else pref.get("keyboard_sound"))
    color = next((s for s in ("白色", "黑色", "蓝色") if s in text), pref.get("color"))
    relevant_sound = sound if "键盘" in item["name"] else None
    variants, unavailable = [], []
    for option, cents in item["options"].items():
        if cents is None:
            unavailable.append(option)
            continue
        delta = cents - item["price"]
        if budget and delta > int(budget) * 100:
            continue
        if relevant_sound and SOUND.get(option) != relevant_sound:
            continue
        if color and "键盘" not in item["name"] and color in item["options"] and option != color:
            continue
        variants.append((delta, option))
    variants.sort()
    step(
        trace,
        "recommend",
        args={"line": key, "budget_yuan": budget or None, "sound": relevant_sound},
        result={"available": [name for _, name in variants], "sold_out": unavailable},
    )
    details = []
    for delta, name in variants:
        amount = (
            f"补 {delta / 100:g} 元"
            if delta > 0
            else ("无差价" if not delta else f"退 {-delta / 100:g} 元")
        )
        details.append(f"{name}（{SOUND.get(name, '现货')}，{amount}）")
    constraints = "、".join(
        filter(None, [relevant_sound, f"最多补 {budget} 元" if budget else None])
    )
    intro = f"按{constraints}筛选，" if constraints else ""
    suggestion = "、".join(details) if details else "暂无匹配规格。可调整条件或查询退货政策"
    stock = f"{'、'.join(unavailable)}暂时缺货。" if unavailable else ""
    return f"{intro}{item['name']}可选方案：{suggestion}。{stock}需要办理的话，请指定商品和规格。"


def action_label(edit):
    return {"line": edit.line, "action": ACTIONS.get(edit.action, "撤销"), "target": edit.target}
