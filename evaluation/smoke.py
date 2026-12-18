"""Run two synthetic messages with real function calling, without submitting a request."""

import os
import tempfile
from pathlib import Path

from aftercare.agent import model_decide
from aftercare.config import load_config
from aftercare.service import Service


def main():
    load_config()
    if not os.getenv("AFTERCARE_MODEL") or not os.getenv("AFTERCARE_BASE_URL"):
        raise SystemExit("Missing AFTERCARE_MODEL or AFTERCARE_BASE_URL")
    with tempfile.TemporaryDirectory() as folder:
        service = Service(Path(folder) / "smoke.sqlite", model_decide)
        sid = service.create()
        prompts = ["把机械键盘换成青轴，温控器换成 Google Home", "温控器不换了，键盘照旧"]
        for i, prompt in enumerate(prompts):
            state = service.turn(sid, i, prompt)
            trace = state["events"][-1]["trace"]
            items = {row["line"]: row["target"] for row in state["plan"]}
            print("turn", i + 1, "phase", state["phase"], "trace", trace)
            expected = {"K1": "青轴", "T1": "Google Home"} if i == 0 else {"K1": "青轴"}
            if items != expected or state["phase"] != "ready" or state["receipts"]:
                raise SystemExit("Unexpected draft or tool error. No application submitted.")
            if i == 0 and "list_orders" not in trace:
                raise SystemExit("No order lookup before planning.")
        print("PASS: multi-turn planning. No application submitted.")


if __name__ == "__main__":
    main()
