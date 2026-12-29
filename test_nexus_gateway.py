import unittest

from fastapi.testclient import TestClient

from nexus_gateway import app


class MockGatewayTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.payload = {
            "model": "nexus-auto",
            "messages": [{"role": "user", "content": "Hello Nexus"}],
        }

    def test_health_reports_mock_mode(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "mode": "mock"})

    def test_completion_uses_the_selected_model_and_openai_response_shape(self):
        response = self.client.post("/v1/chat/completions", json=self.payload)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["id"].startswith("chatcmpl-"))
        self.assertEqual(body["object"], "chat.completion")
        self.assertIsInstance(body["created"], int)
        self.assertEqual(body["model"], "mock-cheap")
        self.assertEqual(
            body["choices"],
            [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Nexus mock completion from mock-cheap."},
                    "finish_reason": "stop",
                }
            ],
        )
        usage = body["usage"]
        self.assertEqual(usage["prompt_tokens"], 12)
        self.assertEqual(usage["total_tokens"], usage["prompt_tokens"] + usage["completion_tokens"])

    def test_longer_context_uses_the_larger_mock_model(self):
        self.payload["messages"][0]["content"] = "x" * 1100
        response = self.client.post("/v1/chat/completions", json=self.payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["model"], "mock-balanced")

    def test_streaming_returns_openai_style_400(self):
        response = self.client.post("/v1/chat/completions", json={**self.payload, "stream": True})
        self.assertEqual(response.status_code, 400)
        error = response.json()["error"]
        self.assertEqual(error["type"], "invalid_request_error")
        self.assertEqual(error["code"], "unsupported_streaming")
        self.assertEqual(error["param"], "stream")

    def test_exhausted_context_returns_no_eligible_model(self):
        self.payload["messages"][0]["content"] = "x" * 4096
        response = self.client.post("/v1/chat/completions", json=self.payload)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "no_eligible_model")

    def test_unsupported_request_shapes_return_openai_style_400(self):
        for changes in ({"messages": []}, {"stream": "false"}, {"model": "unknown"}, {"tools": []}):
            with self.subTest(changes=changes):
                response = self.client.post("/v1/chat/completions", json={**self.payload, **changes})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["error"]["code"], "invalid_request")


if __name__ == "__main__":
    unittest.main()
