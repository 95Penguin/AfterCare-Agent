"""运行 python3 -m aftercare.demo，回放一次用户改口与请求重试。"""

from .plan import ExchangeOrder, OrderLine, Plan, StaleRevision


def describe(plan: Plan) -> str:
    items = "、".join(f"{name} → {variant}" for name, variant in plan.changes)
    return f"v{plan.revision}  {items}"


def main() -> None:
    customer = "demo-customer"
    order = ExchangeOrder(
        order_id="DEMO-001",
        customer_id=customer,
        lines=(
            OrderLine("机械键盘", "线性轴", ("青轴", "茶轴")),
            OrderLine("温控器", "HomeKit", ("Google Home",)),
        ),
    )
    first = order.propose(customer, {"机械键盘": "青轴", "温控器": "Google Home"}, 0)
    print("初始方案  ", describe(first))
    print("用户改口   温控器不换了，只换键盘。")
    second = order.propose(customer, {"机械键盘": "青轴"}, first.revision)
    print("最新方案  ", describe(second))
    try:
        order.confirm(customer, first.revision)
    except StaleRevision as exc:
        print("旧页确认  ", exc)

    # 假设用户确认 v2 后响应丢失。调用方只能用原版本重新请求。
    order.confirm(customer, second.revision)
    print("确认 v2    模拟响应丢失，正在重试……")
    receipt = order.confirm(customer, second.revision)
    print("查到回执  ", receipt.request_id)
    print("最终申请  ", describe(receipt.plan))


if __name__ == "__main__":
    main()
