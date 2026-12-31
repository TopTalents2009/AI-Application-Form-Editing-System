"""企业微信聊天记录解析服务客户端（只读 /v1）。"""
from __future__ import annotations
import asyncio, json, re, time, threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from urllib.parse import quote, unquote, urlparse
import httpx
from .config import load_config, httpx_trust_env

PREFIX = "/v1"

# 推荐扫描的全量合并独占这一路，避免和聊天/进度抢默认线程池与 GIL。
_FULL_MERGE_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wecom-full-merge")
_FULL_MERGE_LOCK: asyncio.Lock | None = None
_SESSION_LOCKS: dict[str, asyncio.Lock] = {}
_LOCK_LOOP = None
_full_wait_n = 0
_CACHE_LOCK = threading.Lock()


def _bind_merge_locks() -> None:
    """事件循环一换就重建锁，避免测试里 asyncio.run 复用旧 loop 的 Lock。"""
    global _FULL_MERGE_LOCK, _SESSION_LOCKS, _LOCK_LOOP, _full_wait_n
    loop = asyncio.get_running_loop()
    if _LOCK_LOOP is not loop or _FULL_MERGE_LOCK is None:
        _FULL_MERGE_LOCK = asyncio.Lock()
        _SESSION_LOCKS = {}
        _LOCK_LOOP = loop
        _full_wait_n = 0


def _exclusive_lock() -> asyncio.Lock:
    _bind_merge_locks()
    assert _FULL_MERGE_LOCK is not None
    return _FULL_MERGE_LOCK


def _session_lock(session_id: str) -> asyncio.Lock:
    _bind_merge_locks()
    cid = str(session_id or "").strip() or "_"
    lock = _SESSION_LOCKS.get(cid)
    if lock is None:
        lock = asyncio.Lock()
        _SESSION_LOCKS[cid] = lock
    return lock


def _emit_merge_progress(on_progress, payload: dict) -> None:
    if not on_progress:
        return
    try:
        on_progress(payload)
    except Exception:
        pass


async def _run_with_merge_locks(mode: str, session_id: str, on_progress, coro_fn):
    """先本群锁。全量再拿全机锁；扫新/翻页/搜索/附件名只占本群锁。"""
    global _full_wait_n
    sess = _session_lock(session_id)
    full = _exclusive_lock()

    async def run_body():
        _emit_merge_progress(on_progress, {"step": "start", "hint": "正在拉起合并"})
        return await coro_fn()

    if sess.locked():
        _emit_merge_progress(on_progress, {
            "step": "wait",
            "waitKind": "session",
            "hint": "本群正在合并，排队中",
        })
    async with sess:
        if mode != "full":
            return await run_body()
        entered_wait = False
        if full.locked():
            _full_wait_n += 1
            entered_wait = True
            ahead = _full_wait_n
            _emit_merge_progress(on_progress, {
                "step": "wait",
                "waitKind": "full",
                "queueAhead": ahead,
                "hint": "其它群正在全量合并，前面还有 %d 个" % ahead,
            })
        try:
            async with full:
                if entered_wait:
                    _full_wait_n = max(0, _full_wait_n - 1)
                    entered_wait = False
                return await run_body()
        finally:
            if entered_wait:
                _full_wait_n = max(0, _full_wait_n - 1)


async def _call_cpu(exclusive: bool, fn, /, *args, **kwargs):
    """exclusive 时进全量合并单线程；其余仍走默认 to_thread。"""
    if kwargs:
        fn = partial(fn, *args, **kwargs)
        args = ()
    if exclusive:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_FULL_MERGE_POOL, fn, *args)
    return await asyncio.to_thread(fn, *args)


async def exclusive_full_merge(fn, /, *args):
    """给测试用：推荐全量合并同一时刻只跑 fn 一次。"""
    async with _exclusive_lock():
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_FULL_MERGE_POOL, fn, *args)


class WecomError(Exception):
    def __init__(self, code: str, message: str, status: int = 0):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _root() -> str:
    cfg = load_config()
    return str(cfg.get("wecomChatBaseUrl") or "http://127.0.0.1:8767").rstrip("/")


def _key() -> str:
    return str(load_config().get("wecomChatApiKey") or "")


def _headers(need_key: bool = True) -> dict:
    h = {"Accept": "application/json"}
    if need_key:
        key = _key()
        if key:
            h["X-API-Key"] = key
    return h


def _timeout():
    return httpx.Timeout(20.0, connect=5.0)


def _enc(part: str) -> str:
    return quote(str(part or ""), safe="-_.~")


def is_group(sess: dict | None) -> bool:
    if not isinstance(sess, dict):
        return False
    uid = str(sess.get("username") or sess.get("session_id") or "")
    try:
        st = int(sess.get("session_type") or 0)
    except (TypeError, ValueError):
        st = 0
    if st == 2 or uid.startswith("R:"):
        return True
    name = str(sess.get("display_name") or "")
    return "群" in name


def match_allowlist(sess: dict | None, allow: list | None) -> bool:
    names = [str(x or "").strip() for x in (allow or []) if str(x or "").strip()]
    if not names:
        return True
    if not isinstance(sess, dict):
        return False
    uid = str(sess.get("username") or sess.get("session_id") or "")
    title = str(sess.get("display_name") or "")
    blob = (uid + " " + title).lower()
    for a in names:
        if a == uid or a == title or a.lower() in blob:
            return True
    return False


def _err(status: int, text: str) -> WecomError:
    msg = (text or "")[:240]
    try:
        d = json.loads(text or "{}")
        if isinstance(d, dict):
            det = d.get("detail")
            if isinstance(det, str) and det.strip():
                msg = det.strip()
            elif isinstance(det, dict):
                msg = str(det.get("message") or det.get("detail") or msg)
    except Exception:
        pass
    if status == 401:
        return WecomError("AUTH", msg or "API Key 无效", status)
    if status == 403:
        return WecomError("FORBIDDEN", msg or "开放读取 API 已关闭", status)
    if status == 404:
        return WecomError("NOT_FOUND", msg or "电脑或会话不存在", status)
    return WecomError("HTTP_" + str(status), msg or ("HTTP " + str(status)), status)


async def _get(path: str, params: dict | None = None, *, need_key: bool = True) -> dict:
    url = _root() + path
    try:
        async with httpx.AsyncClient(timeout=_timeout(), trust_env=httpx_trust_env()) as client:
            r = await client.get(url, headers=_headers(need_key), params=params or {})
    except httpx.HTTPError as e:
        raise WecomError("NETWORK", "解析服务不可达：" + str(e)[:160])
    if r.status_code >= 400:
        raise _err(r.status_code, r.text)
    try:
        data = r.json()
    except Exception:
        raise WecomError("BAD_RESPONSE", "响应不是 JSON")
    if not isinstance(data, dict):
        raise WecomError("BAD_RESPONSE", "响应不是 JSON 对象")
    return data


async def health() -> dict:
    from . import wecom_local as L
    cfg = load_config()
    local = L.status()
    out = {
        "configured": bool(cfg.get("wecomChatConfigured")),
        "baseUrl": _root(),
        "service_ok": False,
        "auth_ok": False,
        "ok": False,
        "error": "",
        "hint": "",
        "source_count": 0,
        "readMode": "http",
    }
    if local.get("ok"):
        out["ok"] = True
        out["service_ok"] = True
        out["auth_ok"] = True
        out["readMode"] = "local"
        out["source_count"] = int(local.get("sources") or 0)
        out["dataRoot"] = local.get("root") or ""
        out["hint"] = "看板直接读取本地同步目录，消息不再整段经过解析服务"
        return out
    try:
        data = await _get(PREFIX + "/health", need_key=False)
    except WecomError as e:
        out["error"] = e.message
        out["hint"] = "请先启动本仓库 parser/ 解析服务（start.cmd 会拉起 8767），并在管理后台填写 wecomChat.apiKey"
        return out
    out["service_ok"] = bool(data.get("ok") or data.get("read_api") is not False or data.get("ok") is True)
    if data.get("ok") is False and not data.get("read_api"):
        out["error"] = "解析服务异常"
        return out
    try:
        src = await list_sources()
        n = int(src.get("count") or len(src.get("items") or []))
        out["source_count"] = n
        out["ok"] = True
        out["auth_ok"] = True
        out["error"] = ""
        if not cfg.get("wecomChatConfigured"):
            out["hint"] = "未填开放 API Key 也可浏览已同步群；建议仍配置 key"
    except WecomError as e:
        out["error"] = e.message
        if e.code == "AUTH":
            out["hint"] = "API Key 无效，请对照解析服务首页重新填写"
        else:
            out["hint"] = e.message
    return out


async def _api_get(path: str, params: dict | None = None) -> object:
    url = _root() + path
    try:
        async with httpx.AsyncClient(timeout=_timeout(), trust_env=httpx_trust_env()) as client:
            r = await client.get(url, headers=_headers(False), params=params or {})
    except httpx.HTTPError as e:
        raise WecomError("NETWORK", "解析服务不可达：" + str(e)[:160])
    if r.status_code >= 400:
        raise _err(r.status_code, r.text)
    try:
        return r.json()
    except Exception:
        raise WecomError("BAD_RESPONSE", "响应不是 JSON")


def source_label(src: dict | None) -> str:
    if not isinstance(src, dict):
        return ""
    sid = str(src.get("id") or "")
    if sid == "local" or str(src.get("kind") or "") == "local":
        return "本机"
    return str(src.get("operator_name") or src.get("computer_name") or sid)


def _clock(t: object) -> str:
    m = re.search(r"(\d{1,2}):(\d{2})", str(t or ""))
    if not m:
        return str(t or "").strip()
    return f"{int(m.group(1)):02d}:{m.group(2)}"


_WX_MEDIA_URL = re.compile(
    r"https?://(?:wework\.qpic\.cn|wx\.qlogo\.cn|mmbiz\.qpic\.cn|pic\.weixin\.qq\.com|"
    r"imunion\.weixin\.qq\.com|(?:[\w.-]+\.)?weixin\.qq\.com/cgi-bin/mmae-bin/tpdownloadmedia)\S*",
    re.I,
)
# 文件名提取：限制长度，避免长正文上 +? 回溯拖慢合并
_WX_FILE_NAME = re.compile(
    r"(?:\[?(?:文件|file)?\]?\s*)?"
    r"([^\n[\]/\\]{1,180}\.(?:zip|rar|7z|pdf|xlsx?|docx?|pptx?|png|jpe?g|gif|webp|bmp|mp4|txt|md))",
    re.I,
)
_WX_SPACES = re.compile(r"[ \t]+")
_WX_NEWLINES = re.compile(r"\n{3,}")
_WX_FILE_TAG = re.compile(r"^\[(?:文件|file)\]\s*", re.I)
_WX_IMG_HOST = re.compile(r"qpic\.cn|qlogo\.cn|pic\.weixin", re.I)
_WX_URL_HINT = ("http://", "https://", "weixin", "qpic.cn", "tpdownload")
_WX_FILE_EXT_HINT = (
    ".pdf", ".doc", ".xls", ".ppt", ".png", ".jpg", ".jpeg", ".zip", ".rar",
    ".7z", ".txt", ".md", ".gif", ".webp", ".bmp", ".mp4",
)


def _text_has_url_hint(text: str) -> bool:
    low = text.lower()
    return any(tok in low for tok in _WX_URL_HINT)


def _text_has_file_hint(text: str) -> bool:
    low = text.lower()
    if "文件" in text or "[file]" in low:
        return True
    return any(tok in low for tok in _WX_FILE_EXT_HINT)


def _extract_filename(text: str) -> str:
    """只在短窗口里找文件名，避免对整段长聊天做文件名正则。"""
    s = str(text or "").strip()
    if not s or not _text_has_file_hint(s):
        return ""
    if len(s) > 240:
        s = s[:160] + "\n" + s[-80:]
    hit = _WX_FILE_NAME.search(s)
    return str(hit.group(1) or "").strip() if hit else ""


def _normalize_msg(m: dict) -> dict:
    """文件通知常被解析成「系统消息」+ 内部下载链，收成附件字段并去掉 URL。

    无链接且已有附件字段的普通消息直接返回原对象，避免合并多机副本时整表拷贝。
    需要改写时再浅拷贝，避免污染本地 JSON 缓存。
    """
    if not isinstance(m, dict):
        return m
    from .party import scrub_sender
    scrub_sender(m)
    text = str(m.get("text") or m.get("snippet") or "")
    fname = str(m.get("attachment_name") or "").strip()
    has_url = _text_has_url_hint(text) if text else False
    if not has_url:
        if fname or m.get("media_url") or m.get("has_attachment"):
            return m
        if not text:
            return m
        got = _extract_filename(text)
        if not got:
            return m
        out = dict(m)
        out["attachment_name"] = got
        out["has_attachment"] = True
        return out

    urls = _WX_MEDIA_URL.findall(text)
    if not urls:
        if fname or m.get("media_url") or m.get("has_attachment"):
            return m
        got = _extract_filename(text)
        if not got:
            return m
        out = dict(m)
        out["attachment_name"] = got
        out["has_attachment"] = True
        return out

    cleaned = _WX_MEDIA_URL.sub(" ", text)
    cleaned = _WX_SPACES.sub(" ", cleaned)
    cleaned = _WX_NEWLINES.sub("\n\n", cleaned).strip()
    if not fname:
        fname = _extract_filename(cleaned) or _extract_filename(text)
    is_file_url = any(
        "tpdownloadmedia" in u.lower() or "imunion.weixin.qq.com" in u.lower()
        for u in urls
    )
    img = ""
    if not m.get("media_url"):
        img = next((u for u in urls if _WX_IMG_HOST.search(u)), "")
    out = dict(m)
    if is_file_url:
        out["has_attachment"] = True
        if fname:
            out["attachment_name"] = fname
    elif fname and not out.get("attachment_name"):
        out["attachment_name"] = fname
        out["has_attachment"] = True
    if img:
        out["media_url"] = img
    leftover = cleaned
    shown = str(out.get("attachment_name") or fname or "").strip()
    if shown:
        leftover = _WX_FILE_TAG.sub("", leftover)
        leftover = leftover.replace(shown, "")
        leftover = leftover.strip(" \n\t[]【】")
        leftover = _WX_SPACES.sub(" ", leftover).strip()
    out["text"] = leftover
    return out


_WS_COLLAPSE = re.compile(r"\s+")
_MERGE_CACHE: dict[str, tuple] = {}
_MERGE_CACHE_MAX = 16
# 大群合并时定期让出 GIL，让 3777 还能回答进度/登录。
_MERGE_YIELD_EVERY = 500
_MERGE_YIELD_SEC = 0.003


def _msg_day(t: object) -> str:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", str(t or ""))
    return m.group(1) if m else ""


def _msg_fuse_key(m: dict) -> tuple:
    att = str(m.get("attachment_name") or "").strip()
    sender = str(m.get("sender_id") or m.get("sender") or "")
    clock = _clock(m.get("time_text"))
    day = _msg_day(m.get("time_text"))
    typ = str(m.get("msg_type") or "")
    media = str(m.get("media_url") or "").strip()
    if media:
        return ("m", media[:160])
    if att:
        return ("f", att.lower(), sender, day)
    text = _WS_COLLAPSE.sub(" ", str(m.get("text") or "")).strip()[:120]
    return ("t", day, clock, sender, typ, text)


def _merge_cache_stamp(session_id: str, start_date: str = "", end_date: str = "", source_id: str = "") -> str:
    try:
        from .wecom_file_class import session_data_stamp
        return session_data_stamp(session_id, start_date=start_date, end_date=end_date) + "|" + str(source_id or "")
    except Exception:
        return "|".join([str(session_id or ""), str(start_date or "")[:10], str(end_date or "")[:10], str(source_id or "")])


def _get_merge_cache(stamp: str) -> dict | None:
    if not stamp:
        return None
    with _CACHE_LOCK:
        hit = _MERGE_CACHE.get(stamp)
        return hit[1] if hit else None


def _put_merge_cache(stamp: str, payload: dict) -> None:
    if not stamp or not isinstance(payload, dict):
        return
    with _CACHE_LOCK:
        _MERGE_CACHE[stamp] = (time.time(), payload)
        if len(_MERGE_CACHE) <= _MERGE_CACHE_MAX:
            return
        ranked = sorted(_MERGE_CACHE.items(), key=lambda kv: kv[1][0])
        for key, _row in ranked[: max(1, len(_MERGE_CACHE) - _MERGE_CACHE_MAX)]:
            _MERGE_CACHE.pop(key, None)


def _sync_stamp(value: str) -> str:
    """把同步时间收成可比较、可展示的「YYYY-MM-DD HH:MM:SS」。"""
    s = str(value or "").strip().replace("T", " ")
    if "+" in s:
        s = s.split("+", 1)[0].strip()
    if s.endswith("Z"):
        s = s[:-1].strip()
    return s[:19]


def merge_groups(pairs: list) -> list:
    from .wecom_local import better_session_name
    buckets: dict[str, dict] = {}
    for sess, src in pairs:
        if not isinstance(sess, dict) or not isinstance(src, dict):
            continue
        uid = str(sess.get("username") or sess.get("session_id") or "").strip()
        if not uid:
            continue
        b = buckets.get(uid)
        if not b:
            b = {
                "username": uid,
                "display_name": "",
                "is_group": False,
                "msg_count": 0,
                "last_time": "",
                "synced_at": "",
                "replicas": [],
            }
            buckets[uid] = b
        name = str(sess.get("display_name") or "").strip()
        b["display_name"] = better_session_name(b.get("display_name") or "", name)
        b["is_group"] = bool(b["is_group"] or is_group(sess))
        try:
            n = int(sess.get("msg_count") or 0)
        except (TypeError, ValueError):
            n = 0
        if n > int(b["msg_count"] or 0):
            b["msg_count"] = n
        lt = str(sess.get("last_time") or "")
        if lt > str(b.get("last_time") or ""):
            b["last_time"] = lt
        sync = _sync_stamp(sess.get("synced_at") or src.get("last_sync") or "")
        if sync > str(b.get("synced_at") or ""):
            b["synced_at"] = sync
        sid = str(src.get("id") or "")
        existing = next((r for r in b["replicas"] if r.get("source_id") == sid), None)
        if existing:
            if sync > str(existing.get("synced_at") or ""):
                existing["synced_at"] = sync
            if lt > str(existing.get("last_time") or ""):
                existing["last_time"] = lt
                existing["msg_count"] = n
            continue
        b["replicas"].append({
            "source_id": sid,
            "kind": str(src.get("kind") or ""),
            "label": source_label(src),
            "msg_count": n,
            "last_time": lt,
            "synced_at": sync,
        })
    out = list(buckets.values())
    out.sort(key=lambda x: (str(x.get("synced_at") or ""), str(x.get("last_time") or "")), reverse=True)
    return out


def merge_messages(batches: list, session_id: str = "", *, on_progress=None) -> list:
    buckets: dict[tuple, dict] = {}
    order: list[tuple] = []
    cid = str(session_id or "")
    n = 0
    fused_total = 0
    for msgs, src in batches or []:
        if isinstance(src, dict):
            fused_total += len(msgs or [])
    if on_progress and fused_total:
        try:
            on_progress({"step": "fuse", "fused": 0, "fusedTotal": fused_total})
        except Exception:
            pass
    for msgs, src in batches:
        if not isinstance(src, dict):
            continue
        sid = str(src.get("id") or "")
        label = source_label(src)
        for m in msgs or []:
            if not isinstance(m, dict):
                continue
            m = _normalize_msg(m)
            key = _msg_fuse_key(m)
            row = buckets.get(key)
            if not row:
                row = dict(m)
                row["copies"] = []
                buckets[key] = row
                order.append(key)
            mid = 0
            try:
                mid = int(m.get("message_id") or 0)
            except (TypeError, ValueError):
                mid = 0
            copy = {
                "source_id": sid,
                "source_label": label,
                "kind": str(src.get("kind") or ""),
                "message_id": mid,
                "session_id": cid or str(m.get("session_id") or ""),
            }
            seen = {c.get("source_id") for c in row["copies"]}
            if sid not in seen and mid:
                row["copies"].append(copy)
            if m.get("media_url") and not row.get("media_url"):
                row["media_url"] = m.get("media_url")
            if m.get("attachment_name") and not row.get("attachment_name"):
                row["attachment_name"] = m.get("attachment_name")
            if m.get("has_attachment"):
                row["has_attachment"] = True
            if not row.get("message_id") and mid:
                row["message_id"] = mid
            nt = str(m.get("time_text") or "")
            ot = str(row.get("time_text") or "")
            if nt and len(nt) > len(ot):
                row["time_text"] = nt
            n += 1
            if n % _MERGE_YIELD_EVERY == 0:
                time.sleep(_MERGE_YIELD_SEC)
                if on_progress:
                    try:
                        on_progress({"step": "fuse", "fused": n, "fusedTotal": fused_total})
                    except Exception:
                        pass
    if on_progress:
        try:
            on_progress({"step": "fuse", "fused": n, "fusedTotal": fused_total})
        except Exception:
            pass
    out = [buckets[k] for k in order]
    out.sort(key=_msg_sort_key)
    return out


def _msg_sort_key(m: dict) -> str:
    t = str((m or {}).get("time_text") or "")
    day = re.search(r"(\d{4}-\d{2}-\d{2})", t)
    return (day.group(1) if day else "0000-00-00") + " " + _clock(t)


async def list_sources() -> dict:
    from . import wecom_local as L
    if L.available():
        items = await asyncio.to_thread(L.list_sources)
        if items:
            return {"items": items, "count": len(items), "readMode": "local"}
    try:
        rows = await _api_get("/api/sources")
        if isinstance(rows, list):
            items = [x for x in rows if isinstance(x, dict)]
            return {"items": items, "count": len(items), "readMode": "http"}
    except WecomError:
        pass
    data = await _get(PREFIX + "/sources")
    items = data.get("data") if isinstance(data.get("data"), list) else []
    return {"items": items, "count": int(data.get("count") or len(items)), "readMode": "http"}


async def _sessions_of(source_id: str, limit: int = 1000) -> list:
    from . import wecom_local as L
    sid = str(source_id or "").strip()
    if L.available() and L.has_source(sid):
        return await asyncio.to_thread(L.list_sessions, sid, limit)
    remote_limit = 5000 if int(limit or 0) <= 0 else max(1, min(int(limit), 5000))
    try:
        rows = await _api_get("/api/sources/" + _enc(sid) + "/sessions", {"limit": remote_limit})
        if isinstance(rows, list):
            return [x for x in rows if isinstance(x, dict)]
    except WecomError:
        pass
    data = await _get(PREFIX + "/sources/" + _enc(sid) + "/sessions", {"limit": remote_limit})
    items = data.get("data") if isinstance(data.get("data"), list) else []
    return [x for x in items if isinstance(x, dict)]


async def _messages_of(source_id: str, session_id: str, *, start_date: str = "", end_date: str = "", limit: int = 1000) -> list:
    sid = str(source_id or "").strip()
    cid = str(session_id or "").strip()
    params = {"limit": max(1, min(int(limit or 1000), 5000))}
    if start_date:
        params["start_date"] = str(start_date)[:10]
    if end_date:
        params["end_date"] = str(end_date)[:10]
    try:
        rows = await _api_get("/api/sources/" + _enc(sid) + "/messages/" + _enc(cid), params)
        if isinstance(rows, list):
            return [_normalize_msg(dict(x)) for x in rows if isinstance(x, dict)]
    except WecomError:
        pass
    want = int(params["limit"])
    page = min(200, max(1, want))
    items = []
    offset = 0
    extra = {k: params[k] for k in ("start_date", "end_date") if k in params}
    for _ in range(40):
        data = await _get(PREFIX + "/sources/" + _enc(sid) + "/messages/" + _enc(cid), {
            "offset": offset,
            "limit": min(page, want - len(items)),
            **extra,
        })
        chunk = data.get("data") if isinstance(data.get("data"), list) else []
        chunk = [x for x in chunk if isinstance(x, dict)]
        if not chunk:
            break
        items.extend(chunk)
        if len(chunk) < page or len(items) >= want:
            break
        offset += len(chunk)
    return [_normalize_msg(dict(x)) for x in items[:want]]


async def list_merged_groups(
    *,
    kind: str = "group",
    q: str = "",
    source_id: str = "",
    limit: int = 400,
    watch_only: bool = False,
) -> dict:
    srcs = (await list_sources()).get("items") or []
    want = str(source_id or "").strip()
    if want and want not in ("*", "all"):
        srcs = [s for s in srcs if str(s.get("id") or "") == want]
    allow = load_config().get("wecomChatGroups") or []
    qn = str(q or "").strip().lower()

    async def one(src: dict) -> list:
        sid = str(src.get("id") or "")
        if not sid:
            return []
        try:
            sessions = await _sessions_of(sid, 0 if watch_only else 1000)
        except WecomError:
            return []
        rows = []
        for it in sessions:
            if kind != "all" and not is_group(it):
                continue
            if watch_only and allow and not match_allowlist(it, allow):
                continue
            if qn:
                blob = (str(it.get("display_name") or "") + " " + str(it.get("username") or "")).lower()
                if qn not in blob:
                    continue
            rows.append((it, src))
        return rows

    pairs: list = []
    if srcs:
        for chunk in await asyncio.gather(*[one(s) for s in srcs]):
            pairs.extend(chunk)
    items = merge_groups(pairs)
    cap = max(1, min(int(limit or 400), 1000))
    if watch_only:
        cap = 1000
    if limit:
        items = items[:cap]
    from . import wecom_local as L
    if L.available():
        try:
            items = await asyncio.to_thread(L.fill_session_names, items)
        except Exception:
            pass
    return {"items": items, "count": len(items), "source_id": want or "*", "kind": kind}


def message_ids_of(m: dict | None) -> list[str]:
    out = []
    if not isinstance(m, dict):
        return out
    mid = str(m.get("message_id") or "").strip()
    if mid:
        out.append(mid)
    for c in m.get("copies") or []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("message_id") or "").strip()
        if cid and cid not in out:
            out.append(cid)
    return out


def find_message_index(merged: list, around_id: str = "", around_time: str = "") -> int:
    aid = str(around_id or "").strip()
    atime = str(around_time or "").strip()
    if aid:
        for i, m in enumerate(merged or []):
            if aid in message_ids_of(m):
                return i
    if atime:
        for i, m in enumerate(merged or []):
            if str((m or {}).get("time_text") or "") == atime:
                return i
    return -1


def slice_around(merged: list, *, limit: int = 80, around_id: str = "", around_time: str = "") -> dict | None:
    """把目标消息切进一页，并算出 from_end，便于各群记录窗口跳转。"""
    items = merged if isinstance(merged, list) else []
    n = len(items)
    if n <= 0:
        return None
    lim = max(1, min(int(limit or 80), 200))
    idx = find_message_index(items, around_id, around_time)
    if idx < 0:
        return None
    before = min(idx, max(8, lim // 4))
    start = idx - before
    end = start + lim
    if end > n:
        end = n
        start = max(0, end - lim)
    return {
        "start": start,
        "end": end,
        "from_end": n - end,
        "index": idx,
        "hit": idx - start,
    }


def page_from_merged(
    merged: list,
    *,
    offset: int = 0,
    limit: int = 80,
    tail: bool = False,
    from_end: int = 0,
    around_id: str = "",
    around_time: str = "",
    truncated_any: bool = False,
    replicas: list | None = None,
    display_name: str = "",
    session_id: str = "",
    read_mode: str = "local",
) -> dict:
    """从已合并列表切一页，给点开群 / 翻历史 / 缓存命中用。"""
    items = merged if isinstance(merged, list) else []
    around_id = str(around_id or "").strip()
    around_time = str(around_time or "").strip()
    want_around = bool(around_id or around_time)
    off = max(0, int(offset or 0))
    fe = max(0, int(from_end or 0))
    window = bool(tail or fe)
    cap = 2000 if (window or want_around) else 200
    lim = max(1, min(int(limit or 80), cap))
    replicas = list(replicas or [])
    display = str(display_name or "")
    cid = str(session_id or "")
    base = {
        "session_id": cid,
        "replicas": replicas,
        "display_name": display,
        "readMode": read_mode,
    }
    if want_around:
        sliced = slice_around(items, limit=lim, around_id=around_id, around_time=around_time)
        if sliced:
            page = items[sliced["start"]:sliced["end"]]
            fe2 = int(sliced["from_end"] or 0)
            out = dict(base)
            out.update({
                "items": page,
                "count": len(page),
                "total": len(items),
                "offset": fe2,
                "limit": lim,
                "hasEarlier": sliced["start"] > 0,
                "hasNewer": fe2 > 0,
                "fromEnd": fe2,
                "aroundHit": True,
                "aroundIndex": sliced["hit"],
            })
            return out
        window = True
        fe = 0
    if window:
        end = len(items) - fe
        if end < 0:
            end = 0
        start = max(0, end - lim)
        page = items[start:end]
        has_earlier = bool(truncated_any or start > 0)
        out = dict(base)
        out.update({
            "items": page,
            "count": len(page),
            "total": fe + len(page) + (1 if has_earlier else 0),
            "offset": fe,
            "limit": lim,
            "hasEarlier": has_earlier,
            "hasNewer": fe > 0,
            "fromEnd": fe,
            "aroundHit": False,
            "aroundIndex": 0,
        })
        return out
    page = items[off: off + lim]
    out = dict(base)
    out.update({
        "items": page,
        "count": len(page),
        "total": len(items),
        "offset": off,
        "limit": lim,
        "hasEarlier": off + lim < len(items),
        "hasNewer": off > 0,
        "fromEnd": 0,
        "aroundHit": False,
        "aroundIndex": 0,
    })
    return out


async def list_merged_messages(
    session_id: str,
    *,
    source_id: str = "",
    start_date: str = "",
    end_date: str = "",
    offset: int = 0,
    limit: int = 80,
    tail: bool = False,
    full: bool = False,
    from_end: int = 0,
    around_id: str = "",
    around_time: str = "",
    exclusive: bool = False,
    on_progress=None,
    after_cursor: str = "",
) -> dict:
    from . import wecom_local as L
    from .wecom_full_merge import run_local_merge_async

    cid = str(session_id or "").strip()
    if not cid:
        raise WecomError("BAD_REQUEST", "缺少 session_id")
    if not L.available():
        raise WecomError("NO_LOCAL", "本地聊天不可用")
    around_id = str(around_id or "").strip()
    around_time = str(around_time or "").strip()
    after_cursor = str(after_cursor or "").strip()
    want = str(source_id or "").strip()
    merge_stamp = _merge_cache_stamp(cid, start_date, end_date, want)
    if (not after_cursor) and merge_stamp:
        cached = _get_merge_cache(merge_stamp)
        if cached:
            packed = {
                "items": list(cached.get("items") or []),
                "count": int(cached.get("count") or 0),
                "total": int(cached.get("total") or 0),
                "limit": int(cached.get("limit") or 0),
                "session_id": cid,
                "replicas": list(cached.get("replicas") or []),
                "display_name": str(cached.get("display_name") or ""),
                "readMode": str(cached.get("readMode") or "local"),
                "fromCache": True,
            }
            if full and not around_id and not around_time:
                packed.update({
                    "offset": 0,
                    "hasEarlier": False,
                    "hasNewer": False,
                    "fromEnd": 0,
                    "aroundHit": False,
                    "aroundIndex": 0,
                })
                return packed
            paged = page_from_merged(
                packed["items"],
                offset=offset,
                limit=limit,
                tail=tail,
                from_end=from_end,
                around_id=around_id,
                around_time=around_time,
                replicas=packed["replicas"],
                display_name=packed["display_name"],
                session_id=cid,
            )
            paged["fromCache"] = True
            return paged

    if after_cursor:
        mode = "after_cursor"
    elif full and not around_id and not around_time:
        mode = "full"
    else:
        mode = "page"

    async def _spawn():
        if (not after_cursor) and merge_stamp:
            cached = _get_merge_cache(merge_stamp)
            if cached and mode == "full":
                return {
                    "items": list(cached.get("items") or []),
                    "count": int(cached.get("count") or 0),
                    "total": int(cached.get("total") or 0),
                    "offset": 0,
                    "limit": int(cached.get("limit") or 0),
                    "session_id": cid,
                    "replicas": list(cached.get("replicas") or []),
                    "display_name": str(cached.get("display_name") or ""),
                    "readMode": str(cached.get("readMode") or "local"),
                    "hasEarlier": False,
                    "hasNewer": False,
                    "fromEnd": 0,
                    "aroundHit": False,
                    "aroundIndex": 0,
                    "fromCache": True,
                }
        data = await run_local_merge_async(
            cid,
            mode=mode,
            source_id=want,
            start_date=start_date,
            end_date=end_date,
            after_cursor=after_cursor,
            offset=offset,
            limit=limit,
            tail=tail,
            from_end=from_end,
            around_id=around_id,
            around_time=around_time,
            on_progress=on_progress,
        )
        if mode == "full" and merge_stamp and isinstance(data, dict):
            _put_merge_cache(merge_stamp, {
                "items": list(data.get("items") or []),
                "count": int(data.get("count") or 0),
                "total": int(data.get("total") or 0),
                "limit": int(data.get("limit") or 0),
                "replicas": list(data.get("replicas") or []),
                "display_name": str(data.get("display_name") or ""),
                "readMode": str(data.get("readMode") or "local"),
            })
        return data

    return await _run_with_merge_locks(mode, cid, on_progress, _spawn)


async def _list_merged_messages_body(
    session_id: str,
    *,
    source_id: str = "",
    start_date: str = "",
    end_date: str = "",
    offset: int = 0,
    limit: int = 80,
    tail: bool = False,
    full: bool = False,
    from_end: int = 0,
    around_id: str = "",
    around_time: str = "",
    exclusive: bool = False,
) -> dict:
    from . import wecom_local as L
    from .wecom_local import better_session_name
    cid = str(session_id or "").strip()
    if not cid:
        raise WecomError("BAD_REQUEST", "缺少 session_id")
    if exclusive and L.available():
        srcs = list(await _call_cpu(True, L.list_sources) or [])
    else:
        srcs = (await list_sources()).get("items") or []
    want = str(source_id or "").strip()
    if want and want not in ("*", "all"):
        srcs = [s for s in srcs if str(s.get("id") or "") == want]

    off = max(0, int(offset or 0))
    fe = max(0, int(from_end or 0))
    around_id = str(around_id or "").strip()
    around_time = str(around_time or "").strip()
    want_around = bool(around_id or around_time)
    window = bool(tail or fe)
    cap = 2000 if (full or window or want_around) else 200
    lim = max(1, min(int(limit or 80), cap))
    if full or want_around:
        per_src = 0
    elif window:
        per_src = fe + lim
    else:
        per_src = min(2000, max(off + lim, lim))

    merge_stamp = ""
    if full and not want_around:
        merge_stamp = _merge_cache_stamp(cid, start_date, end_date, want)
        cached = _get_merge_cache(merge_stamp)
        if cached:
            return {
                "items": list(cached.get("items") or []),
                "count": int(cached.get("count") or 0),
                "total": int(cached.get("total") or 0),
                "offset": 0,
                "limit": int(cached.get("limit") or 0),
                "session_id": cid,
                "replicas": list(cached.get("replicas") or []),
                "display_name": str(cached.get("display_name") or ""),
                "readMode": str(cached.get("readMode") or ("local" if L.available() else "http")),
                "hasEarlier": False,
                "hasNewer": False,
                "fromEnd": 0,
                "aroundHit": False,
                "aroundIndex": 0,
                "fromCache": True,
            }

    async def one(src: dict) -> tuple:
        sid = str(src.get("id") or "")
        trunc = False
        try:
            if L.available() and L.has_source(sid):
                msgs, trunc = await _call_cpu(
                    exclusive,
                    L.read_window, sid, cid,
                    need=0 if (full or want_around) else per_src,
                    start_date=start_date, end_date=end_date,
                )
            else:
                fetch = 5000 if (full or want_around) else per_src
                msgs = await _messages_of(sid, cid, start_date=start_date, end_date=end_date, limit=fetch)
                trunc = bool(fetch and len(msgs) >= fetch)
        except WecomError:
            msgs = []
        return msgs, src, trunc

    batches = list(await asyncio.gather(*[one(s) for s in srcs])) if srcs else []
    replicas = []
    nonempty = []
    display = ""
    truncated_any = False
    read_mode = "local" if L.available() else "http"
    for msgs, src, trunc in batches:
        truncated_any = truncated_any or bool(trunc)
        n = len(msgs or [])
        replicas.append({
            "source_id": str(src.get("id") or ""),
            "kind": str(src.get("kind") or ""),
            "label": source_label(src),
            "msg_count": n,
        })
        if n:
            nonempty.append((msgs, src))
            for m in msgs:
                name = str((m or {}).get("session_name") or (m or {}).get("display_name") or "").strip()
                if name:
                    display = better_session_name(display, name)
    merged = await _call_cpu(exclusive, merge_messages, nonempty, cid)
    have = [r for r in replicas if int(r.get("msg_count") or 0) > 0]
    if full:
        around_idx = find_message_index(merged, around_id, around_time) if want_around else -1
        result = {
            "items": merged,
            "count": len(merged),
            "total": len(merged),
            "offset": 0,
            "limit": len(merged),
            "session_id": cid,
            "replicas": have or replicas,
            "display_name": display,
            "readMode": read_mode,
            "hasEarlier": False,
            "hasNewer": False,
            "fromEnd": 0,
            "aroundHit": around_idx >= 0,
            "aroundIndex": around_idx if around_idx >= 0 else 0,
        }
        if merge_stamp and not want_around:
            _put_merge_cache(merge_stamp, {
                "items": merged,
                "count": len(merged),
                "total": len(merged),
                "limit": len(merged),
                "replicas": have or replicas,
                "display_name": display,
                "readMode": read_mode,
            })
        return result
    if want_around:
        sliced = slice_around(merged, limit=lim, around_id=around_id, around_time=around_time)
        if sliced:
            page = merged[sliced["start"]:sliced["end"]]
            fe2 = int(sliced["from_end"] or 0)
            return {
                "items": page,
                "count": len(page),
                "total": len(merged),
                "offset": fe2,
                "limit": lim,
                "session_id": cid,
                "replicas": have or replicas,
                "display_name": display,
                "readMode": read_mode,
                "hasEarlier": sliced["start"] > 0,
                "hasNewer": fe2 > 0,
                "fromEnd": fe2,
                "aroundHit": True,
                "aroundIndex": sliced["hit"],
            }
        window = True
        fe = 0
    if window:
        end = len(merged) - fe
        if end < 0:
            end = 0
        start = max(0, end - lim)
        page = merged[start:end]
        has_earlier = bool(truncated_any or start > 0)
        return {
            "items": page,
            "count": len(page),
            "total": fe + len(page) + (1 if has_earlier else 0),
            "offset": fe,
            "limit": lim,
            "session_id": cid,
            "replicas": have or replicas,
            "display_name": display,
            "readMode": read_mode,
            "hasEarlier": has_earlier,
            "hasNewer": fe > 0,
            "fromEnd": fe,
        }
    page = merged[off: off + lim]
    return {
        "items": page,
        "count": len(page),
        "total": len(merged),
        "offset": off,
        "limit": lim,
        "session_id": cid,
        "replicas": have or replicas,
        "display_name": display,
        "readMode": read_mode,
        "hasEarlier": off + lim < len(merged),
        "hasNewer": off > 0,
        "fromEnd": 0,
    }


def is_local_copy(raw: dict | None) -> bool:
    """本机解析源：source_id/kind 为 local，或标签是「本机」。"""
    if not isinstance(raw, dict):
        return False
    sid = str(raw.get("source_id") or raw.get("id") or "").strip()
    kind = str(raw.get("kind") or "").strip()
    label = str(raw.get("source_label") or raw.get("label") or "").strip()
    return sid == "local" or kind == "local" or label == "本机"


def cache_miss_detail(names: list | str = "") -> str:
    """会话副本存在，但这些电脑都没有打开过该文件、因此没有缓存。"""
    if isinstance(names, str):
        who = names.strip()
    else:
        who = "、".join(str(n).strip() for n in (names or []) if str(n).strip())
    who = who or "各电脑"
    return (
        who
        + " 有该会话记录，但没有该文件的缓存。"
        "请先在对应电脑的企业微信里打开过此文件，再下载。"
    )


def merge_copy_peers(copies: list | None, peers: list | None) -> list:
    """把拥有该会话的其它电脑补进 copies，沿用已有 message_id 去查缓存。"""
    out = []
    seen = set()
    mids = []
    cid = ""
    for raw in copies or []:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("source_id") or "").strip()
        cid = cid or str(raw.get("session_id") or "").strip()
        try:
            mid = int(raw.get("message_id") or 0)
        except (TypeError, ValueError):
            mid = 0
        if mid and mid not in mids:
            mids.append(mid)
        if not sid or sid in seen:
            continue
        seen.add(sid)
        row = dict(raw)
        row["source_id"] = sid
        if cid and not str(row.get("session_id") or "").strip():
            row["session_id"] = cid
        if mid:
            row["message_id"] = mid
        out.append(row)
    fallback_mid = mids[0] if mids else 0
    for p in peers or []:
        if not isinstance(p, dict):
            continue
        sid = str(p.get("source_id") or p.get("id") or "").strip()
        if not sid or sid in seen or not fallback_mid:
            continue
        seen.add(sid)
        out.append({
            "source_id": sid,
            "source_label": str(p.get("source_label") or p.get("label") or ""),
            "kind": str(p.get("kind") or ""),
            "message_id": fallback_mid,
            "session_id": cid or str(p.get("session_id") or ""),
        })
    return out


async def session_peers(session_id: str) -> list[dict]:
    """拥有该会话的电脑（本地有会话缓存的源；无本地目录的远端源仍列入）。"""
    cid = str(session_id or "").strip()
    if not cid:
        return []
    from . import wecom_local as L
    srcs = (await list_sources()).get("items") or []
    out = []
    for src in srcs:
        sid = str(src.get("id") or "").strip()
        if not sid:
            continue
        has = True
        if L.available() and L.has_source(sid):
            has = await asyncio.to_thread(L.source_has_session, sid, cid)
        if not has:
            continue
        out.append({
            "source_id": sid,
            "kind": str(src.get("kind") or ""),
            "label": source_label(src),
        })
    return out


def _pack_try(got: dict) -> dict:
    label = str(got.get("source_label") or got.get("source_id") or "")
    return {
        "source_id": got.get("source_id"),
        "label": label,
        "kind": str(got.get("kind") or ""),
        "detail": str(got.get("detail") or ""),
    }


async def fetch_attachment_any(copies: list, *, wait_s: float = 50.0) -> dict:
    jobs = []
    seen = set()
    cid = ""
    for raw in copies or []:
        if isinstance(raw, dict) and not cid:
            cid = str(raw.get("session_id") or "").strip()
    if cid:
        copies = merge_copy_peers(copies, await session_peers(cid))
    for raw in copies or []:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("source_id") or "").strip()
        try:
            mid = int(raw.get("message_id") or 0)
        except (TypeError, ValueError):
            mid = 0
        cid = str(raw.get("session_id") or "").strip()
        if not sid or mid <= 0 or (sid, mid) in seen:
            continue
        seen.add((sid, mid))
        kind = str(raw.get("kind") or "")
        label = str(raw.get("source_label") or source_label({"id": sid, "kind": kind}))
        jobs.append((sid, mid, cid, label, kind))
    jobs.sort(key=lambda j: (0 if is_local_copy({"source_id": j[0], "source_label": j[3], "kind": j[4]}) else 1, j[0], j[1]))
    uniq = []
    seen_src = set()
    for j in jobs:
        if j[0] in seen_src:
            continue
        seen_src.add(j[0])
        uniq.append(j)
    jobs = uniq

    async def one(sid, mid, cid, label):
        try:
            got = await fetch_attachment(sid, mid, cid)
        except WecomError as e:
            got = {"kind": "error", "status": e.status or 502, "detail": e.message}
        got["source_id"] = sid
        got["source_label"] = label
        got["message_id"] = mid
        return got

    if not jobs:
        return {"kind": "missing", "status": 404, "detail": "没有可查询的电脑副本", "tried": []}

    tried_all: list = []
    missing_all: list = []
    pending: list = []
    for sid, mid, cid, label, *_rest in jobs:
        got = await one(sid, mid, cid, label)
        row = _pack_try(got)
        tried_all.append(row)
        kind = row["kind"]
        if kind == "file":
            got["tried"] = tried_all
            got["hit_label"] = label
            return got
        if kind == "pending":
            pending.append((sid, mid, cid, label))
            continue
        missing_all.append(label)

    if pending:
        deadline = time.monotonic() + max(0.0, float(wait_s or 0))
        delay = 1.5
        while pending and time.monotonic() < deadline:
            await asyncio.sleep(delay)
            delay = min(4.0, delay + 0.5)
            nxt = []
            for sid, mid, cid, label in pending:
                got = await one(sid, mid, cid, label)
                row = _pack_try(got)
                tried_all.append(row)
                kind = row["kind"]
                if kind == "file":
                    got["tried"] = tried_all
                    got["hit_label"] = label
                    return got
                if kind == "pending":
                    nxt.append((sid, mid, cid, label))
                else:
                    missing_all.append(label)
            pending = nxt
        if pending:
            names = "、".join(p[3] for p in pending)
            return {
                "kind": "pending",
                "status": 202,
                "detail": "已通知「" + names + "」上的企业微信助手回传文件，但还没送到。请确认该电脑助手在线，并在企业微信里打开过此文件。",
                "tried": tried_all,
                "pending": [p[3] for p in pending],
                "filename": "",
            }

    return {
        "kind": "missing",
        "status": 404,
        "detail": cache_miss_detail(missing_all),
        "tried": tried_all,
        "filename": "",
    }


async def list_sessions(source_id: str, *, kind: str = "group", q: str = "", limit: int = 200) -> dict:
    sid = str(source_id or "").strip()
    if not sid:
        raise WecomError("BAD_REQUEST", "缺少 source_id")
    lim = max(1, min(int(limit or 200), 1000))
    data = await _get(PREFIX + "/sources/" + _enc(sid) + "/sessions", {"limit": lim})
    items = data.get("data") if isinstance(data.get("data"), list) else []
    allow = load_config().get("wecomChatGroups") or []
    qn = str(q or "").strip().lower()
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        if kind != "all" and not is_group(it):
            continue
        if not match_allowlist(it, allow):
            continue
        if qn:
            blob = (str(it.get("display_name") or "") + " " + str(it.get("username") or "")).lower()
            if qn not in blob:
                continue
        row = dict(it)
        row["is_group"] = is_group(it)
        row["source_id"] = sid
        out.append(row)
    return {"items": out, "count": len(out), "source_id": sid, "kind": kind}


async def list_messages(
    source_id: str,
    session_id: str,
    *,
    start_date: str = "",
    end_date: str = "",
    offset: int = 0,
    limit: int = 100,
) -> dict:
    sid = str(source_id or "").strip()
    cid = str(session_id or "").strip()
    if not sid or not cid:
        raise WecomError("BAD_REQUEST", "缺少 source_id 或 session_id")
    params = {
        "offset": max(0, int(offset or 0)),
        "limit": max(1, min(int(limit or 100), 200)),
    }
    if start_date:
        params["start_date"] = str(start_date)[:10]
    if end_date:
        params["end_date"] = str(end_date)[:10]
    data = await _get(PREFIX + "/sources/" + _enc(sid) + "/messages/" + _enc(cid), params)
    items = data.get("data") if isinstance(data.get("data"), list) else []
    items = [_normalize_msg(dict(x)) for x in items if isinstance(x, dict)]
    return {
        "items": items,
        "count": int(data.get("count") or len(items)),
        "total": int(data.get("total") or len(items)),
        "offset": int(data.get("offset") or params["offset"]),
        "limit": int(data.get("limit") or params["limit"]),
        "source_id": sid,
        "session_id": cid,
    }


async def search(q: str, *, source_id: str = "", session_id: str = "", limit: int = 50) -> dict:
    from . import wecom_local as L
    from .wecom_full_merge import run_local_merge_async
    qn = str(q or "").strip()
    if not qn:
        raise WecomError("BAD_REQUEST", "请输入关键词")
    try:
        lim_in = int(limit or 0)
    except (TypeError, ValueError):
        lim_in = 50
    cid = str(session_id or "").strip()
    if cid:
        if not L.available():
            raise WecomError("NO_LOCAL", "本地聊天不可用")

        async def _spawn():
            return await run_local_merge_async(
                cid,
                mode="search",
                source_id=str(source_id or ""),
                q=qn,
                limit=lim_in,
            )

        return await _run_with_merge_locks("search", cid, None, _spawn)
    remote_limit = 5000 if lim_in <= 0 else max(1, min(lim_in, 2000))
    params = {"q": qn[:80], "limit": remote_limit}
    if source_id:
        params["source_id"] = str(source_id)
    if session_id:
        params["session_id"] = str(session_id)
    try:
        rows = await _api_get("/api/search", params)
        if isinstance(rows, list):
            items = [_normalize_msg(dict(x)) for x in rows if isinstance(x, dict)]
            return {"items": items, "count": len(items), "q": qn}
    except WecomError:
        pass
    data = await _get(PREFIX + "/search", params)
    items = data.get("data") if isinstance(data.get("data"), list) else []
    items = [_normalize_msg(dict(x)) for x in items if isinstance(x, dict)]
    return {"items": items, "count": int(data.get("count") or len(items)), "q": qn}


async def lookup_message_filename(source_id: str, session_id: str, message_id: int) -> str:
    """按消息号查附件名，读盘在合并子进程里。"""
    from . import wecom_local as L
    from .wecom_full_merge import run_local_merge_async

    cid = str(session_id or "").strip()
    try:
        mid = int(message_id or 0)
    except (TypeError, ValueError):
        return ""
    if not cid or mid <= 0:
        return ""
    if not L.available():
        return ""

    async def _spawn():
        return await run_local_merge_async(
            cid,
            mode="filename",
            source_id=str(source_id or ""),
            message_id=mid,
        )

    try:
        data = await _run_with_merge_locks("filename", cid, None, _spawn)
    except WecomError:
        return ""
    return str((data or {}).get("filename") or "")


def _filename_from_cd(cd: str, fallback: str = "") -> str:
    s = str(cd or "")
    m = re.search(r"filename\*=UTF-8''([^;]+)|filename=\"?([^\";]+)\"?", s, re.I)
    if not m:
        return fallback
    return unquote(m.group(1) or m.group(2) or fallback) or fallback


def _attachment_result(r: httpx.Response) -> dict:
    ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    fn = _filename_from_cd(r.headers.get("content-disposition") or "", "")
    if r.status_code == 202:
        try:
            body = r.json()
        except Exception:
            body = {}
        return {
            "kind": "pending",
            "status": 202,
            "job_id": str((body or {}).get("job_id") or ""),
            "detail": str((body or {}).get("detail") or "正在等待远端助手回传文件"),
            "filename": fn,
        }
    if r.status_code == 404:
        try:
            body = r.json()
            detail = str((body or {}).get("detail") or "文件不在缓存")
        except Exception:
            detail = "文件不在缓存"
        return {"kind": "missing", "status": 404, "detail": detail, "filename": fn}
    if r.status_code >= 400:
        raise _err(r.status_code, r.text)
    if not r.content:
        return {"kind": "missing", "status": 404, "detail": "空文件", "filename": fn}
    return {
        "kind": "file",
        "status": 200,
        "content": r.content,
        "filename": fn,
        "content_type": ct or "application/octet-stream",
    }


async def _attachment_http(path: str, params: dict | None = None) -> httpx.Response:
    url = _root() + path
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=8.0), trust_env=httpx_trust_env()) as client:
        return await client.get(url, headers=_headers(False), params=params or {})


async def fetch_attachment(source_id: str, message_id: int, session_id: str = "") -> dict:
    """与 5173 相同：GET /api/sources/{id}/attachments/{mid}，本机缓存或远端助手回传。"""
    sid = str(source_id or "").strip()
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if not sid or mid <= 0:
        raise WecomError("BAD_REQUEST", "缺少 source_id 或 message_id")
    cid = str(session_id or "").strip()
    if sid != "local" and not cid:
        raise WecomError("BAD_REQUEST", "远端文件需要 session_id")
    params = {"session_id": cid} if cid else {}
    try:
        r = await _attachment_http("/api/sources/" + _enc(sid) + "/attachments/" + str(mid), params)
        return _attachment_result(r)
    except httpx.HTTPError as e:
        raise WecomError("NETWORK", "解析服务不可达：" + str(e)[:160])


async def stream_attachment(source_id: str, message_id: int, session_id: str = "") -> dict:
    """流式转发解析服务附件，避免大文件在本进程整包缓冲。"""
    sid = str(source_id or "").strip()
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        mid = 0
    if not sid or mid <= 0:
        raise WecomError("BAD_REQUEST", "缺少 source_id 或 message_id")
    cid = str(session_id or "").strip()
    if sid != "local" and not cid:
        raise WecomError("BAD_REQUEST", "远端文件需要 session_id")
    params = {"session_id": cid} if cid else {}
    url = _root() + "/api/sources/" + _enc(sid) + "/attachments/" + str(mid)
    client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=8.0), trust_env=httpx_trust_env())
    try:
        r = await client.send(client.build_request("GET", url, headers=_headers(False), params=params), stream=True)
    except httpx.HTTPError as e:
        await client.aclose()
        raise WecomError("NETWORK", "解析服务不可达：" + str(e)[:160])
    ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    fn = _filename_from_cd(r.headers.get("content-disposition") or "", "")
    if r.status_code != 200:
        try:
            raw = await r.aread()
        finally:
            await r.aclose()
            await client.aclose()
        class _Buf:
            def __init__(self, status, headers, content):
                self.status_code = status
                self.headers = headers
                self.content = content or b""
            @property
            def text(self):
                return self.content.decode("utf-8", "ignore")
            def json(self):
                return json.loads(self.text or "{}")
        return _attachment_result(_Buf(r.status_code, r.headers, raw))

    async def chunks():
        try:
            async for b in r.aiter_bytes(65536):
                yield b
        finally:
            await r.aclose()
            await client.aclose()

    return {
        "kind": "stream",
        "status": 200,
        "filename": fn,
        "content_type": ct or "application/octet-stream",
        "chunks": chunks,
    }


_MEDIA_HOSTS = ("qpic.cn", "pic.weixin.qq.com")


def media_url_allowed(url: str) -> bool:
    """会话预览只转发企业微信图片 CDN，避免把任意 URL 交给解析服务去拉。"""
    u = str(url or "").strip()
    if not u.lower().startswith(("https://", "http://")):
        return False
    try:
        p = urlparse(u)
    except Exception:
        return False
    if p.scheme not in ("http", "https"):
        return False
    if p.username or p.password:
        return False
    host = (p.hostname or "").lower().rstrip(".")
    if not host or host.startswith(".") or ":" in host:
        return False
    parts = host.split(".")
    if len(parts) == 4 and all(x.isdigit() for x in parts):
        return False
    for allow in _MEDIA_HOSTS:
        if host == allow or host.endswith("." + allow):
            return True
    return False


async def proxy_media(url: str) -> dict:
    u = str(url or "").strip()
    if not media_url_allowed(u):
        raise WecomError("BAD_REQUEST", "无效图片地址")
    target = _root() + "/api/media/proxy"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), trust_env=httpx_trust_env()) as client:
            r = await client.get(target, headers=_headers(False), params={"url": u})
    except httpx.HTTPError as e:
        raise WecomError("NETWORK", "解析服务不可达：" + str(e)[:160])
    if r.status_code >= 400:
        raise _err(r.status_code, r.text)
    ct = (r.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
    return {"content": r.content, "content_type": ct or "image/jpeg"}
