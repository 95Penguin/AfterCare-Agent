"""订单与规则。价格使用整数分，目录只列同一件商品允许更换的规格。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ACTIONS = {"exchange": "换货", "return": "退货", "modify": "改单"}
STATUS = {"delivered": "已送达", "pending": "待发货", "requested": "已受理"}
POLICY = (
    "已送达的商品可申请退货或同品换规格，待发货商品可修改规格。"
    "每单只受理一次，同单商品需一起确认且操作类型一致。退货金额按原价估算。"
    "确认仅创建模拟申请，不扣款、不退款。"
)


def sample_orders():
    def item(name, current, price, **choices):
        return {"name": name, "current": current, "price": price, "options": choices}

    return {
        "AC-1024": {
            "status": "delivered",
            "items": {
                "K1": item(
                    "机械键盘", "红轴", 36900, 青轴=36900, 茶轴=38900, 静音茶轴=40900, 静音红轴=None
                ),
                "T1": item("温控器", "HomeKit", 21900, **{"Google Home": 22900}),
            },
        },
        "AC-1025": {
            "status": "delivered",
            "items": {"H1": item("无线耳机", "雾灰", 49900, 黑色=49900, 白色=49900)},
        },
        "AC-1026": {
            "status": "pending",
            "items": {"M1": item("鼠标", "黑色", 13900, 白色=13900, 蓝色=14900)},
        },
    }


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    line: str = Field(min_length=1, max_length=60)
    action: Literal["exchange", "return", "modify", "remove"]
    target: str = Field(default="", max_length=120)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["edit", "clear", "clarify", "orders", "policy", "review", "recommend"]
    edits: list[Edit] = Field(default_factory=list, max_length=20)
    question: str = Field(default="", max_length=240)


def lines(orders):
    return {
        key: (oid, order["status"], item)
        for oid, order in orders.items()
        for key, item in order["items"].items()
    }


def quote(orders, changes):
    """将意图重新映射到当前订单。所有字段和金额以本地目录为准。"""
    catalog = lines(orders)
    result, actions = [], {}
    for line, change in changes.items():
        action, target = change["action"], change["target"]
        if line not in catalog or action not in ACTIONS:
            raise ValueError("请核对商品和业务类型。")
        oid, status, item = catalog[line]
        name = item["name"]
        if status == "requested":
            raise ValueError(f"{oid} 已受理，请查看回执。")
        if status != ("pending" if action == "modify" else "delivered"):
            raise ValueError(f"{name}当前为{STATUS[status]}，不支持{ACTIONS[action]}。")
        if actions.setdefault(oid, action) != action:
            raise ValueError("同一订单暂不支持混合退换，请统一处理方式。")
        if action == "return":
            if target:
                raise ValueError("退货不需要目标规格。")
            new_price = 0
        else:
            new_price = item["options"].get(target)
            if new_price is None:
                available = "、".join(k for k, v in item["options"].items() if v is not None)
                raise ValueError(
                    f"{name}暂不支持所选规格。可选 {available or '暂无'}，请重新选择。"
                )
        result.append(
            {
                "order": oid,
                "line": line,
                "name": name,
                "current": item["current"],
                "action": action,
                "target": target,
                "delta": new_price - item["price"],
            }
        )
    return result


def revise(previous, edits, orders):
    """按订单行增量修改。整批失败时由调用方保留旧内容并冻结旧授权。"""
    changes = {row["line"]: row for row in previous}
    if not edits or len({edit.line for edit in edits}) != len(edits):
        raise ValueError("请为每件商品指定一个明确的操作。")
    for edit in edits:
        if edit.action == "remove":
            if edit.line not in changes:
                raise ValueError("当前草案中没有这件商品，已暂停提交。")
            del changes[edit.line]
        else:
            changes[edit.line] = edit.model_dump()
    return quote(orders, changes)


def describe(plan):
    return "；".join(
        r["name"] + ACTIONS[r["action"]] + (f" → {r['target']}" if r["target"] else "")
        for r in plan
    )
