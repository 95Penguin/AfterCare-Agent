"""Keep the legacy breadcrumbs, plus structured observations (never raw HTTP or prompts)."""

from time import monotonic


class Trace(list):
    def __init__(self):
        super().__init__()
        self.started = monotonic()
        self.steps = []
        self.calls = self.tokens = self.repairs = 0

    def metrics(self):
        return {
            "calls": self.calls,
            "tokens": self.tokens,
            "repairs": self.repairs,
            "ms": round(1000 * (monotonic() - self.started)),
        }


def step(trace, tool, *, args=None, result=None, status="ok", ms=None):
    """Only pass allowlisted, application-owned fields to the event log."""
    if isinstance(trace, Trace):
        record = {"tool": tool, "input": args or {}, "output": result or {}, "status": status}
        if ms is not None:
            record["ms"] = ms
        trace.steps.append(record)
        if status == "retry":
            trace.repairs += 1
