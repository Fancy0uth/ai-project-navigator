"""Bounded, server-configured Chat Completions transport. Never follows redirects or proxies."""

import http.client
import json
import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from threading import BoundedSemaphore, Timer
from time import monotonic
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache

from .core import is_demo, role

# Keep WSGI workers available for normal forms while an upstream provider is slow.
_slots = BoundedSemaphore(4)
_PER_MINUTE = 30
_MAX_BYTES = 2 * 1024 * 1024
_MAX_EVENT = 128 * 1024
_INVALID = "助手返回的内容无法使用，请重试。"
_BUSY = "助手请求较多，请稍后重试。"
_TIMEOUT = "助手响应超时，请稍后重试。"
_UNAVAILABLE = "暂时无法连接助手，请稍后重试。"


class ProviderError(Exception):
    """The message can be displayed to the user. Never interpolate provider error bodies."""


def _endpoint():
    base = settings.PILOT_CHAT_BASE_URL
    if not isinstance(base, str) or not re.fullmatch(r"[A-Za-z0-9._:/\[\]-]+", base):
        return None
    try:
        url = urlsplit(base)
        if not url.hostname or url.port == 0 or url.path.startswith("//"):
            return None
        if url.scheme == "https":
            if url.hostname == "api.openai.com" and url.path in ("", "/"):
                return url._replace(path="/v1")
            return url
        if (
            settings.PILOT_CHAT_ALLOW_LOOPBACK_HTTP
            and url.scheme == "http"
            and url.hostname in ("127.0.0.1", "::1")
            and url.port
        ):
            return url
    except ValueError:
        pass
    return None


def enabled(user) -> bool:
    scope = settings.PILOT_CHAT_SCOPE
    key, model = settings.PILOT_CHAT_API_KEY, settings.PILOT_CHAT_MODEL
    return bool(
        settings.PILOT_ASSISTANTS
        and scope in ("demo", "all")
        and isinstance(key, str)
        and re.fullmatch(r"[!-~]{1,4096}", key)
        and isinstance(model, str)
        and model.strip()
        and _endpoint()
        and role(user)
        and (scope == "all" or is_demo(user))
    )


def _limit(user):
    # This deployment uses Django's process-local cache. The account window includes routing.
    key = f"provider:requests:{user.pk}"
    if cache.add(key, 1, timeout=60):
        return
    try:
        if cache.incr(key) > _PER_MINUTE:
            raise ProviderError(_BUSY)
    except ValueError:  # The previous window expired between add and incr.
        cache.add(key, 1, timeout=60)


def _body(url, messages, max_tokens, streaming, json_object=False):
    if not isinstance(messages, (list, tuple)) or not 1 <= len(messages) <= 100:
        raise ProviderError("请缩短对话后重试。")
    clean = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant"):
            raise ProviderError("对话内容格式有误，请重试。")
        text = message.get("content")
        if not isinstance(text, str):
            raise ProviderError("对话内容格式有误，请重试。")
        # No user names, database identifiers, tools or reasoning fields from message objects.
        clean.append({"role": message["role"], "content": text})
    model = settings.PILOT_CHAT_MODEL.strip()
    payload = {
        "model": model,
        "messages": clean,
        "stream": streaming,
    }
    limit = max(1, int(max_tokens))
    if url.hostname == "api.openai.com":
        # OpenAI reasoning models reject max_tokens. Their completion budget
        # includes reasoning tokens, even for a one-word intent classification.
        if re.match(r"^(?:o[0-9]+(?:-|$)|gpt-5(?:[.-]|$))", model):
            limit += 1024
        payload["max_completion_tokens"] = min(limit, 4096)
    else:
        payload["max_tokens"] = min(limit, 4096)
    if url.hostname == "api.deepseek.com":
        payload["thinking"] = {"type": "disabled"}
    if json_object:
        payload["response_format"] = {"type": "json_object"}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(data) > 256 * 1024:
        raise ProviderError("本次对话过长，请减少材料或新建对话。")
    return data


def _check_status(status):
    if status == 200:
        return
    if status in (401, 403):
        raise ProviderError("助手服务授权失败，请联系管理员。")
    if status == 402:
        raise ProviderError("助手服务额度不足，请联系管理员。")
    if status == 429:
        raise ProviderError(_BUSY)
    if status in (408, 504):
        raise ProviderError(_TIMEOUT)
    if status in (400, 413, 422):
        raise ProviderError("助手无法处理本次请求，请缩短输入或联系管理员检查配置。")
    raise ProviderError(_UNAVAILABLE)


def _expire(sock):
    # A stream of keep-alive comments can defeat an ordinary socket inactivity timeout.
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


@contextmanager
def _response(user, messages, max_tokens, streaming, json_object=False):
    if not enabled(user):
        raise ProviderError("当前账号未启用对话服务。")
    _limit(user)
    if not _slots.acquire(blocking=False):
        raise ProviderError(_BUSY)
    try:
        url = _endpoint()
        headers = {
            "Authorization": "Bearer " + settings.PILOT_CHAT_API_KEY,
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if streaming else "application/json",
        }
        payload = _body(url, messages, max_tokens, streaming, json_object)
        path = url.path.rstrip("/") + "/chat/completions"
        client = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        timeout = settings.PILOT_CHAT_TIMEOUT
        connection = client(url.hostname, url.port, timeout=timeout)
        try:
            connection.connect()
            deadline = monotonic() + timeout
            timer = Timer(timeout, _expire, (connection.sock,))
            timer.daemon = True
            timer.start()
            try:
                connection.request("POST", path, payload, headers)
                with connection.getresponse() as response:
                    _check_status(response.status)
                    if response.headers.get_content_type() != headers["Accept"]:
                        raise ProviderError(_INVALID)
                    yield response
            except (OSError, http.client.HTTPException, ProviderError, ValueError):
                if monotonic() >= deadline:
                    raise ProviderError(_TIMEOUT) from None
                raise
            finally:
                timer.cancel()
        finally:
            connection.close()
    except TimeoutError:
        raise ProviderError(_TIMEOUT) from None
    except (OSError, http.client.HTTPException):
        raise ProviderError(_UNAVAILABLE) from None
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError):
        raise ProviderError(_INVALID) from None
    finally:
        _slots.release()


def _content(data, field):
    obj = json.loads(data.decode("utf-8"))
    if not isinstance(obj, dict) or "error" in obj:
        raise ProviderError(_INVALID)
    choices = obj["choices"]
    if field == "delta" and choices == [] and "usage" in obj:
        return ""
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError(_INVALID)
    choice = choices[0]
    reason = choice.get("finish_reason")
    if reason == "length":
        raise ProviderError("助手回复达到长度上限，请缩小问题范围后重试。")
    if reason not in (None, "stop"):
        raise ProviderError("助手未能完整回答，请调整问题后重试。")
    part = choice[field]
    if not isinstance(part, dict):
        raise ProviderError(_INVALID)
    text = part.get("content")
    if text is None:
        return ""
    if not isinstance(text, str) or "\x00" in text or settings.PILOT_CHAT_API_KEY in text:
        raise ProviderError(_INVALID)
    text.encode("utf-8")  # Reject unpaired surrogates before handing text to the web layer.
    return text


def _events(response):
    # HTTPResponse.readline handles TCP and HTTP chunk boundaries, including split UTF-8.
    remaining = _MAX_BYTES
    event = bytearray()
    while True:
        raw = response.readline(_MAX_EVENT + 1)
        if not raw:
            if event:
                yield bytes(event).strip()
            break
        remaining -= len(raw)
        if remaining < 0 or len(raw) > _MAX_EVENT:
            raise ProviderError(_INVALID)
        line = raw.rstrip(b"\r\n")
        if not line and event:
            yield bytes(event).strip()
            event.clear()
        elif line.startswith(b"data:"):
            event.extend(line[5:].lstrip(b" ") + b"\n")
            if len(event) > _MAX_EVENT:
                raise ProviderError(_INVALID)


def stream(user, messages, max_tokens=2048) -> Iterator[str]:
    """Yield visible content only. A broken or incomplete stream must never look complete."""
    has_text = False
    pending = ""
    key = settings.PILOT_CHAT_API_KEY
    with _response(user, messages, max_tokens, True) as response:
        for event in _events(response):
            if event == b"[DONE]":
                if not has_text:
                    raise ProviderError(_INVALID)
                if pending:
                    yield pending
                return
            if event:
                text = pending + _content(event, "delta")
                if text:
                    has_text = has_text or bool(text.strip())
                    # A misconfigured gateway could echo the Authorization value across events.
                    if key in text:
                        raise ProviderError(_INVALID)
                    start = text.find(key[0], max(0, len(text) - len(key) + 1))
                    while start != -1 and not key.startswith(text[start:]):
                        start = text.find(key[0], start + 1)
                    visible, pending = (text[:start], text[start:]) if start != -1 else (text, "")
                    if visible:
                        yield visible
        raise ProviderError("助手回复中断，请重试。")


def complete(user, messages, max_tokens=192, *, json_object=False) -> str:
    """Bounded classification or structured response. Caller validates the JSON schema."""
    with _response(user, messages, max_tokens, False, json_object) as response:
        data = response.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES or response.length:
            raise ProviderError(_INVALID)
        text = _content(data, "message").strip()
        if not text:
            raise ProviderError(_INVALID)
        return text
