"""Replay reference line edits against the execution service. No LLM score is produced."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict, deque
from pathlib import Path
from tempfile import TemporaryDirectory

from aftercare.domain import Decision, Edit
from aftercare.service import Conflict, Service
from evaluation.audit_retail import audit, create_manifest

HASHES = {
    "tasks": "8e03ebce7901bd6218e7a7dc3105faa9324091a68058f7fe61c65262868812e8",
    "db": "413a65160adbdb5fde0ffc0015c49b6d70250b10c18128de169b597af7766765",
}
OPS = {
    "exchange_delivered_order_items": "exchange",
    "return_delivered_order_items": "return",
    "modify_pending_order_items": "modify",
}


def read(path, name):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != HASHES[name]:
        raise ValueError(f"{name} has changed. Review dataset version before comparing runs.")
    return json.loads(raw)


def project(database, action):
    """Keep one line per occurrence. Two units of the same SKU can have different targets."""
    args = action["arguments"]
    oid = args["order_id"]
    order = database["orders"][oid]
    by_sku = defaultdict(deque)
    items = {}
    for i, product in enumerate(order["items"]):
        key = f"L{i}"
        sku = product["item_id"]
        by_sku[sku].append(key)
        variants = database["products"][product["product_id"]]["variants"]
        items[key] = {
            "name": product["name"],
            "current": sku,
            "price": round(product["price"] * 100),
            "options": {
                k: round(v["price"] * 100) if v["available"] else None
                for k, v in variants.items()
                if k != sku
            },
        }
    targets = args.get("new_item_ids", [""] * len(args["item_ids"]))
    edits = [
        Edit(line=by_sku[sku].popleft(), action=OPS[action["name"]], target=target)
        for sku, target in zip(args["item_ids"], targets, strict=True)
    ]
    return {oid: {"items": items, "status": order["status"]}}, edits


def probe(service, orders, edits):
    # Inject the structured instruction, never the source dialogue or hidden rubric.
    service.planner = lambda *_: Decision(kind="edit", edits=edits)
    sid = service.create(orders)
    state = service.turn(sid, 0, "apply reference edits")
    if state["phase"] != "ready":
        return {"accepted": False}
    try:
        service.confirm(sid, 0)
    except Conflict:
        stale_blocked = True
    else:
        stale_blocked = False
    first = service.confirm(sid, 1)
    other = Service(service.path)
    replay = other.confirm(sid, 1)
    snapshot = other.get(sid)
    wanted = sorted((a.line, a.action, a.target) for a in edits)
    actual = sorted((r["line"], r["action"], r["target"]) for r in first["items"])
    return {
        "accepted": wanted == actual
        and all(o["status"] == "requested" for o in snapshot["orders"].values()),
        "stale_blocked": stale_blocked,
        "retry_same_receipt": first == replay and len(snapshot["receipts"]) == 1,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", type=Path)
    parser.add_argument("database", type=Path)
    parser.add_argument("--out", type=Path, default=Path("data/results.json"))
    args = parser.parse_args()
    tasks = read(args.tasks, "tasks")
    database = read(args.database, "db")
    by_id = {task["id"]: task for task in tasks}
    rows = []
    with TemporaryDirectory() as tmp:
        service = Service(Path(tmp) / "test.sqlite")
        for tid, group, op, n, split in create_manifest(audit(tasks)):
            task = by_id[tid]
            action = next(a for a in task["evaluation_criteria"]["actions"] if a["name"] in OPS)
            results = probe(service, *project(database, action))
            rows.append(
                {
                    "task": tid,
                    "split": split,
                    "group": group,
                    "operation": op,
                    "lines": n,
                    **results,
                }
            )
    counts = Counter(row["split"] for row in rows)
    scores = {
        key: sum(bool(row.get(key)) for row in rows)
        for key in ("accepted", "stale_blocked", "retry_same_receipt")
    }
    report = {
        "protocol": "reference-action replay / no language model",
        "sha256": HASHES,
        "cases": len(rows),
        "splits": counts,
        "passed": scores,
        "rows": rows,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(scores)
    if not rows or min(scores.values()) != len(rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
