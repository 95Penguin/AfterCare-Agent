import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

import httpx

from aftercare.agent import model_decide
from aftercare.domain import Decision, Edit
from aftercare.service import Conflict, Service
from aftercare.web import create_app


class ServiceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "db.sqlite"
        self.s = Service(self.path)
        self.sid = self.s.create()

    def test_multi_order_then_retry_across_restart(self):
        self.s.turn(self.sid, 0, "键盘换青轴，温控器换 Google Home")
        self.s.turn(self.sid, 1, "温控器不换了，键盘照旧")
        with self.assertRaises(Conflict):
            self.s.confirm(self.sid, 1)
        self.s.turn(self.sid, 2, "耳机退货，鼠标改白色")
        result = self.s.confirm(self.sid, 3)
        self.assertEqual([r["line"] for r in result["items"]], ["K1", "H1", "M1"])
        self.assertEqual([r["delta"] for r in result["items"]], [0, -49900, 0])
        self.assertEqual(Service(self.path).confirm(self.sid, 3), result)
        self.assertEqual(len(self.s.get(self.sid)["receipts"]), 1)
        self.assertEqual(self.s.turn(self.sid, 3, "温控器退货")["phase"], "idle")

    def test_invalid_edit_blocks_both_revisions(self):
        self.s.turn(self.sid, 0, "键盘换青轴，温控器换 Google Home")
        state = self.s.turn(self.sid, 1, "温控器不换了，键盘换静音红轴")
        self.assertEqual(state["phase"], "paused")
        for r in (1, 2):
            with self.assertRaises(Conflict):
                self.s.confirm(self.sid, r)
        self.assertEqual(self.s.turn(self.sid, 2, "查看订单")["phase"], "paused")
        self.assertEqual(self.s.turn(self.sid, 3, "清空方案")["plan"], [])

    def test_fresh_edit_after_pause_does_not_restore_withdrawn_items(self):
        self.s.turn(self.sid, 0, "键盘换茶轴，温控器换 Google Home")
        self.s.turn(self.sid, 1, "温控器不换了，键盘换静音红轴")
        self.s.turn(self.sid, 2, "键盘改成青轴")
        self.assertEqual([r["line"] for r in self.s.confirm(self.sid, 3)["items"]], ["K1"])

    def test_price_changes_require_new_confirmation(self):
        self.s.turn(self.sid, 0, "键盘换茶轴")
        with self.s.transaction() as db:
            state = self.s.load(db, self.sid)
            state["orders"]["AC-1024"]["items"]["K1"]["options"]["茶轴"] += 1000
            self.s.save(db, self.sid, state)
        with self.assertRaises(Conflict):
            self.s.confirm(self.sid, 1)
        self.assertEqual(self.s.get(self.sid)["phase"], "paused")
        self.s.turn(self.sid, 1, "重新核对")
        self.assertEqual(self.s.confirm(self.sid, 2)["items"][0]["delta"], 3000)

    def test_atomic_failure_rolls_back_receipt(self):
        self.s.turn(self.sid, 0, "键盘换青轴")
        with self.s.transaction() as db:
            db.execute(
                "CREATE TRIGGER fail BEFORE UPDATE ON sessions BEGIN SELECT RAISE(ABORT,'stop'); END;"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.s.confirm(self.sid, 1)
        self.assertEqual(self.s.get(self.sid)["receipts"], [])

    def test_parallel_connections(self):
        self.s.turn(self.sid, 0, "耳机退货")
        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(
                executor.map(lambda _: Service(self.path).confirm(self.sid, 1), range(24))
            )
        self.assertEqual(len({r["id"] for r in results}), 1)
        self.assertEqual(self.s.get(self.sid)["receipts"], [results[0]])

    def test_late_planner_cannot_overwrite_new_intent(self):
        self.s.turn(self.sid, 0, "键盘换青轴")
        started, release = Event(), Event()

        def slow(*_):
            started.set()
            release.wait(3)
            return Decision(kind="edit", edits=[Edit(action="return", line="H1")])

        self.s.planner = slow
        with ThreadPoolExecutor() as executor:
            pending = executor.submit(self.s.turn, self.sid, 1, "退耳机")
            self.assertTrue(started.wait(2))
            with self.assertRaises(Conflict):
                self.s.confirm(self.sid, 1)
            self.s.turn(self.sid, 2, "清空方案")
            release.set()
            with self.assertRaises(Conflict):
                pending.result()
        self.assertEqual(self.s.get(self.sid)["plan"], [])

    def test_reject_mixed_actions_for_one_order(self):
        state = self.s.turn(self.sid, 0, "键盘换青轴，温控器退货")
        self.assertEqual(state["plan"], [])
        self.assertIn("混合", state["events"][-1]["text"])

    def test_invalid_model_calls_fail_closed(self):
        for payload in [
            {"confirm": True},
            {"kind": "edit", "edits": [{"line": "K1", "action": "confirm"}]},
        ]:
            with self.assertRaises(ValueError):
                Decision.model_validate(payload)

    @patch.dict(os.environ, AFTERCARE_BASE_URL="https://mock.invalid/v1", AFTERCARE_MODEL="test")
    def test_planner_uses_tool_result(self):
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data)
            self.assertNotIn("confirm", [t["function"]["name"] for t in data["tools"]])
            if len(requests) == 1:
                name, args = "list_orders", {}
            else:
                self.assertIn("AC-1024", data["messages"][-1]["content"])
                name, args = (
                    "decide",
                    {
                        "kind": "edit",
                        "edits": [{"line": "K1", "action": "exchange", "target": "茶轴"}],
                    },
                )
            call = {
                "id": str(len(requests)),
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.s.planner = lambda *args: model_decide(*args, client=client)
            state = self.s.turn(self.sid, 0, "我要换成茶轴")
        self.assertEqual(state["plan"][0]["target"], "茶轴")
        self.assertEqual(state["receipts"], [])
        self.assertEqual(len(requests), 2)

    def test_model_timeout_pauses_old_plan(self):
        self.s.turn(self.sid, 0, "耳机退货")

        def timeout(*args):
            raise httpx.ReadTimeout("secret not for history")

        self.s.planner = timeout
        state = self.s.turn(self.sid, 1, "换个方案")
        self.assertEqual(state["phase"], "paused")
        self.assertNotIn("secret", str(state))
        with self.assertRaises(Conflict):
            self.s.confirm(self.sid, 2)


class ApiTest(unittest.IsolatedAsyncioTestCase):
    @patch.dict(os.environ, AFTERCARE_MODE="local")
    async def test_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(Path(tmp) / "demo.sqlite")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                self.assertEqual((await client.get("/")).status_code, 200)
                self.assertEqual((await client.get("/api/session")).status_code, 422)
                a, b = [(await client.post("/api/sessions")).json()["token"] for _ in range(2)]
                client.headers["X-Session"] = a
                for i, text in enumerate(("键盘换茶轴", "改成青轴")):
                    r = await client.post("/api/turn", json={"revision": i, "text": text})
                    self.assertEqual(r.status_code, 200)
                confirm = "/api/confirm"
                self.assertEqual(
                    (await client.post(confirm, json={"revision": 1})).status_code, 409
                )
                self.assertEqual(
                    (await client.post(confirm, json={"revision": 2, "plan": []})).status_code, 422
                )
                res = await client.post(confirm, json={"revision": 2})
                self.assertEqual(res.json()["items"][0]["target"], "青轴")
                client.headers["X-Session"] = b
                self.assertEqual(
                    (await client.post(confirm, json={"revision": 2})).status_code, 409
                )
                self.assertFalse((await client.get("/api/session")).json()["receipts"])
