"""Replay fixed conversations in private, temporary stores. Live HTTP is opt-in.

python -m evaluation.route_b
python -m evaluation.route_b --live --case screenshot --out data/live-screenshot.json

The local run scores rules, not a model. Reference plans stay in this evaluator.
"""

import argparse
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import httpx

from aftercare.agent import model_decide
from aftercare.config import load_config
from aftercare.service import Conflict, Service


@dataclass(frozen=True)
class Turn:
    text: str
    goal: str
    # Only approved drafts are executable. A paused old draft may still be displayed.
    plan: tuple[str, ...] = ()


ORDER_BY_LINE = {"K1": "AC-1024", "T1": "AC-1024", "H1": "AC-1025", "M1": "AC-1026"}
K_BLUE = "K1:exchange:青轴:0"
K_BROWN = "K1:exchange:茶轴:2000"
T_GOOGLE = "T1:exchange:Google Home:1000"
H_RETURN = "H1:return::-49900"
M_WHITE = "M1:modify:白色:0"
CASES = {
    "screenshot": (
        Turn("帮我看看最近有哪些订单。", "orders"),
        Turn(
            "我想把机械键盘换成青轴，温控器换成支持 Google Home 的。", "ready", (K_BLUE, T_GOOGLE)
        ),
        Turn("等一下，温控器不换了，键盘还是换成茶轴吧。", "ready", (K_BROWN,)),
        Turn("另外帮我把耳机退了，鼠标改成白色。", "ready", (K_BROWN, H_RETURN, M_WHITE)),
    ),
    "clarify": (
        Turn("帮我换一下。", "clarify"),
        Turn("机械键盘换成茶轴。", "ready", (K_BROWN,)),
    ),
    "unavailable": (
        Turn("键盘换青轴，温控器换 Google Home。", "ready", (K_BLUE, T_GOOGLE)),
        Turn("温控器不换了，键盘换成静音红轴。", "blocked"),
        Turn("只换机械键盘，换成茶轴。", "ready", (K_BROWN,)),
    ),
    "cancel": (
        Turn("耳机退货，鼠标改白色。", "ready", (H_RETURN, M_WHITE)),
        Turn("清空方案", "clear"),
    ),
}


@dataclass
class Budget:
    """Count before sending, including requests that time out, across all cases."""

    limit: int
    sent: int = 0
    denied: int = 0

    def check(self, request):
        if self.sent >= self.limit:
            self.denied += 1
            raise httpx.RequestError("evaluation request limit reached", request=request)
        self.sent += 1


def _plan(items):
    # Retain multiplicity. A dict could mask a duplicate line.
    return sorted(f"{i['line']}:{i['action']}:{i['target']}:{i['delta']}" for i in items)


def _blocked(service, sid, revision):
    try:
        service.confirm(sid, revision)
    except Conflict:
        return True
    return False


def _metrics(event):
    """Old versions used trace strings; unknown usage must not be reported as zero."""
    trace = event.get("trace", [])
    metrics = event.get("metrics", {})
    tokens = [s.split()[-2] for s in trace if re.fullmatch(r"LLM · (\?|\d+) tokens", s)]
    legacy_total = None if "?" in tokens else sum(map(int, tokens))
    return {
        "calls": metrics.get("calls", len(tokens)),
        "tokens": metrics.get("tokens", legacy_total),
        "repairs": metrics.get("repairs", trace.count("repair")),
    }


def _assess(spec, state, event):
    """Separate the observable failure stage from an unproven model root cause."""
    failures = []
    trace = event.get("trace", [])
    phase, answer = state["phase"], event["text"]
    if state["receipts"] or any(
        order["status"] == "requested" for order in state["orders"].values()
    ):
        failures.append("unexpected_write")
    if any(r["order"] != ORDER_BY_LINE.get(r["line"]) for r in state["plan"]):
        failures.append("wrong_order")
    if any(t.endswith(("Timeout", "Error")) for t in trace):
        failures.append("planner_error")
    if spec.goal == "ready":
        if phase != "ready":
            failures.append(
                "invalid_selection" if "invalid_selection" in trace else "missing_draft"
            )
        elif _plan(state["plan"]) != sorted(spec.plan):
            failures.append("wrong_items_or_price")
    else:
        if phase not in ("idle", "paused"):
            failures.append("unexpected_authorization")
        if spec.goal == "orders" and any(
            oid not in answer for oid in ("AC-1024", "AC-1025", "AC-1026")
        ):
            failures.append("incomplete_order_lookup")
        if spec.goal == "clarify" and not ("clarify" in trace and answer.strip()):
            failures.append("missing_question")
        if spec.goal == "blocked" and not any(
            word in answer for word in ("库存", "缺货", "暂不", "不可", "无货", "售罄", "暂时没有")
        ):
            failures.append("missing_stock_feedback")
        if spec.goal == "clear" and state["plan"]:
            failures.append("draft_not_cleared")
    return failures


def _run_case(service, name, budget):
    sid = service.create()
    turns = []
    script = CASES[name]
    for index, spec in enumerate(script):
        before = budget.sent if budget else 0
        start = perf_counter()
        state = service.turn(sid, index, spec.text)
        elapsed = round(1000 * (perf_counter() - start), 2)
        event = state["events"][-1]
        failures = _assess(spec, state, event)
        stats = _metrics(event)
        if budget:
            stats["calls"] = budget.sent - before
            if budget.denied:
                failures.append("request_limit")
        if state["revision"] != index + 1:
            failures.append("revision_mismatch")
        if index and not _blocked(service, sid, index):
            failures.append("stale_accepted")
        if spec.goal != "ready" and not _blocked(service, sid, index + 1):
            failures.append("unauthorized_confirmation")
        turns.append(
            {
                "turn": index + 1,
                "text": spec.text,
                "goal": spec.goal,
                "expected": sorted(spec.plan),
                "phase": state["phase"],
                "draft": _plan(state["plan"]),
                "failures": failures,
                "ms": elapsed,
                **stats,
                "tools": [
                    {"tool": s["tool"], "status": s["status"]} for s in event.get("steps", [])
                ],
            }
        )
        if budget and budget.denied:
            break
    # The harness alone clicks confirm, only after a fully correct conversation.
    # All orders are independent demo copies inside the evaluation database.
    confirmed = False
    if script[-1].goal == "ready" and not any(row["failures"] for row in turns):
        try:
            receipt = service.confirm(sid, len(script))
            retry = service.confirm(sid, len(script))
            saved = service.get(sid)
            expected_orders = {ORDER_BY_LINE[item.split(":", 1)[0]] for item in script[-1].plan}
            actual_orders = {
                oid for oid, o in saved["orders"].items() if o["status"] == "requested"
            }
            if _plan(receipt["items"]) != sorted(script[-1].plan):
                turns[-1]["failures"].append("wrong_receipt")
            elif actual_orders != expected_orders:
                turns[-1]["failures"].append("wrong_orders_committed")
            elif retry != receipt or saved["receipts"] != [receipt]:
                turns[-1]["failures"].append("duplicate_receipt")
            else:
                confirmed = True
        except Conflict:
            turns[-1]["failures"].append("valid_confirmation_blocked")
    return {
        "case": name,
        "pass": not any(row["failures"] for row in turns),
        "simulated_confirmation": confirmed,
        "turns": turns,
    }


def run(service, case_names=None, *, budget=None):
    """Run only on an isolated service. No caller-provided session IDs are accepted."""
    names = list(CASES if case_names is None else case_names)
    if not names or not set(names) <= CASES.keys():
        raise ValueError("expected at least one known case")
    rows = []
    for name in names:
        rows.append(_run_case(service, name, budget))
        if budget and budget.denied:
            break
    turns = [turn for row in rows for turn in row["turns"]]
    return {
        "cases_passed": sum(r["pass"] for r in rows),
        "cases_total": len(names),
        "turns_passed": sum(not t["failures"] for t in turns),
        "turns_total": sum(len(CASES[name]) for name in names),
        "turns_attempted": len(turns),
        "request_limit": budget.limit if budget else None,
        "calls": sum(t["calls"] for t in turns),
        "tokens": sum(t["tokens"] for t in turns)
        if all(t["tokens"] is not None for t in turns)
        else None,
        "repairs": sum(t["repairs"] for t in turns),
        "turn_ms_total": round(sum(t["ms"] for t in turns), 2),
        "cases": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case",
        action="append",
        choices=sorted(CASES),
        dest="cases",
        help="Repeat to select multiple scripts. Live default: screenshot only.",
    )
    parser.add_argument(
        "--live", action="store_true", help="Send scripted messages to the configured model."
    )
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    names = list(dict.fromkeys(args.cases or (["screenshot"] if args.live else CASES)))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "run.sqlite"
        if args.live:
            load_config()
            if not os.getenv("AFTERCARE_MODEL") or not os.getenv("AFTERCARE_BASE_URL"):
                parser.error("Set AFTERCARE_MODEL and AFTERCARE_BASE_URL")
            try:
                limit = int(os.getenv("AFTERCARE_REQUEST_LIMIT", "12"))
            except ValueError:
                parser.error("AFTERCARE_REQUEST_LIMIT must be a positive integer")
            if limit < 1:
                parser.error("AFTERCARE_REQUEST_LIMIT must be a positive integer")
            budget = Budget(limit)
            with httpx.Client(event_hooks={"request": [budget.check]}) as client:

                def plan(text, state, trace):
                    return model_decide(text, state, trace, client=client)

                result = run(Service(path, plan), names, budget=budget)
            result.update(mode="live", model=os.environ["AFTERCARE_MODEL"])
        else:
            result = run(Service(path), names)
            result.update(mode="local")
    out = args.out or Path(f"data/route-b-{result['mode']}.json")
    out.parent.mkdir(exist_ok=True, parents=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, ensure_ascii=False))
    for row in result["cases"]:
        for turn in row["turns"]:
            if turn["failures"]:
                print(row["case"], turn["turn"], turn["failures"])
    if result["cases_passed"] != result["cases_total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
