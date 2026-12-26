"""Full web path to a synthetic OpenAI-compatible HTTP endpoint. Never contacts an outside provider."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.test import LiveServerTestCase, override_settings
from flow.models import Conversation, Inquiry, Project


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers.get("Authorization"), body))
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "text/event-stream" if body["stream"] else "application/json",
        )
        self.end_headers()
        if body["stream"]:
            prompt = body["messages"][0]["content"]
            if "只输出可编辑" in prompt:
                content = [
                    "请确认本次活动是否需要投影。",
                    "我们会根据你的回复继续协调教室。",
                ]
            else:
                content = ["**先核对材料**\n", "请记录需要跟进的问题。[1]"]
            for piece in content:
                data = json.dumps({"choices": [{"delta": {"content": piece}}]}, ensure_ascii=False)
                self.wfile.write(("data: " + data + "\n\n").encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            answer = "support"
            if body.get("response_format"):
                payload = json.loads(body["messages"][-1]["content"])
                quote = payload["资料"][0]["text"]
                answer = json.dumps(
                    {"answer": quote, "references": [{"n": 1, "quote": quote}]},
                    ensure_ascii=False,
                )
            result = {"choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}
            self.wfile.write(json.dumps(result).encode())


class ChatBrowser(LiveServerTestCase):
    host = "127.0.0.1"
    static_handler = staticmethod(lambda handler: handler)

    def test_conversations(self):
        with (
            ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server,
            TemporaryDirectory() as folder,
        ):
            server.seen = []
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with override_settings(
                    RUNTIME=Path(folder),
                    MEDIA_ROOT=Path(folder) / "uploads",
                    PILOT_DEMO=True,
                    PILOT_QUICK=True,
                    PILOT_ASSISTANTS=True,
                    PILOT_CHAT_SCOPE="demo",
                    PILOT_CHAT_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                    PILOT_CHAT_ALLOW_LOOPBACK_HTTP=True,
                    PILOT_CHAT_MODEL="接口测试",
                    PILOT_CHAT_API_KEY="test-only-key",
                    SESSION_COOKIE_SECURE=False,
                    CSRF_COOKIE_SECURE=False,
                    SECURE_SSL_REDIRECT=False,
                    SECURE_HSTS_SECONDS=0,
                ):
                    call_command("seed_trial", stdout=StringIO())
                    call_command("seed_trial", assistants=True, stdout=StringIO())
                    env = {
                        k: v
                        for k, v in os.environ.items()
                        if k == "PILOT_SCREENSHOTS"
                        or not k.startswith(("PILOT_", "OPENAI_", "DEEPSEEK_", "PGPASSWORD"))
                    }
                    subprocess.run(
                        [
                            "node",
                            str(Path(__file__).with_name("chat.cjs")),
                            self.live_server_url,
                        ],
                        cwd=folder,
                        env=env,
                        check=True,
                        timeout=110,
                    )
                    self.assertTrue(
                        Inquiry.objects.filter(
                            question="咨询校内报销", answer="请带好凭证，先来中心咨询。"
                        ).exists()
                    )
                    self.assertFalse(
                        Conversation.objects.filter(owner__username="demo.student").exclude(turns=[]).exists()
                    )
                    self.assertEqual(
                        Project.objects.get(title__contains="青苗实验室").support_requests.get().status,
                        "supplement",
                    )
                    self.assertTrue(any(b["stream"] for _, _, b in server.seen))
                    self.assertTrue(any(b.get("response_format") for _, _, b in server.seen))
                    self.assertTrue(any(len(b["messages"]) >= 4 for _, _, b in server.seen))
                    for path, key, _ in server.seen:
                        self.assertEqual(path, "/v1/chat/completions")
                        self.assertEqual(key, "Bearer test-only-key")
            finally:
                server.shutdown()
