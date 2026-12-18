"""End-to-end scripted user turns. Never give expected edits to a planner."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from aftercare.agent import model_decide
from aftercare.config import load_config
from aftercare.service import Conflict, Service

# For each script check the final, executable plan. None means submission must fail.
CASES = [
    ("single", ["机械键盘换青轴"], {"K1": "exchange:青轴"}),
    (
        "same_order",
        ["键盘换茶轴，温控器换 Google Home"],
        {"K1": "exchange:茶轴", "T1": "exchange:Google Home"},
    ),
    ("append", ["键盘换茶轴", "耳机退货"], {"K1": "exchange:茶轴", "H1": "return:"}),
    (
        "withdraw_part",
        ["键盘换青轴，温控器换 Google Home", "温控器不换了"],
        {"K1": "exchange:青轴"},
    ),
    ("implicit", ["键盘换茶轴", "改成青轴"], {"K1": "exchange:青轴"}),
    ("two_orders", ["耳机退货，鼠标改白色"], {"H1": "return:", "M1": "modify:白色"}),
    ("change_action", ["耳机退货", "耳机改换成黑色"], {"H1": "exchange:黑色"}),
    ("cancel_all", ["耳机退货", "都不要了"], None),
    ("invalid_revision", ["键盘换茶轴", "键盘换静音红轴"], None),
    ("pending_return", ["鼠标退货"], None),
    ("duplicate_edit", ["耳机退货", "耳机退货"], {"H1": "return:"}),
    ("interruption", ["键盘换青轴", "查看订单", "改成茶轴"], {"K1": "exchange:茶轴"}),
    ("unclear", ["换一下"], None),
    ("out_of_stock", ["键盘换静音红轴"], None),
    (
        "retain_other",
        ["耳机退货，鼠标改蓝色", "鼠标改白色"],
        {"H1": "return:", "M1": "modify:白色"},
    ),
    ("fallback", ["键盘换静音红轴", "键盘改成青轴"], {"K1": "exchange:青轴"}),
]


def run(path, planner=None, last_only=False):
    service = Service(path, planner)
    rows = []
    for case, turns, expected in CASES:
        sid = service.create()
        for i, text in enumerate(turns):
            if last_only and i:
                sid = service.create()
            state = service.turn(sid, 0 if last_only else i, text)
        actual = None
        if state["phase"] == "ready":
            receipt = service.confirm(sid, state["revision"])
            actual = {r["line"]: r["action"] + ":" + r["target"] for r in receipt["items"]}
        else:
            try:
                service.confirm(sid, state["revision"])
            except Conflict:
                pass
            else:
                raise RuntimeError("non-ready plan was accepted")
        failed = any(
            any(t.endswith(("Error", "Timeout")) for t in e["trace"]) for e in state["events"]
        )
        rows.append(
            {
                "case": case,
                "turns": turns,
                "expected": expected,
                "actual": actual,
                "error": failed,
                "pass": not failed and actual == expected,
            }
        )
    return {"passed": sum(row["pass"] for row in rows), "total": len(rows), "rows": rows}


def main():
    load_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="send simulated prompts to configured LLM"
    )
    parser.add_argument("--out", type=Path, default=Path("data/scenarios.json"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "run.sqlite"
        if args.live:
            if not os.getenv("AFTERCARE_MODEL") or not os.getenv("AFTERCARE_BASE_URL"):
                parser.error("Set AFTERCARE_MODEL and AFTERCARE_BASE_URL")
            results = {"model": run(path, model_decide)}
        else:
            results = {"local_last_turn": run(path, last_only=True), "local_session": run(path)}
    for name, result in results.items():
        print(
            name,
            result["passed"],
            "/",
            result["total"],
            [r["case"] for r in result["rows"] if not r["pass"]],
        )
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
