"""Offline coverage of the Route B evaluator and model protocol via HTTP mocks."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from aftercare.agent import model_decide
from aftercare.domain import Decision, Edit
from aftercare.service import Service
from evaluation.route_b import Budget, main, run


@patch.dict(
    os.environ,
    AFTERCARE_MODEL="mock",
    AFTERCARE_BASE_URL="https://agent.invalid/v1",
    AFTERCARE_API_KEY="never-export-this-test-key",
)
class RouteBTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "isolated.sqlite"

    def scripted(self, responses, limit=12):
        packets = []
        budget = Budget(limit)
        replies = iter(responses)

        def reply(request):
            self.assertEqual(request.url.host, "agent.invalid")
            data = json.loads(request.content)
            self.assertNotIn("K1:exchange:茶轴:2000", request.content.decode())
            self.assertNotIn("confirm", {tool["function"]["name"] for tool in data["tools"]})
            packets.append(data)
            tool, args = next(replies)
            call = {
                "id": f"call_{len(packets)}",
                "type": "function",
                "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)},
            }
            msg = {"role": "assistant"}
            if tool:
                msg["tool_calls"] = [call]
            else:
                msg["content"] = "这是一次未调用工具的模拟回答。"
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": msg}],
                    "usage": {"total_tokens": 17},
                },
            )

        transport = httpx.MockTransport(reply)
        with httpx.Client(transport=transport, event_hooks={"request": [budget.check]}) as client:

            def plan(text, state, trace):
                return model_decide(text, state, trace, client=client)

            result = run(Service(self.path, plan), ["screenshot"], budget=budget)
        self.assertNotIn("never-export-this-test-key", json.dumps(result))
        return result, packets

    def test_multi_turn_http_and_simulated_replay(self):
        responses = [
            ("list_orders", {}),
            (None, {}),  # Missing tool call must be repaired before ending the turn.
            ("decide", {"kind": "orders"}),
            ("list_orders", {}),
            (
                "decide",
                {
                    "kind": "edit",
                    "edits": [{"line": "ZZ99", "action": "exchange", "target": "青轴"}],
                },
            ),
            (
                "decide",
                {
                    "kind": "edit",
                    "edits": [
                        {"line": "K1", "action": "exchange", "target": "青轴"},
                        {"line": "T1", "action": "exchange", "target": "Google Home"},
                    ],
                },
            ),
            ("list_orders", {}),
            ("read_plan", {}),
            (
                "decide",
                {
                    "kind": "edit",
                    "edits": [
                        {"line": "T1", "action": "remove"},
                        {"line": "K1", "action": "exchange", "target": "茶轴"},
                    ],
                },
            ),
            ("list_orders", {}),
            ("read_plan", {}),
            (
                "decide",
                {
                    "kind": "edit",
                    "edits": [
                        {"line": "H1", "action": "return"},
                        {"line": "M1", "action": "modify", "target": "白色"},
                    ],
                },
            ),
        ]
        report, packets = self.scripted(responses)
        self.assertIn("AC-1024", packets[1]["messages"][-1]["content"])
        self.assertIn("Google Home", packets[8]["messages"][-1]["content"])
        self.assertEqual(report["cases_passed"], 1)
        self.assertEqual(report["turns_passed"], 4)
        self.assertEqual(report["calls"], len(responses))
        self.assertEqual(report["tokens"], 17 * len(responses))
        self.assertEqual(report["repairs"], 2)
        self.assertTrue(report["cases"][0]["simulated_confirmation"])

    def test_request_limit_stops_before_dispatch(self):
        report, packets = self.scripted([("list_orders", {})], limit=1)
        self.assertEqual(len(packets), 1)
        self.assertEqual(report["calls"], 1)
        self.assertEqual(report["cases_passed"], 0)
        self.assertIn("request_limit", report["cases"][0]["turns"][-1]["failures"])

    def test_wrong_early_draft_is_not_erased_by_later_correction(self):
        def edit(*edits):
            return Decision(
                kind="edit", edits=[Edit(line=k, action=a, target=t) for k, a, t in edits]
            )

        decisions = iter(
            [
                Decision(kind="orders"),
                edit(("K1", "exchange", "青轴")),  # Missing thermostat in the first draft.
                edit(("K1", "exchange", "茶轴")),
                edit(("H1", "return", ""), ("M1", "modify", "白色")),
            ]
        )
        service = Service(self.path, lambda *_: next(decisions))
        result = run(service, ["screenshot"])
        case = result["cases"][0]
        self.assertEqual(result["turns_passed"], 3)
        self.assertIn("wrong_items_or_price", case["turns"][1]["failures"])
        self.assertFalse(case["simulated_confirmation"])
        self.assertFalse(case["pass"])

    def test_unauthorized_execution_is_a_failure(self):
        class BadService(Service):
            def confirm(self, sid, revision):
                return {}  # An erroneous service accepts every stale or cancelled draft.

        report = run(BadService(self.path), ["cancel"])
        failures = report["cases"][0]["turns"][-1]["failures"]
        self.assertIn("unauthorized_confirmation", failures)
        self.assertIn("stale_accepted", failures)

    def test_unknown_usage_does_not_become_zero(self):
        class UnknownUsage(Service):
            def turn(self, sid, expected, text):
                state = super().turn(sid, expected, text)
                state["events"][-1]["metrics"] = {"calls": 1, "tokens": None}
                return state

        result = run(UnknownUsage(self.path), ["cancel"])
        self.assertIsNone(result["tokens"])
        self.assertEqual(result["calls"], 2)

    def test_order_check_catches_missing_side_effect(self):
        class BadCommit(Service):
            def get(self, sid):
                state = super().get(sid)
                if state["receipts"]:
                    state["orders"]["AC-1024"]["status"] = "delivered"
                return state

        result = run(BadCommit(self.path), ["clarify"])
        self.assertIn("wrong_orders_committed", result["cases"][0]["turns"][-1]["failures"])

    def test_no_config_or_network_without_explicit_live_flag(self):
        out = self.path.parent / "report.json"
        with (
            patch("sys.argv", ["route_b", "--case", "cancel", "--out", str(out)]),
            patch("evaluation.route_b.load_config", side_effect=AssertionError),
            patch("httpx.Client.send", side_effect=AssertionError),
            patch("builtins.print"),
        ):
            main()
        result = json.loads(out.read_text())
        self.assertEqual(result["mode"], "local")
        self.assertEqual(result["calls"], 0)
        self.assertEqual(result["cases_passed"], 1)
