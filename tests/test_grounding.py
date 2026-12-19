import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from aftercare.agent import model_decide
from aftercare.catalog import resolve
from aftercare.domain import Decision, Edit, sample_orders
from aftercare.service import Conflict, Service
from aftercare.trace import Trace
from aftercare.web import create_app


class ContextTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.service = Service(Path(folder.name) / "scenario.sqlite")
        self.sid = self.service.create()

    def test_only_lossless_aliases(self):
        canonical = Edit(line="K1", action="exchange", target="茶轴")
        for alias in ("AC-1024/K1", " k1 ", "机械键盘"):
            trace = Trace()
            result = resolve(canonical.model_copy(update={"line": alias}), sample_orders(), trace)
            self.assertEqual(result, canonical)
            self.assertEqual(trace.steps[0]["tool"], "normalize")
        for alias in ("AC-1025/K1", "AC-1024", "K1/T1", "K99"):
            with self.assertRaises(ValueError):
                resolve(canonical.model_copy(update={"line": alias}), sample_orders(), Trace())

    def test_budget_caps_sum_of_positive_deltas(self):
        state = self.service.turn(self.sid, 0, "耳机退货，键盘换静音茶轴，最多补30元")
        self.assertIn("超过", state["events"][-1]["text"])
        self.assertEqual(state["plan"], [])
        with self.assertRaises(Conflict):
            self.service.confirm(self.sid, 1)

    def test_conditional_replan_prefers_available_first_and_checks_cap(self):
        for text, expected in [
            ("键盘换青轴，没货就换茶轴", "青轴"),
            ("键盘换静音红轴，缺货就换茶轴，最多补20元", "茶轴"),
            ("键盘换静音红轴，缺货就换静音茶轴，最多加30元", None),
        ]:
            with self.subTest(text=text):
                state = self.service.turn(self.service.create(), 0, text)
                self.assertEqual(state["plan"][0]["target"] if state["plan"] else None, expected)
                self.assertFalse(state["receipts"])
                self.assertIn("replan", [s["tool"] for s in state["events"][-1]["steps"]])

    def test_memory_recall_does_not_carry_order_or_consent(self):
        self.service.turn(self.sid, 0, "记住我喜欢安静的键盘，最多补差价50元")
        self.service.turn(self.sid, 1, "耳机退货")
        second = self.service.create(previous_sid=self.sid)
        isolated = self.service.create()
        self.assertEqual(self.service.get(isolated)["memories"], [])
        result = self.service.turn(second, 0, "键盘怎么选？")
        self.assertIn("静音茶轴", result["events"][-1]["text"])
        self.assertNotIn("青轴", result["events"][-1]["text"])
        self.assertNotIn("profile", result)
        self.assertEqual(result["plan"], [])
        with self.assertRaises(Conflict):
            self.service.confirm(second, 1)
        over = self.service.turn(second, 1, "键盘有什么推荐，最多补20元？")
        self.assertIn("暂无匹配", over["events"][-1]["text"])
        self.assertEqual(self.service.turn(second, 2, "键盘换成青轴")["plan"][0]["target"], "青轴")
        self.service.turn(second, 3, "忘记我的偏好")
        self.assertEqual(self.service.get(self.sid)["memories"], [])

    def test_follow_up_without_product(self):
        self.service.turn(self.sid, 0, "我在办公室，键盘能安静一点吗？最多补50元")
        state = self.service.turn(self.sid, 1, "换成静音茶轴")
        self.assertEqual(state["plan"][0]["target"], "静音茶轴")

    def test_preference_commands_never_reach_planner(self):
        def inspect(text, state, trace):
            self.assertNotIn("profile", state)
            self.assertNotIn("记住", repr(state))
            self.assertNotIn("55512345678", repr(state))
            return Decision(kind="orders")

        self.service.planner = inspect
        self.service.turn(self.sid, 0, "记住我喜欢白色")
        self.service.turn(self.sid, 1, "记住我电话55512345678")
        self.assertNotIn("55512345678", repr(self.service.get(self.sid)))
        self.service.turn(self.sid, 2, "查下订单")

    @patch.dict(
        os.environ,
        AFTERCARE_BASE_URL="https://api.deepseek.com",
        AFTERCARE_MODEL="fake",
        AFTERCARE_API_KEY="fixture",
    )
    def test_deepseek_named_tools_and_step_accounting(self):
        def respond(request):
            data = json.loads(request.content)
            name = data["tool_choice"]["function"]["name"]
            self.assertEqual(data["thinking"], {"type": "disabled"})
            if name == "list_orders":
                args = {}
            else:
                self.assertEqual(name, "decide")
                self.assertIn('"line": "K1"', data["messages"][-1]["content"])
                args = {
                    "kind": "edit",
                    "edits": [{"line": "AC-1024/K1", "action": "exchange", "target": "茶轴"}],
                }
            return httpx.Response(
                200,
                json={
                    "usage": {"total_tokens": 42},
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "type": "function",
                                        "id": name,
                                        "function": {"name": name, "arguments": json.dumps(args)},
                                    }
                                ]
                            }
                        }
                    ],
                },
            )

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.service.planner = lambda *args: model_decide(*args, client=client)
            result = self.service.turn(self.sid, 0, "键盘换茶轴")
        event = result["events"][-1]
        self.assertEqual(event["metrics"]["tokens"], 84)
        self.assertEqual(event["metrics"]["calls"], 2)
        self.assertEqual(event["plan"][0]["line"], "K1")
        self.assertTrue(any(s["tool"] == "normalize" for s in event["steps"]))
        self.assertNotIn("fixture", repr(result))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    @patch.dict(os.environ, AFTERCARE_MODE="local")
    async def test_http_opt_in_profile_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(Path(tmp) / "test.sqlite")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:

                async def new(headers):
                    r = await client.post("/api/sessions", headers=headers)
                    return {"X-Session": r.json()["token"]}

                first = await new({})
                await client.post(
                    "/api/turn", headers=first, json={"revision": 0, "text": "记住我喜欢蓝色"}
                )
                same = await new(first)
                other = await new({})
                for headers, count in [(same, 1), (other, 0)]:
                    state = (await client.get("/api/session", headers=headers)).json()
                    self.assertNotIn("profile", state)
                    self.assertEqual(len(state["memories"]), count)
