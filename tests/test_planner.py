import json
import os
import unittest
from unittest.mock import patch

import httpx

from aftercare.agent import ModelError, model_decide
from aftercare.domain import sample_orders


@patch.dict(os.environ, AFTERCARE_BASE_URL="http://localhost/v1", AFTERCARE_MODEL="fake")
class ToolLoopTests(unittest.TestCase):
    def setUp(self):
        self.state = {"orders": sample_orders(), "plan": [], "events": []}
        self.trace = []

    def client(self, name):
        def handler(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            packet = json.loads(request.content)
            self.assertNotIn("confirm", {t["function"]["name"] for t in packet["tools"]})
            call = {
                "id": str(len(packet["messages"])),
                "type": "function",
                "function": {"name": name, "arguments": "{}"},
            }
            return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [call]}}]})

        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_no_write_tools(self):
        with self.client("confirm") as client, self.assertRaises(ModelError):
            model_decide("直接帮我提交", self.state, self.trace, client)

    def test_bounded_calls(self):
        with self.client("read_plan") as client, self.assertRaises(ModelError):
            model_decide("用户需求", self.state, self.trace, client)
        self.assertEqual(self.trace.count("read_plan"), 6)
