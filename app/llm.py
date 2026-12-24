"""OpenAI 兼容 Chat 封装（httpx 异步），默认流式"""
from __future__ import annotations
import json, re, asyncio, time
import httpx
from urllib.parse import urlparse
from .config import (
    LLM_TIMEOUT_DEFAULT, LLM_CONNECT_TIMEOUT, LLM_TEMPERATURE, LLM_RETRIES, LLM_STREAM,
    llm_chat_url, llm_genai_url, api_format_of, resolve_llm, httpx_proxy, httpx_trust_env, catalog_entries,
)

FENCE = chr(96) * 3

class LlmError(Exception):
    pass

def _trunc(s: str, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[:n] + "…"

def _as_text(piece) -> str:
    if piece is None:
        return ""
    if isinstance(piece, str):
        return piece
    if isinstance(piece, list):
        out = []
        for x in piece:
            if isinstance(x, dict):
                out.append(str(x.get("text") or x.get("content") or ""))
            else:
                out.append(str(x or ""))
        return "".join(out)
    if isinstance(piece, dict):
        return str(piece.get("text") or piece.get("content") or "")
    return str(piece)

def _choice_text(obj: dict) -> str:
    """只取正文 content。空 content / reasoning / obfuscation 只用来保活连接，不拼进结果。"""
    ch = ((obj.get("choices") or [{}])[0]) if isinstance(obj, dict) else {}
    delta = ch.get("delta") or {}
    msg = ch.get("message") or {}
    return _as_text(delta.get("content")) or _as_text(msg.get("content")) or ""


def _stream_options(obfuscation: bool) -> dict:
    opts = {"include_usage": True}
    if obfuscation:
        # OpenAI 思考期填充；12ai 若支持会在首字前持续推字节，代理不会当空闲掐流
        opts["include_obfuscation"] = True
    return opts


def _data_url(url: str) -> tuple[str, str]:
    s = str(url or "").strip()
    m = re.match(r"^data:([^;,]+)?(;base64)?,(.+)$", s, re.I | re.S)
    if not m:
        return "", ""
    mime = (m.group(1) or "image/jpeg").strip() or "image/jpeg"
    if (m.group(2) or "").lower() != ";base64":
        return mime, ""
    return mime, re.sub(r"\s+", "", m.group(3) or "")


def _genai_parts(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [{"text": raw}] if raw else []
    if isinstance(raw, list):
        out = []
        for x in raw:
            out.extend(_genai_parts(x) if not isinstance(x, dict) else _genai_part_dict(x))
        return out
    if isinstance(raw, dict):
        return _genai_part_dict(raw)
    return [{"text": str(raw)}]


def _genai_part_dict(x: dict) -> list:
    t = str(x.get("type") or "").lower()
    if t in ("text", "") and (x.get("text") or x.get("content")) and "image_url" not in x:
        txt = str(x.get("text") or x.get("content") or "")
        return [{"text": txt}] if txt else []
    iu = x.get("image_url")
    url = ""
    if isinstance(iu, dict):
        url = str(iu.get("url") or "")
    elif iu:
        url = str(iu)
    elif t in ("image_url", "image"):
        url = str(x.get("url") or x.get("data") or "")
    if url:
        mime, b64 = _data_url(url)
        if b64:
            return [{"inline_data": {"mime_type": mime or "image/jpeg", "data": b64}}]
        return [{"file_data": {"file_uri": url}}]
    txt = str(x.get("text") or x.get("content") or "")
    return [{"text": txt}] if txt else []


def _openai_to_genai_body(messages) -> dict:
    system_parts, contents = [], []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").lower()
        parts = _genai_parts(m.get("content"))
        if not parts:
            continue
        if role == "system":
            system_parts.extend(parts)
            continue
        grole = "model" if role in ("assistant", "model") else "user"
        if contents and contents[-1].get("role") == grole:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": grole, "parts": parts})
    body = {"contents": contents or [{"role": "user", "parts": [{"text": " "}]}]}
    if system_parts:
        body["system_instruction"] = {"parts": system_parts}
    return body


def _genai_text(obj: dict) -> str:
    if not isinstance(obj, dict):
        return ""
    err = obj.get("error")
    if err:
        if isinstance(err, dict):
            raise LlmError(_trunc(str(err.get("message") or err.get("status") or err), 300))
        raise LlmError(_trunc(str(err), 300))
    cands = obj.get("candidates") or []
    if not cands:
        pf = obj.get("promptFeedback") or {}
        br = pf.get("blockReason") or pf.get("block_reason")
        if br:
            raise LlmError("Gemini 拒绝生成：" + str(br))
        return _choice_text(obj)
    parts = (((cands[0] or {}).get("content") or {}).get("parts")) or []
    texts = []
    for p in parts:
        if not isinstance(p, dict) or p.get("thought"):
            continue
        if p.get("text"):
            texts.append(str(p.get("text") or ""))
    return "".join(texts)

async def _read_sse(resp: httpx.Response) -> tuple[str, dict]:
    parts, usage, buf = [], {}, ""
    async for chunk in resp.aiter_text():
        buf += chunk
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            if not line or line.startswith(":"):
                continue
            low = line.lower()
            if low.startswith("event:") and "ping" in low:
                continue
            if not low.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return "".join(parts), usage
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            if obj.get("usage"):
                usage = obj.get("usage") or usage
            piece = _choice_text(obj)
            if piece:
                parts.append(piece)
            err = obj.get("error")
            if err:
                raise LlmError(_trunc(str(err), 300))
    leftover = buf.strip()
    if leftover.lower().startswith("data:"):
        leftover = leftover[5:].strip()
    if leftover and leftover != "[DONE]":
        try:
            obj = json.loads(leftover)
            if isinstance(obj, dict):
                if obj.get("usage"):
                    usage = obj.get("usage") or usage
                piece = _choice_text(obj)
                if piece:
                    parts.append(piece)
        except json.JSONDecodeError:
            pass
    return "".join(parts), usage

def _is_connect_err(e: Exception) -> bool:
    if isinstance(e, httpx.ReadError):
        return False
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    if isinstance(e, httpx.ProxyError):
        return True
    m = str(e or "")
    if re.search(r"ReadError|读流中断", m, re.I):
        return False
    return "无法连接" in m or "ConnectError" in m or "ConnectTimeout" in m or "ProxyError" in m


def _is_read_err(e: Exception) -> bool:
    """流已建立后被掐断：ReadError / 对端断开。不是连不上主机。"""
    if isinstance(e, httpx.ReadError):
        return True
    if isinstance(e, httpx.RemoteProtocolError):
        return True
    m = str(e or "")
    return bool(re.search(
        r"ReadError|RemoteProtocolError|读流中断|incomplete chunked|peer closed|Server disconnected",
        m,
        re.I,
    ))


def _is_timeout_err(e: Exception) -> bool:
    return isinstance(e, (asyncio.TimeoutError, httpx.TimeoutException))


def _notify_retry(on_retry, e, url, timeout_s, elapsed_s, attempt, n_try, wait_s):
    if not on_retry:
        return
    try:
        reason = str(_explain(e, url, timeout_s, elapsed_s=elapsed_s, attempts=1))[:160]
        on_retry("第 %d/%d 次失败：%s，%ds 后重试第 %d 次" % (
            int(attempt), int(n_try), reason, int(wait_s), int(attempt) + 1,
        ))
    except Exception:
        pass


def _cost_suffix(elapsed_s=None, attempts: int = 0, timeout_s=None, connect_s=None) -> str:
    bits = []
    if elapsed_s is not None:
        bits.append("实际 %.0fs" % max(0.0, float(elapsed_s)))
    if connect_s:
        bits.append("连接限额 %ds" % int(connect_s))
    elif timeout_s:
        bits.append("限额 %ds" % int(timeout_s))
    if attempts and attempts > 1:
        bits.append("共试 %d 次" % int(attempts))
    return "（" + "，".join(bits) + "）" if bits else ""


def _explain(e: Exception, url: str, timeout_s: float, *, elapsed_s=None, attempts: int = 0) -> LlmError:
    host = urlparse(url).hostname or ""
    where = host or "模型服务"
    tries = attempts if attempts > 0 else 1
    if isinstance(e, httpx.ConnectTimeout):
        return LlmError(
            f"无法连接 {where}：连接超时"
            + _cost_suffix(elapsed_s, tries, connect_s=LLM_CONNECT_TIMEOUT)
        )
    if _is_timeout_err(e):
        return LlmError(
            f"LLM 调用超时，{where}"
            + _cost_suffix(elapsed_s, tries, timeout_s=timeout_s)
        )
    if _is_read_err(e):
        inner = (str(e) or "").strip() or type(e).__name__
        return LlmError(f"{where} 读流中断：{inner}" + _cost_suffix(elapsed_s, tries))
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        inner = (str(e) or "").strip() or type(e).__name__
        return LlmError(f"无法连接 {where}：{inner}" + _cost_suffix(elapsed_s, tries, connect_s=LLM_CONNECT_TIMEOUT))
    msg = (str(e) or "").strip() or type(e).__name__
    low = msg.lower()
    if "accountoverdue" in low or "overdue balance" in low:
        return LlmError("火山账户欠费（AccountOverdueError），请到火山引擎控制台充值后再调用")
    if msg.startswith("HTTP 401") or "invalid token" in low or "incorrect api key" in low or "unauthorized" in low:
        return LlmError("API 密钥无效或未授权，请在管理后台检查 Gemini 配置")
    if msg.startswith("HTTP 429") or "rate limit" in low or "too many requests" in low:
        return LlmError("API 调用过于频繁或已达限额（HTTP 429），请稍后重试")
    if any(x in low for x in (
        "insufficient", "quota", "balance", "余额", "欠费", "credit", "billing",
        "exceeded your current quota", "resource_exhausted",
    )):
        return LlmError("API 余额不足或配额用尽，请充值后重试")
    if msg.startswith("HTTP 502") or msg.startswith("HTTP 503") or msg.startswith("HTTP 504"):
        extra = msg.split(":", 1)[-1].strip()
        core = f"{where} 返回 {msg[:8].strip()}" + ("（空响应）" if not extra else "：" + extra[:180])
        return LlmError(core + _cost_suffix(elapsed_s, tries))
    if isinstance(e, LlmError):
        extra = _cost_suffix(elapsed_s, tries)
        return LlmError(str(e) + extra) if extra and extra[1:-1] not in str(e) else e
    return LlmError(type(e).__name__ + ": " + msg[:300] + _cost_suffix(elapsed_s, tries))


def _temp_of(prof) -> float:
    temp = (prof or {}).get("temperature")
    try:
        return float(temp) if temp not in (None, "") else LLM_TEMPERATURE
    except (TypeError, ValueError):
        return LLM_TEMPERATURE


def _strip_think(s: str) -> str:
    t = str(s or "")
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S | re.I)
    t = re.sub(r"<reasoning>.*?</reasoning>", "", t, flags=re.S | re.I)
    return t.strip()


async def _read_genai_sse(resp: httpx.Response) -> tuple[str, dict]:
    parts, usage, buf = [], {}, ""
    async for chunk in resp.aiter_text():
        buf += chunk
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            line = line.strip()
            if not line or line.startswith(":"):
                continue
            low = line.lower()
            if low.startswith("event:") and "ping" in low:
                continue
            data = line[5:].strip() if low.startswith("data:") else line
            if data == "[DONE]":
                return "".join(parts), usage
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            um = obj.get("usageMetadata") or obj.get("usage") or {}
            if um:
                usage = um
            piece = _genai_text(obj)
            if piece:
                parts.append(piece)
    leftover = buf.strip()
    if leftover.lower().startswith("data:"):
        leftover = leftover[5:].strip()
    if leftover and leftover != "[DONE]":
        try:
            obj = json.loads(leftover)
            if isinstance(obj, dict):
                um = obj.get("usageMetadata") or obj.get("usage") or {}
                if um:
                    usage = um
                piece = _genai_text(obj)
                if piece:
                    parts.append(piece)
        except (json.JSONDecodeError, LlmError):
            pass
    return "".join(parts), usage


async def chat(messages, *, json_mode: bool = False, timeout_s: float = LLM_TIMEOUT_DEFAULT, model=None, retries=None, apply_profile_timeout: bool = True, profile=None, on_retry=None):
    if isinstance(profile, dict) and profile.get("apiKey") and (profile.get("baseUrl") or profile.get("model") or profile.get("id")):
        prof = dict(profile)
        if not prof.get("model"):
            prof["model"] = prof.get("id") or ""
    else:
        try:
            prof = resolve_llm(model)
        except ValueError as e:
            raise LlmError(str(e))
    if apply_profile_timeout and prof.get("timeoutSec"):
        timeout_s = float(prof["timeoutSec"])
    if api_format_of(prof.get("apiFormat")) == "genai":
        return await _chat_genai(prof, messages, json_mode=json_mode, timeout_s=timeout_s, retries=retries, on_retry=on_retry)
    return await _chat_openai(prof, messages, json_mode=json_mode, timeout_s=timeout_s, retries=retries, on_retry=on_retry)


async def _chat_openai(prof, messages, *, json_mode: bool, timeout_s: float, retries, on_retry=None):
    url = llm_chat_url(prof["baseUrl"])
    use_stream = bool(prof.get("stream")) if "stream" in prof else bool(LLM_STREAM)
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + prof["apiKey"],
        "Accept": "text/event-stream" if use_stream else "application/json",
    }
    last_err = None
    with_effort = bool(prof.get("reasoningEffort"))
    with_json = bool(json_mode)
    with_stream_opts = True
    with_obfuscation = True
    with_search = bool(prof.get("enableSearch"))
    search_style = "google" if with_search else ""
    # 流式时打开 thinking，网关会推 thought/空 delta，思考期连接上持续有字节
    if "enableThinking" in (prof or {}):
        with_thinking = True
        thinking_val = bool(prof.get("enableThinking"))
    else:
        with_thinking = bool(use_stream)
        thinking_val = True if with_thinking else None
    trust = httpx_trust_env()
    timeout = httpx.Timeout(timeout_s, connect=LLM_CONNECT_TIMEOUT)
    n_try = int(retries) if retries is not None else LLM_RETRIES
    if n_try < 1:
        n_try = 1
    proxy = httpx_proxy()
    if proxy:
        n_try = max(n_try, 2)
    t0 = time.monotonic()
    attempt = 0
    while True:
        attempt_t0 = time.monotonic()
        payload = {"model": prof["model"], "messages": messages, "temperature": _temp_of(prof), "stream": use_stream}
        if use_stream and with_stream_opts:
            payload["stream_options"] = _stream_options(with_obfuscation)
        if with_effort and prof.get("reasoningEffort"):
            payload["reasoning_effort"] = prof["reasoningEffort"]
        if with_json:
            payload["response_format"] = {"type": "json_object"}
        if with_thinking:
            payload["enable_thinking"] = bool(thinking_val)
        if with_search and search_style == "google":
            payload["tools"] = [{"google_search": {}}]
        elif with_search and search_style == "type":
            payload["tools"] = [{"type": "google_search"}]
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=trust, proxy=proxy) as client:
                if use_stream:
                    async with client.stream("POST", url, headers=headers, json=payload) as r:
                        if r.status_code >= 400:
                            body = (await r.aread()).decode("utf-8", "replace")
                            raise LlmError(f"HTTP {r.status_code}: {_trunc(body, 300)}")
                        content, usage = await asyncio.wait_for(_read_sse(r), timeout=timeout_s)
                else:
                    r = await client.post(url, headers={**headers, "Accept": "application/json"}, json=payload)
                    if r.status_code >= 400:
                        raise LlmError(f"HTTP {r.status_code}: {_trunc(r.text, 300)}")
                    try:
                        data = r.json()
                    except json.JSONDecodeError:
                        data = _decode_json_object(r.text or "")
                    content = _choice_text(data)
                    usage = (data.get("usage") or {}) if isinstance(data, dict) else {}
            return {"content": _strip_think(content or ""), "usage": usage or {}}
        except Exception as e:  # noqa: BLE001
            last_err = e
            m = str(e)
            if with_search and m.startswith("HTTP 400") and re.search("tool|search|google_search|unknown|unexpected|invalid", m, re.I):
                if search_style == "google":
                    search_style = "type"
                    continue
                with_search = False
                continue
            if with_thinking and m.startswith("HTTP 400") and re.search("think|reason|effort|未知|unknown|unexpected|invalid", m, re.I):
                with_thinking = False
                continue
            if with_effort and m.startswith("HTTP 400") and re.search("reason|thinking|effort|未知|unknown|unexpected|invalid", m, re.I):
                with_effort = False
                continue
            if with_json and m.startswith("HTTP 400") and re.search("json|response_format|schema", m, re.I):
                with_json = False
                continue
            if (
                use_stream and with_stream_opts and with_obfuscation
                and m.startswith("HTTP 400")
                and re.search("obfuscat|stream_options|unknown|unexpected|invalid", m, re.I)
            ):
                with_obfuscation = False
                continue
            if use_stream and with_stream_opts and m.startswith("HTTP 400") and re.search("stream_options|include_usage", m, re.I):
                with_stream_opts = False
                continue
            if use_stream and m.startswith("HTTP 400") and re.search("stream", m, re.I):
                use_stream = False
                continue
            if proxy and _is_connect_err(e):
                proxy = None
                continue
            if m.startswith("HTTP 4") and "HTTP 429" not in m:
                break
            attempt += 1
            if attempt >= n_try:
                break
            wait_s = 2 * min(attempt, 4) if (_is_read_err(e) or _is_timeout_err(e)) else 5 * min(attempt, 2)
            _notify_retry(on_retry, e, url, timeout_s, time.monotonic() - attempt_t0, attempt, n_try, wait_s)
            await asyncio.sleep(wait_s)
    raise _explain(
        last_err or LlmError("LLM 调用失败"), url, timeout_s,
        elapsed_s=time.monotonic() - t0, attempts=attempt if attempt > 0 else 1,
    )


async def _chat_genai(prof, messages, *, json_mode: bool, timeout_s: float, retries, on_retry=None):
    use_stream = bool(prof.get("stream")) if "stream" in prof else bool(LLM_STREAM)
    url = llm_genai_url(prof.get("baseUrl") or "", prof.get("model") or prof.get("id") or "", stream=use_stream)
    key = str(prof.get("apiKey") or "")
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + key,
        "x-goog-api-key": key,
        "Accept": "text/event-stream" if use_stream else "application/json",
    }
    last_err = None
    with_effort = bool(prof.get("reasoningEffort"))
    with_json = bool(json_mode)
    include_thoughts = True
    with_search = bool(prof.get("enableSearch"))
    search_style = "google" if with_search else ""
    trust = httpx_trust_env()
    timeout = httpx.Timeout(timeout_s, connect=LLM_CONNECT_TIMEOUT)
    n_try = int(retries) if retries is not None else LLM_RETRIES
    if n_try < 1:
        n_try = 1
    proxy = httpx_proxy()
    if proxy:
        n_try = max(n_try, 2)
    body_base = _openai_to_genai_body(messages)
    t0 = time.monotonic()
    attempt = 0
    while True:
        attempt_t0 = time.monotonic()
        url = llm_genai_url(prof.get("baseUrl") or "", prof.get("model") or prof.get("id") or "", stream=use_stream)
        payload = dict(body_base)
        gen_cfg = {"temperature": _temp_of(prof)}
        if with_json:
            gen_cfg["responseMimeType"] = "application/json"
        if with_effort and prof.get("reasoningEffort"):
            think = {
                "thinkingLevel": str(prof.get("reasoningEffort") or "medium").lower(),
            }
            if use_stream and include_thoughts:
                think["includeThoughts"] = True
            gen_cfg["thinkingConfig"] = think
        payload["generationConfig"] = gen_cfg
        if with_search and search_style == "google":
            payload["tools"] = [{"google_search": {}}]
        elif with_search and search_style == "retrieval":
            payload["tools"] = [{"google_search_retrieval": {}}]
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=trust, proxy=proxy) as client:
                if use_stream:
                    async with client.stream("POST", url, headers=headers, json=payload) as r:
                        if r.status_code >= 400:
                            body = (await r.aread()).decode("utf-8", "replace")
                            raise LlmError(f"HTTP {r.status_code}: {_trunc(body, 300)}")
                        content, usage = await asyncio.wait_for(_read_genai_sse(r), timeout=timeout_s)
                else:
                    r = await client.post(url, headers={**headers, "Accept": "application/json"}, json=payload)
                    if r.status_code >= 400:
                        raise LlmError(f"HTTP {r.status_code}: {_trunc(r.text, 300)}")
                    try:
                        data = r.json()
                    except json.JSONDecodeError:
                        data = _decode_json_object(r.text or "")
                    if not isinstance(data, dict):
                        data = {}
                    content = _genai_text(data)
                    usage = data.get("usageMetadata") or data.get("usage") or {}
            return {"content": content or "", "usage": usage or {}}
        except Exception as e:  # noqa: BLE001
            last_err = e
            m = str(e)
            if with_search and m.startswith("HTTP 400") and re.search("tool|search|google_search|retrieval|unknown|unexpected|invalid", m, re.I):
                if search_style == "google":
                    search_style = "retrieval"
                    continue
                with_search = False
                continue
            if (
                use_stream and include_thoughts and with_effort
                and m.startswith("HTTP 400")
                and re.search("includeThought|thoughts", m, re.I)
            ):
                include_thoughts = False
                continue
            if with_effort and m.startswith("HTTP 400") and re.search("think|reason|effort|unknown|unexpected|invalid|未知", m, re.I):
                with_effort = False
                continue
            if with_json and m.startswith("HTTP 400") and re.search("json|mime|responseMimeType|schema", m, re.I):
                with_json = False
                continue
            if use_stream and m.startswith("HTTP 400") and re.search("stream|sse|alt", m, re.I):
                use_stream = False
                continue
            if proxy and _is_connect_err(e):
                proxy = None
                continue
            if m.startswith("HTTP 4") and "HTTP 429" not in m:
                break
            attempt += 1
            if attempt >= n_try:
                break
            wait_s = 2 * min(attempt, 4) if (_is_read_err(e) or _is_timeout_err(e)) else 5 * min(attempt, 2)
            _notify_retry(on_retry, e, url, timeout_s, time.monotonic() - attempt_t0, attempt, n_try, wait_s)
            await asyncio.sleep(wait_s)
    raise _explain(
        last_err or LlmError("LLM 调用失败"), url, timeout_s,
        elapsed_s=time.monotonic() - t0, attempts=attempt if attempt > 0 else 1,
    )


async def probe_models(model_id=None) -> dict:
    """对已配置模型发一条极短 chat，返回不含密钥的连通性结果。"""
    want = str(model_id or "").strip()
    rows = catalog_entries()
    if want:
        hit = [p for p in rows if p.get("id") == want]
        if not hit:
            from .config import model_family
            fam = model_family(want)
            hit = [p for p in rows if model_family(p.get("id") or "") == fam]
        rows = hit
    if not rows:
        return {"ok": False, "error": "没有可检测的模型", "results": []}
    out = []
    for p in rows:
        item = {
            "id": p.get("id") or "",
            "label": p.get("label") or p.get("id") or "",
            "ok": False,
            "ms": 0,
            "error": "",
            "detail": "",
        }
        if not p.get("ready"):
            item["error"] = "未配置密钥或请求地址"
            out.append(item)
            continue
        t0 = time.monotonic()
        try:
            r = await chat(
                [{"role": "user", "content": "只回复一个字：通"}],
                json_mode=False,
                timeout_s=25,
                model=p.get("id"),
                retries=1,
                apply_profile_timeout=False,
            )
            item["ms"] = int((time.monotonic() - t0) * 1000)
            text = (r.get("content") or "").strip()
            item["ok"] = True
            item["detail"] = ("已连通，回复「" + text[:24] + "」") if text else "已连通"
        except Exception as e:
            item["ms"] = int((time.monotonic() - t0) * 1000)
            item["ok"] = False
            item["error"] = str(_explain(e, llm_chat_url(p.get("baseUrl") or "") if api_format_of(p.get("apiFormat")) != "genai" else llm_genai_url(p.get("baseUrl") or "", p.get("id") or ""), 25))[:240]
        out.append(item)
    return {"ok": all(x.get("ok") for x in out), "results": out}

_CTRL_IN_JSON = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _escape_ctrl_in_json_strings(s: str) -> str:
    """JSON 字符串字面量里的裸控制字符（\\n/\\t/\\x0b 等）转成合法转义；字面量外的换行不动。"""
    out = []
    in_str = False
    esc = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if not in_str:
            if ch == '"':
                in_str = True
            out.append(ch)
            i += 1
            continue
        if esc:
            out.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\":
            out.append(ch)
            esc = True
            i += 1
            continue
        if ch == '"':
            in_str = False
            out.append(ch)
            i += 1
            continue
        o = ord(ch)
        if o < 32:
            if ch == "\r" and i + 1 < n and s[i + 1] == "\n":
                out.append("\\n")
                i += 2
                continue
            out.append(_CTRL_IN_JSON.get(ch) or ("\\u%04x" % o))
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _decode_json_object(s: str):
    last = None
    repaired = _escape_ctrl_in_json_strings(s)
    for cand in (s, repaired) if repaired != s else (s,):
        a = cand.find("{")
        if a < 0:
            continue
        for strict in (True, False):
            try:
                obj, _ = json.JSONDecoder(strict=strict).raw_decode(cand, a)
                return obj
            except json.JSONDecodeError as e:
                last = e
    if (s or "").find("{") < 0:
        raise json.JSONDecodeError("未找到 JSON 对象", s or "", 0)
    raise last or json.JSONDecodeError("JSON 解析失败", s or "", 0)


def _strip_json_fence(text: str) -> str:
    s = str(text or "").strip().lstrip("\ufeff")
    fence = chr(96) * 3
    s = re.sub("^" + fence + "(?:json)?", "", s, flags=re.I).strip()
    if s.endswith(fence):
        s = s[: -len(fence)].strip()
    return s


def _repair_json_commas(s: str) -> str:
    prev = None
    out = str(s or "")
    while prev != out:
        prev = out
        out = re.sub(r",\s*([}\]])", r"\1", out)
    return out


def _salvage_clauses_array(s: str) -> dict | None:
    """分类 JSON 损坏时，尽量从 clauses 数组中捞出完整对象。"""
    text = str(s or "")
    m = re.search(r'"clauses"\s*:\s*\[', text, re.I)
    if not m:
        return None
    start = text.find("[", m.start())
    if start < 0:
        return None
    depth = 0
    end = -1
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                end = i
                break
    if end < 0:
        return None
    arr_body = text[start + 1:end]
    clauses = []
    obj_depth = 0
    obj_start = -1
    for i, ch in enumerate(arr_body):
        if ch == "{":
            if obj_depth == 0:
                obj_start = i
            obj_depth += 1
        elif ch == "}":
            obj_depth -= 1
            if obj_depth == 0 and obj_start >= 0:
                chunk = arr_body[obj_start:i + 1]
                for cand in (chunk, _repair_json_commas(_escape_ctrl_in_json_strings(chunk))):
                    try:
                        obj = json.loads(cand)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        clauses.append(obj)
                        break
                obj_start = -1
    if not clauses:
        return None
    return {"clauses": clauses}


def extract_json(text: str):
    return _decode_json_object(_strip_json_fence(text))


def extract_json_lenient(text: str):
    """比 extract_json 多一轮修复与 clauses 数组抢救，供分类/出计划使用。"""
    s = _strip_json_fence(text)
    last = None
    for cand in (s, _repair_json_commas(s), _escape_ctrl_in_json_strings(s), _repair_json_commas(_escape_ctrl_in_json_strings(s))):
        try:
            return _decode_json_object(cand)
        except json.JSONDecodeError as e:
            last = e
    salvaged = _salvage_clauses_array(s)
    if salvaged:
        return salvaged
    raise last or json.JSONDecodeError("JSON 解析失败", s or "", 0)

def now_str() -> str:
    from datetime import datetime
    d = datetime.now()
    return f"{d.year}/{d.month:02d}/{d.day:02d} {d.hour:02d}:{d.minute:02d}:{d.second:02d}"

def created_key(s):
    try:
        date, tm = str(s or "").strip().split()
        y, m, d = [int(x) for x in date.split("/")]
        hh, mm, ss = [int(x) for x in tm.split(":")]
        return (y, m, d, hh, mm, ss)
    except Exception:
        return (0, 0, 0, 0, 0, 0)
