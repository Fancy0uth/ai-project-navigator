"""Local HTTP fixture only. No paid requests, provider keys or external connections."""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, Group, User
from django.core.cache import cache
from django.test import TestCase, override_settings

from . import chat_provider as provider
from .models import DemoAccount

_KEY = "fixture-private-value"
_MESSAGES = [
    {"role": "system", "content": "你是老师的助手。"},
    {"role": "user", "content": "教室需要投影吗？"},
    {"role": "assistant", "content": "还不确定。", "reasoning_content": "internal"},
    {"role": "user", "content": "只写待确认的条件。"},
]
_JSON = "application/json"
_SSE = "text/event-stream"
_DONE = b"data: [DONE]\n\n"


def _frame(content=None, reason=None, **extra):
    choice = {"delta": {"content": content, **extra}, "finish_reason": reason}
    return b"data: " + json.dumps({"choices": [choice]}, ensure_ascii=False).encode() + b"\r\n\r\n"


class _Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        calls = self.server.calls
        calls.append((self.path, self.headers.get("Authorization"), data))
        status, kind, fragments = self.server.reply
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        if status == 307:
            self.send_header("Location", "/redirected")
        self.end_headers()
        try:
            for part in fragments:
                if callable(part):
                    part()
                else:
                    self.wfile.write(part)
                    self.wfile.flush()
        except OSError:  # Expected for client cancellation and test timeouts.
            pass


@override_settings(
    PILOT_ASSISTANTS=True,
    PILOT_DEMO=True,
    PILOT_CHAT_API_KEY=_KEY,
    PILOT_CHAT_MODEL="test-model",
    PILOT_CHAT_SCOPE="demo",
    PILOT_CHAT_ALLOW_LOOPBACK_HTTP=True,
    PILOT_CHAT_TIMEOUT=4,
)
class ChatProviderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        role = Group.objects.create(name="mentor")
        cls.demo = User.objects.create_user(username="demo.mentor")
        DemoAccount.objects.create(user=cls.demo, key="mentor")
        cls.formal = User.objects.create_user(username="real.mentor")
        role.user_set.add(cls.demo, cls.formal)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Fixture)
        cls.addClassCleanup(cls.server.server_close)
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.server.calls = []
        self.server.reply = (200, _JSON, [b'{"choices":[{"message":{"content":"route"}}]}'])
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/"
        params = override_settings(PILOT_CHAT_BASE_URL=self.url)
        params.enable()
        self.addCleanup(params.disable)
        self.addCleanup(cache.delete, f"provider:requests:{self.demo.pk}")

    def test_scope_never_opens_with_username_or_legacy_config(self):
        self.assertTrue(provider.enabled(self.demo))
        self.assertFalse(provider.enabled(AnonymousUser()))
        self.assertFalse(provider.enabled(self.formal))
        with self.settings(PILOT_CHAT_SCOPE="all"):
            self.assertTrue(provider.enabled(self.formal))
            self.formal.is_active = False
            self.assertFalse(provider.enabled(self.formal))
        for off in [
            {"PILOT_ASSISTANTS": False},
            {"PILOT_DEMO": False},
            {"PILOT_CHAT_SCOPE": "off"},
            {"PILOT_CHAT_SCOPE": "unknown"},
            {"PILOT_CHAT_API_KEY": "", "PILOT_AI_KEY": _KEY},
            {"PILOT_CHAT_MODEL": "", "PILOT_AI_MODEL": "old-model"},
            {"PILOT_CHAT_API_KEY": "bad\nheader"},
            {"PILOT_CHAT_ALLOW_LOOPBACK_HTTP": False},
        ]:
            with self.subTest(config=tuple(off)), self.settings(**off):
                self.assertFalse(provider.enabled(self.demo))
                with self.assertRaises(provider.ProviderError):
                    list(provider.stream(self.demo, _MESSAGES))
        self.assertEqual(self.server.calls, [])

    def test_base_url_requires_https_or_explicit_literal_loopback(self):
        for base in (
            "http://provider.example.org:9000/v1",
            "http://127.0.0.1.invalid:8080",
            "https://user:pass@provider.invalid/",
            "https://provider.invalid/v1?key=x",
            "https://provider.invalid/v1#other",
            "https://provider.invalid:999999",
            "https://[bad",
            "https://host\nx",
            "",
        ):
            with self.settings(PILOT_CHAT_BASE_URL=base):
                self.assertFalse(provider.enabled(self.demo))
        with self.settings(PILOT_CHAT_BASE_URL="https://api.deepseek.com"):
            self.assertTrue(provider.enabled(self.demo))
            body = provider._body(provider._endpoint(), _MESSAGES, 128, True)
            self.assertEqual(json.loads(body)["thinking"], {"type": "disabled"})
            self.assertEqual(json.loads(body)["max_tokens"], 128)

    @override_settings(PILOT_CHAT_BASE_URL="https://api.openai.com/v1", PILOT_CHAT_MODEL="o3-mini")
    def test_openai_completion_limits_work_for_stream_and_json(self):
        for streaming in (False, True):
            body = provider._body(provider._endpoint(), _MESSAGES, 850, streaming, not streaming)
            payload = json.loads(body)
            self.assertNotIn("max_tokens", payload)
            self.assertEqual(payload["max_completion_tokens"], 850 + 1024)
            self.assertNotIn("thinking", payload)
            self.assertEqual(payload["stream"], streaming)
            if not streaming:
                self.assertEqual(payload["response_format"], {"type": "json_object"})

    @override_settings(PILOT_CHAT_BASE_URL="https://api.openai.com/")
    def test_openai_classification_reserves_reasoning_budget_with_a_cap(self):
        url = provider._endpoint()
        self.assertEqual(url.path, "/v1")
        for model, limit, expected in (
            ("o3-mini", 32, 1056),
            ("gpt-5", 32, 1056),
            ("gpt-5.1", 4000, 4096),
            ("gpt-4o-mini", 32, 32),
        ):
            with self.subTest(model=model), self.settings(PILOT_CHAT_MODEL=model):
                payload = json.loads(provider._body(url, _MESSAGES, limit, False))
                self.assertEqual(payload["max_completion_tokens"], expected)
        with self.settings(PILOT_CHAT_BASE_URL=self.url, PILOT_CHAT_MODEL="o3-mini"):
            payload = json.loads(provider._body(provider._endpoint(), _MESSAGES, 32, False))
            self.assertEqual(payload["max_tokens"], 32)
            self.assertNotIn("max_completion_tokens", payload)

    def test_classify_uses_only_text_and_never_passes_reasoning_or_follows_proxies(self):
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            self.assertEqual(provider.complete(self.demo, _MESSAGES, max_tokens=20), "route")
        path, auth, payload = self.server.calls[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(auth, "Bearer " + _KEY)
        self.assertEqual(
            (payload["model"], payload["max_tokens"], payload["stream"]), ("test-model", 20, False)
        )
        self.assertNotIn("thinking", payload)
        self.assertNotIn("internal", str(payload))
        self.assertNotIn(_KEY, str(payload))
        self.assertEqual(payload["messages"][1], _MESSAGES[1])

    def test_stream_yields_before_the_last_event_and_skips_metadata(self):
        gate = threading.Event()
        second_sent = threading.Event()
        self.addCleanup(gate.set)

        def wait_for_reader():
            gate.wait(2)
            second_sent.set()

        line = _frame("投影")
        split = line.index("投".encode()) + 1
        self.server.reply = (
            200,
            _SSE,
            [
                b": keep-alive\r\n\r\n",
                _frame(role="assistant"),
                _frame(reasoning_content="internal"),
                line[:split],
                line[split:],
                wait_for_reader,
                _frame("设备"),
                _frame("", "stop"),
                b'data: {"choices": [], "usage": {}}\n\n',
                _DONE,
            ],
        )
        result = provider.stream(self.demo, _MESSAGES)
        self.addCleanup(result.close)
        self.assertEqual(next(result), "投影")
        self.assertFalse(second_sent.is_set())
        gate.set()
        self.assertEqual(list(result), ["设备"])
        self.assertTrue(self.server.calls[0][2]["stream"])

    def test_json_mode_is_optional_and_secret_reflection_is_blocked_across_chunks(self):
        body = json.dumps({"choices": [{"message": {"content": _KEY}}]}).encode()
        self.server.reply = 200, _JSON, [body]
        with self.assertRaises(provider.ProviderError):
            provider.complete(self.demo, _MESSAGES, json_object=True)
        self.assertEqual(self.server.calls[-1][2]["response_format"], {"type": "json_object"})
        self.server.reply = 200, _SSE, [_frame("建议" + _KEY[:8]), _frame(_KEY[8:]), _DONE]
        result = provider.stream(self.demo, _MESSAGES)
        self.assertEqual(next(result), "建议")
        with self.assertRaises(provider.ProviderError):
            next(result)

    def test_sse_broken_or_incomplete_response_never_looks_complete(self):
        for body in [
            [_frame("不完整")],
            [b'data: {"error":{"message":"sensitive"}}\n\n', _DONE],
            [_frame(""), _DONE],
            [_frame("截断", "length"), _DONE],
            [_frame("过滤", "content_filter"), _DONE],
            [b"data: \xff\n\n", _DONE],
            [b"data: " + b"x" * provider._MAX_EVENT + b"\n\n", _DONE],
        ]:
            self.server.reply = 200, _SSE, body
            with self.assertRaises(provider.ProviderError) as err:
                list(provider.stream(self.demo, _MESSAGES))
            self.assertNotIn("sensitive", str(err.exception))

    def test_malformed_classification_cannot_be_used(self):
        for body in (
            b"{}",
            b"not json",
            b'{"choices":[{"message":{"content":""}}]}',
            b'{"choices":[{"message":{"content":{}}}]}',
            b'{"choices":[{"message":{"content":"a"},"finish_reason":"length"}]}',
        ):
            self.server.reply = 200, _JSON, [body]
            with self.assertRaises(provider.ProviderError):
                provider.complete(self.demo, _MESSAGES)

    def test_remote_authorization_redirect_overload_and_bad_gateway_errors_are_safe(self):
        for i, status in enumerate([401, 402, 403, 307, 429, 500, 504], 1):
            self.server.reply = status, _JSON, [f'{{"error":"secret {_KEY}"}}'.encode()]
            with self.assertRaises(provider.ProviderError) as err:
                provider.complete(self.demo, _MESSAGES)
            self.assertNotIn("secret", str(err.exception))
            self.assertNotIn(_KEY, str(err.exception))
            self.assertEqual(len(self.server.calls), i)

    def test_cancel_releases_capacity_and_user_burst_is_limited(self):
        self.server.reply = 200, _SSE, [_frame("回复"), _DONE]
        with (
            patch.object(provider, "_slots", threading.BoundedSemaphore(1)),
            patch.object(provider, "_PER_MINUTE", 3),
        ):
            result = provider.stream(self.demo, _MESSAGES)
            self.assertEqual(next(result), "回复")
            with self.assertRaisesRegex(provider.ProviderError, "请求较多"):
                provider.complete(self.demo, _MESSAGES)
            result.close()
            self.assertEqual(list(provider.stream(self.demo, _MESSAGES)), ["回复"])
            with self.assertRaisesRegex(provider.ProviderError, "请求较多"):
                list(provider.stream(self.demo, _MESSAGES))
        self.assertEqual(len(self.server.calls), 2)

    @override_settings(PILOT_CHAT_TIMEOUT=0.15)
    def test_timeout_is_safe_even_when_upstream_keeps_sending_heartbeats(self):
        self.server.reply = 200, _SSE, [b": keep-alive\n\n", lambda: threading.Event().wait(0.03)] * 20
        with self.assertRaisesRegex(provider.ProviderError, "超时"):
            list(provider.stream(self.demo, _MESSAGES))
