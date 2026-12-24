# -*- coding: utf-8 -*-
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx

from app.llm import (
    _choice_text, _read_sse, _read_genai_sse, _stream_options,
    _explain, _is_connect_err, _is_read_err, _is_timeout_err,
)


class _FakeSSE:
    def __init__(self, text: str):
        self.text = text

    async def aiter_text(self):
        yield self.text


def test_stream_options_ask_obfuscation():
    assert _stream_options(True) == {"include_usage": True, "include_obfuscation": True}
    assert _stream_options(False) == {"include_usage": True}
    print("stream_options keepalive fields ok")


def test_empty_content_not_replaced_by_reasoning():
    obj = {
        "choices": [{
            "delta": {"role": "assistant", "content": "", "reasoning_content": "先想一想"},
        }]
    }
    assert _choice_text(obj) == ""
    obj2 = {"choices": [{"delta": {"content": "{\"edits\":[]}"}}]}
    assert _choice_text(obj2) == '{"edits":[]}'
    print("empty content heartbeat not merged ok")


def test_read_sse_keeps_ping_and_body():
    raw = (
        ": PING\n\n"
        "event: ping\n"
        "data: {}\n\n"
        "data: " + json.dumps({
            "choices": [{"delta": {"content": "", "role": "assistant"}}]
        }) + "\n\n"
        "data: " + json.dumps({
            "choices": [{"delta": {"content": "{\"ok\":true}"}}]
        }) + "\n\n"
        "data: [DONE]\n"
    )
    text, usage = asyncio.run(_read_sse(_FakeSSE(raw)))
    assert text == '{"ok":true}', text
    assert usage == {}
    print("sse ping comments skipped ok")


def test_read_genai_ping_and_thoughts():
    ping = ": PING\n\n"
    thought = json.dumps({
        "candidates": [{"content": {"parts": [{"thought": True, "text": "hmm"}]}}]
    })
    body = json.dumps({
        "candidates": [{"content": {"parts": [{"text": "{\"edits\":[]}"}]}}]
    })
    raw = ping + "data: " + thought + "\n\n" + "data: " + body + "\n\n"
    text, _ = asyncio.run(_read_genai_sse(_FakeSSE(raw)))
    assert text == '{"edits":[]}', text
    print("genai ping+thought skipped ok")


def test_read_error_copy_and_retry_flag():
    url = "https://cdn.12ai.org/v1/chat/completions"
    msg = str(_explain(httpx.ReadError(""), url, 300))
    assert "读流中断" in msg, msg
    assert "无法连接" not in msg, msg
    proto = str(_explain(httpx.RemoteProtocolError("Server disconnected without sending a response."), url, 300))
    assert "读流中断" in proto and "无法连接" not in proto, proto
    conn = str(_explain(httpx.ConnectError("timed out"), url, 300))
    assert "无法连接" in conn, conn
    assert _is_read_err(httpx.ReadError(""))
    assert _is_read_err(Exception("cdn.12ai.org 读流中断：ReadError"))
    assert not _is_connect_err(httpx.ReadError(""))
    assert _is_connect_err(Exception("无法连接 cdn.12ai.org：ConnectError"))
    print("read error copy not connect ok")


def test_notify_retry_callback():
    from app.llm import _notify_retry
    seen = []
    _notify_retry(
        seen.append,
        httpx.ConnectTimeout(""),
        "https://cdn.12ai.org/v1/chat/completions",
        300,
        16,
        1,
        4,
        2,
    )
    assert seen, seen
    assert "第 1/4 次失败" in seen[0], seen[0]
    assert "2s 后重试第 2 次" in seen[0], seen[0]
    assert "实际 16s" in seen[0], seen[0]
    print("notify retry ok", seen[0])


def test_timeout_message_uses_elapsed_not_limit():
    url = "https://cdn.12ai.org/v1/chat/completions"
    conn = str(_explain(httpx.ConnectTimeout(""), url, 300, elapsed_s=21, attempts=4))
    assert "实际 21s" in conn, conn
    assert "连接限额 15s" in conn, conn
    assert "共试 4 次" in conn, conn
    assert "300" not in conn, conn
    read_t = str(_explain(httpx.ReadTimeout(""), url, 300, elapsed_s=21, attempts=4))
    assert "实际 21s" in read_t, read_t
    assert "限额 300s" in read_t, read_t
    assert "LLM 调用超时（300s" not in read_t, read_t
    assert _is_timeout_err(httpx.ConnectTimeout(""))
    assert _is_timeout_err(httpx.ReadTimeout(""))
    print("timeout message elapsed ok", conn, "/", read_t)


if __name__ == "__main__":
    test_stream_options_ask_obfuscation()
    test_empty_content_not_replaced_by_reasoning()
    test_read_sse_keeps_ping_and_body()
    test_read_genai_ping_and_thoughts()
    test_read_error_copy_and_retry_flag()
    test_notify_retry_callback()
    test_timeout_message_uses_elapsed_not_limit()
    print("ALL OK")
