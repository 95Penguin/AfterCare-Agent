"""Verify explicit hard constraints independently of the planner.

Only unambiguous, named alternatives in the current message are eligible. Prices
are always looked up again and the resulting proposal must still be confirmed.
"""

import re
import unicodedata

from .domain import Edit, lines
from .trace import step


def norm(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def ceiling(text):
    """Return the explicit supplemental payment cap (in cents), or None."""
    text = unicodedata.normalize("NFKC", text)
    if re.search(r"不补差价|不加钱|不想补钱|不想加钱", text):
        return 0
    match = re.search(
        r"(?:预算(?:为|是)?|最多(?:再)?(?:补差价|补|加)?|(?:补差价?|加价)(?:上限|不超[过]?|最多)|不超[过]?)\s*[¥￥]?\s*(\d{1,6})(?:\s*元|块|$|[,。])",
        text,
    )
    return int(match[1]) * 100 if match else None


def named_options(text, item):
    """Find options in utterance order, matching 静音茶轴 before 茶轴."""
    vocabulary = {norm(k): k for k in item["options"]}
    if not vocabulary:
        return []
    pattern = "|".join(re.escape(opt) for opt in sorted(vocabulary, key=len, reverse=True))
    return [vocabulary[m[0]] for m in re.finditer(pattern, norm(text))]


def alternative(text, orders, keys, trace):
    """Evaluate one explicit if-out-of-stock branch. Never infer a refund as a fallback."""
    if len(keys) != 1 or not re.search(r"没货|没有|缺货|无货|买不到|没库存", text):
        return None
    line = keys[0]
    _, status, item = lines(orders)[line]
    opts = named_options(text, item)
    if len(opts) != 2 or opts[0] == opts[1] or not re.search("换|改", text):
        return None
    if re.search("不换|不要|不改|退|或者|吗|[?？]", text):
        return None
    first, second = opts
    # The condition must be between the two named choices. Do not reverse the user's priorities.
    normalized = norm(text)
    middle = normalized.split(norm(first), 1)[1].split(norm(second), 1)[0]
    if not re.search(r"(没货|没有|缺货|无货|买不到|没库存).*(换|改|选|要|就)", middle):
        return None
    use_second = item["options"][first] is None
    chosen = second if use_second else first
    step(
        trace,
        "replan",
        args={"line": line, "first": first, "fallback": second},
        result={"sold_out": use_second, "selected": chosen},
    )
    edit = Edit(line=line, action="modify" if status == "pending" else "exchange", target=chosen)
    reason = (
        f"{first}缺货，按你指定的备选改为{second}。" if use_second else f"{first}有货，保留首选。"
    )
    return edit, reason


def enforce_budget(plan, text, trace):
    limit = ceiling(text)
    if limit is None:
        return
    # A refund on a different line must never offset the user's payment cap.
    due = sum(max(0, row["delta"]) for row in plan)
    step(
        trace,
        "budget",
        args={"limit_cents": limit},
        result={"due_cents": due},
        status="blocked" if due > limit else "ok",
    )
    if due > limit:
        raise ValueError(
            f"本方案需要补 {due / 100:g} 元，超过你给出的 {limit / 100:g} 元上限。请调整规格。"
        )
