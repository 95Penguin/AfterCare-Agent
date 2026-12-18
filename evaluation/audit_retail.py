"""Audit a local copy of tau2 retail tasks.json and create an evaluation-only manifest.

Source: https://raw.githubusercontent.com/sierra-research/tau2-bench/main/data/tau2/domains/retail/tasks.json
Run with Python 3.11+ using only the standard library. The model must not read this output.
"""

import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

OPS = {
    "exchange_delivered_order_items": "换货",
    "modify_pending_order_items": "修改待处理订单商品",
    "return_delivered_order_items": "退货",
}
READ = {
    "get_order_details",
    "get_user_details",
    "get_product_details",
    "find_user_id_by_email",
    "find_user_id_by_name_zip",
    "get_item_details",
    "calculate",
}


def audit(tasks):
    rows, relevant, multi = [], 0, 0
    for task in tasks:
        actions = task["evaluation_criteria"]["actions"] or []
        edits = [a for a in actions if a["name"] in OPS]
        relevant += bool(edits)
        multi += any(len(a["arguments"]["item_ids"]) > 1 for a in edits)
        if len(edits) != 1 or any(a["name"] not in READ | OPS.keys() for a in actions):
            continue
        op = edits[0]
        args = op["arguments"]
        rows.append((task["id"], args["order_id"], OPS[op["name"]], len(args["item_ids"])))
    print(
        f"总计 {len(tasks)}，含目标动作 {relevant}，含多件目标动作 {multi}，单次目标写入且其余仅查询/计算 {len(rows)}"
    )
    return rows


def create_manifest(rows):
    # Stable ordering independent of the input file order. Keep the known demo in development.
    orders = sorted({r[1] for r in rows}, key=lambda s: hashlib.sha256(s.encode()).hexdigest())
    demo = next(r[1] for r in rows if str(r[0]) == "0")
    orders.remove(demo)
    orders.insert(0, demo)
    groups = {o: f"G{i:02d}" for i, o in enumerate(orders, 1)}

    # Match about a third of each action and of each single/multi-item stratum.
    def features(op, n):
        return (op, (op, n > 1))

    totals = Counter(k for _, _, op, n in rows for k in features(op, n))

    def discrepancy(held):
        counts = Counter(k for _, o, op, n in rows if o in held for k in features(op, n))
        return sum((3 * counts[key] - total) ** 2 for key, total in totals.items())

    proposals = (
        set(
            sorted(orders[1:], key=lambda o: hashlib.sha256(f"{seed}:{o}".encode()).digest())[
                : len(orders) // 3
            ]
        )
        for seed in range(1000)
    )
    holdout = min(proposals, key=discrepancy)
    result = [
        (tid, groups[order], op, n, "留出" if order in holdout else "开发")
        for tid, order, op, n in rows
    ]
    assert len(result) == len({r[0] for r in result})
    assert not ({r[1] for r in result if r[4] == "开发"} & {r[1] for r in result if r[4] == "留出"})
    print(f"目标订单 {len(orders)}，多件 {sum(r[3] > 1 for r in result)}")
    print(Counter((r[4], r[2]) for r in result))
    return result


if __name__ == "__main__":
    data = Path(sys.argv[1]).read_bytes()
    print("SHA256", hashlib.sha256(data).hexdigest())
    manifest = create_manifest(audit(json.loads(data)))
    with Path(sys.argv[2]).open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["原始任务ID", "目标订单组", "参考动作", "商品件数", "项目自定义划分"])
        writer.writerows(manifest)
