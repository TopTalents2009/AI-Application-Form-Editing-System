"""企微推荐人才：拼窗口、抽字段、引用绑定、扫描会话。"""
from __future__ import annotations

import asyncio
import re
import threading
import time
from datetime import datetime
from typing import Callable

from .matcher import _FILE_STAMP, _WECOM_SHOT_STAMP, is_book_num
from .party import party_of
from .wecom_recommend_store import (
    load_session,
    new_card_id,
    public_pack,
    save_session,
)

WINDOW_BEFORE = 12
MAX_OPEN_FOR_STANCE = 5
MAX_OFFER_CALLS = 25
MAX_STANCE_CALLS = 80
LLM_SCAN_CONCURRENCY = 3
ADJACENT_MINUTES = 48 * 60
BATCH_REPLY_HOURS = 48
BURST_GAP_MINUTES = 30
MAX_ID_BURST = 15
OPEN_STATUSES = ("pending", "hold", "unclear")
_SCAN_PROGRESS = {}
_SCAN_LOCK = threading.Lock()
_SCAN_JOBS = {}
_SCAN_JOBS_LOCK = threading.Lock()
_SCAN_JOB_PENDING = object()
_LLM_SEM = None
_LLM_SEM_LOOP = None


def set_scan_progress(session_id: str, **fields) -> dict:
    """本轮扫描进度，给页面轮询。单进程内存即可。"""
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    with _SCAN_LOCK:
        cur = dict(_SCAN_PROGRESS.get(sid) or {})
        cur.update(fields)
        cur["sessionId"] = sid
        _SCAN_PROGRESS[sid] = cur
        return dict(cur)


def scan_job_running(session_id: str) -> bool:
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _SCAN_JOBS_LOCK:
        cur = _SCAN_JOBS.get(sid)
        if cur is _SCAN_JOB_PENDING:
            return True
        return isinstance(cur, asyncio.Task) and not cur.done()


def claim_scan_job(session_id: str) -> bool:
    """同一群同时只跑一趟。抢到返回 True。"""
    sid = str(session_id or "").strip()
    if not sid:
        return False
    with _SCAN_JOBS_LOCK:
        cur = _SCAN_JOBS.get(sid)
        if cur is _SCAN_JOB_PENDING:
            return False
        if isinstance(cur, asyncio.Task) and not cur.done():
            return False
        _SCAN_JOBS[sid] = _SCAN_JOB_PENDING
        return True


def bind_scan_job(session_id: str, task: asyncio.Task) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _SCAN_JOBS_LOCK:
        _SCAN_JOBS[sid] = task

    def _clear(done: asyncio.Task, key: str = sid) -> None:
        with _SCAN_JOBS_LOCK:
            if _SCAN_JOBS.get(key) is done:
                _SCAN_JOBS.pop(key, None)

    task.add_done_callback(_clear)


def release_scan_job(session_id: str) -> None:
    sid = str(session_id or "").strip()
    if not sid:
        return
    with _SCAN_JOBS_LOCK:
        if _SCAN_JOBS.get(sid) is _SCAN_JOB_PENDING:
            _SCAN_JOBS.pop(sid, None)


OVERRIDE_WHILE_SCANNING = "本群正在扫描，结束后再改判"


def ensure_scan_idle(session_id: str) -> None:
    """扫描进行中禁止改判，避免内存快照盖掉磁盘上的人工结果。"""
    if scan_job_running(session_id):
        raise PermissionError(OVERRIDE_WHILE_SCANNING)


def get_scan_progress(session_id: str) -> dict:
    sid = str(session_id or "").strip()
    if not sid:
        return {}
    with _SCAN_LOCK:
        out = dict(_SCAN_PROGRESS.get(sid) or {})
    if sid:
        out["sessionId"] = sid
    running = scan_job_running(sid)
    if running:
        out["running"] = True
        out["done"] = False
        if not out.get("phase"):
            out["phase"] = "merging"
    try:
        started = float(out.get("mergeStartedAt") or 0)
    except (TypeError, ValueError):
        started = 0.0
    if started > 0 and (running or out.get("phase") == "merging"):
        out["mergeElapsedSec"] = max(0, int(time.time() - started))
    return out


def _llm_sem() -> asyncio.Semaphore:
    global _LLM_SEM, _LLM_SEM_LOOP
    loop = asyncio.get_running_loop()
    if _LLM_SEM is None or _LLM_SEM_LOOP is not loop:
        _LLM_SEM = asyncio.Semaphore(LLM_SCAN_CONCURRENCY)
        _LLM_SEM_LOOP = loop
    return _LLM_SEM


async def _gated_llm(aw):
    async with _llm_sem():
        return await aw


CLOSED_STATUSES = ("accepted", "rejected")

_QMARK = re.compile(r"[?？]")
_QUESTIONISH = re.compile(
    r"[?？]|吗|呢|怎么样|如何|行不行|要不要|是不是|对不对|能不能|可不可以|确认"
)
_NOISE_ONLY = re.compile(r"^(嗯+|哦+|噢+|哈+|好的?|收到|请查收|谢谢)[。.!！~～]*$", re.I)
_CO_SUFFIX = r"(?:有限公司|股份有限公司|有限责任公司|集团|科技|研究院|大学|学院)"
_ID_CO = re.compile(
    r"(?P<id>\d{4,6})\s*[-—–_/／]\s*(?P<co>[\u4e00-\u9fa5A-Za-z0-9（）()]{2,40}" + _CO_SUFFIX + r"?)"
)
_CO_LABEL = re.compile(r"(?:公司|企业|单位)\s*[:：]\s*([^\s，,。；;]{2,40})")
_CO_ENTITY = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9（）()]{2,30}" + _CO_SUFFIX + r")")
_REGION = re.compile(
    r"(?:区域|地区|城市|地点)\s*[:：]\s*([^\s，,。；;]{2,12})"
    r"|([\u4e00-\u9fa5]{2,3}(?:省|市|区|县))"
    r"|(广东|江苏|浙江|上海|北京|深圳|苏州|昆山|杭州|南京|广州|东莞|佛山|无锡|常州|合肥|武汉|成都|西安|青岛|宁波|厦门|天津|重庆|长沙|郑州)"
)
_PLAN = re.compile(
    r"(?:计划|项目|层次|通道)\s*[:：]\s*([^\s，,。；;]{2,16})"
    r"|(国家级|省级|市级|国创|海聚|领军|双创|高层次|优青|青拔|QM|HJ)"
)
_ACK_RE = re.compile(
    r"^(好的|好哒|好的呢|好|收到|收到了|嗯|嗯嗯|ok|okay|知道了|明白|明白了|好的收到|收到好的)[。.!！~～]*$",
    re.I,
)
_YEAR_ID = re.compile(r"^(19\d{2}|20[0-3]\d)$")
_TIME_ID = re.compile(r"^([01]\d|2[0-3])[0-5]\d[0-5]\d$")
_DIGIT_CO = re.compile(r"^\d{1,6}$")
_MOBILE = re.compile(r"1[3-9]\d{9}")
_CO_KEEP = re.compile(r"公司|集团|大学|学院|研究院|实验室|企业|工厂|医院|科技")
_CO_TOPIC = re.compile(
    r"(学|癌|炎|症|毒理|建模|治疗|靶向|材料|模拟|遗传学|化学|系统|技术|工艺|仿真|冷却|涂层|滤波|算法|传感|模压|换热|清单|制造)$"
)
_ORG_NO = re.compile(r"([\u4e00-\u9fa5]{2,8})的(?:还是)?(?:不行|不合适|不适合)")
_ORG_FROM = re.compile(r"(?:根据|按照|按)\s*([\u4e00-\u9fa5]{2,4})")
_CO_TAIL = re.compile(r"(?:有限公司|股份有限公司|有限责任公司|集团公司|集团|科技)$")
_FILE_ORG_PLUS = re.compile(r"([\u4e00-\u9fa5]{2,12})\+\d{4,6}")
_WEAK_ORG = {
    "广东", "江苏", "浙江", "上海", "北京", "深圳", "苏州", "杭州", "南京", "广州",
    "东莞", "佛山", "无锡", "惠州", "惠东", "中国", "美国", "有限", "公司", "科技",
    "技术", "材料", "电子", "系统", "集团", "精密", "制造", "应用", "研究", "发展",
    "国际", "智能", "传动", "工程",
}
_CO_LEAD = re.compile(r"^(配的企业是|配的是|企业是|公司是)")
_COARSE_ASK = re.compile(
    r"[?？]|吗|呢|怎么样|如何|行不行|要不要|是不是|对不对|能不能|可不可以|确认|看一下|看看|看下|要不"
)
_CONFIRM_ASK = re.compile(
    r"锁定确认|确认一下|跟[你您]锁定|跟[你您]确认|是吗|对吧|对吗|可以报吗|行吗|合适吗|锁定"
)
_TEACHER_TAKE = re.compile(
    r"要了|出库|放在|不变|锁定|做材料|确定企业|确定了|拿来也行|可以安排|先要这|要这|都要|这家可以|就这个|可以报"
)
_TEACHER_ACCEPT = re.compile(
    r"要了|出库|放在|不变|拿来也行|可以安排|做材料|确定企业|确定了|先要这|要这|都要|这家可以|就这个|可以报|可以的"
)
_PLAIN_YES = re.compile(
    r"^(好的?|可以|可以的|要了|行|行的|拿来也行)[。.!！~～]*$",
    re.I,
)
_TEACHER_NOISE = re.compile(
    r"企业没搞定|还在研究企业|有没有进展|我问下|有没有地方收|速发|抓紧"
)
_JOB_TITLE_PRE = re.compile(r"(?:现任|现为|毕业于|曾任|师从)\s*$")
_CN_NUM = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_BATCH_N = re.compile(
    r"(?:这|那|以上)?\s*([一二三四五六七八九十两]|\d{1,2})\s*个"
)
_TEACHER_REJECT = re.compile(
    r"换一家|换人|不要这个|不要了|不行|不合适|别报|材料不齐全"
)
_PLACE = re.compile(
    r"(?P<ids>(?:\d{4,6}(?:\s+|、|，|,)*)+)\s*放在\s*(?P<co>[\u4e00-\u9fa5A-Za-z0-9（）()]{2,40}"
    + _CO_SUFFIX
    + r"?)"
)
_KEEP_CO = re.compile(
    r"(?P<id>\d{4,6})\s*(?P<co>[\u4e00-\u9fa5A-Za-z0-9（）()]{2,30})\s*不变"
)
_ID_THEN_CO = re.compile(
    r"(?P<id>\d{4,6})\s*(?P<co>[\u4e00-\u9fa5A-Za-z0-9（）()]{2,40}" + _CO_SUFFIX + r")"
)
_REPORT = re.compile(
    r"(?:^|[^0-9])[A-Za-z]?(\d{4,6})\s*人?推荐报告"
)
_REPORT_PLUS = re.compile(
    r"[A-Za-z]?(\d{4,6})\s*人?推荐报告[^+＋\n]{0,12}[+＋]\s*([^.，,\n]{2,40})"
)
_LIST_ROW = re.compile(
    r"(?P<id>\d{4,6})\s*[（(][^)）]{0,80}[)）]\s*[-—–]\s*(?P<co>[^-\n]{2,40}?"
    + _CO_SUFFIX
    + r")"
)
_QUOTE_KEYS = (
    "refer_id", "referid", "refer_msgid", "quoted_message_id", "quote_id",
    "reply_to", "refer_message_id", "referMessageId", "quotedMessageId",
)
_QUOTE_XML = re.compile(
    r"<(?:svrid|referid|refermsgid|newmsgid|msgid)>\s*([^<]+)\s*</(?:svrid|referid|refermsgid|newmsgid|msgid)>",
    re.I,
)


def message_id_of(m: dict) -> str:
    if not isinstance(m, dict):
        return ""
    for k in ("message_id", "messageId", "msgid", "id"):
        v = m.get(k)
        if v not in (None, ""):
            return str(v)
    return ""


def message_time(m: dict) -> str:
    if not isinstance(m, dict):
        return ""
    return str(m.get("time_text") or m.get("time") or "").strip()


def message_sender(m: dict) -> str:
    if not isinstance(m, dict):
        return ""
    return str(m.get("sender") or "").strip()


def _quote_dict(m: dict) -> dict:
    for k in ("quote", "refer", "refermsg", "quoted", "reply"):
        q = m.get(k)
        if isinstance(q, dict):
            return q
    return {}


def quote_message_id(m: dict) -> str:
    """企微同步目前未必带引用 msgid；能解析就绑，解析不到返回空。"""
    if not isinstance(m, dict):
        return ""
    for k in _QUOTE_KEYS:
        v = m.get(k)
        if v not in (None, ""):
            return str(v).strip()
    q = _quote_dict(m)
    for k in ("message_id", "messageId", "msgid", "id", "svrid", "referid"):
        v = q.get(k)
        if v not in (None, ""):
            return str(v).strip()
    blobs = [
        str(m.get("extra_content") or ""),
        str(m.get("local_extra_content") or ""),
        str(m.get("content") or ""),
        str(q.get("xml") or q.get("content") or ""),
    ]
    for blob in blobs:
        hit = _QUOTE_XML.search(blob)
        if hit:
            return str(hit.group(1) or "").strip()
    return ""


def message_blob(m: dict) -> str:
    """窗口文本：正文 + 文件名 + 引用正文（若有）。"""
    if not isinstance(m, dict):
        return ""
    parts = [
        str(m.get("text") or ""),
        str(m.get("snippet") or ""),
        str(m.get("attachment_name") or ""),
        str(m.get("filename") or ""),
        str(m.get("file_name") or ""),
    ]
    q = _quote_dict(m)
    if q:
        parts.append(str(q.get("text") or q.get("content") or ""))
        parts.append(str(q.get("attachment_name") or q.get("filename") or ""))
    out = []
    seen = set()
    for p in parts:
        t = str(p or "").strip()
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return " ".join(out)


def reply_is_ack(text: str) -> bool:
    """老师只回好的/收到/嗯，没有另表态。"""
    s = re.sub(r"\s+", "", str(text or "")).strip()
    s = s.strip("。.!！~～、，, ")
    return bool(s) and bool(_ACK_RE.match(s))


def ask_seeks_confirm(text: str) -> bool:
    """我方这句话在等老师拍板（问句/确认），不是只发材料。"""
    s = str(text or "")
    if _QUESTIONISH.search(s) or _CONFIRM_ASK.search(s):
        return True
    return False


def pick_ack_confirm_cards(targets: list, reply_blob: str) -> list:
    """仅当目标已收成一张、且询问是确认问句时，好的/收到才算成功。"""
    if not reply_is_ack(reply_blob):
        return []
    rows = [c for c in (targets or []) if isinstance(c, dict)]
    if len(rows) != 1:
        return []
    if ask_seeks_confirm(rows[0].get("ask_text") or ""):
        return rows
    return []


def _id_standalone_in(tid: str, blob: str) -> bool:
    """编号须单独出现，不能是更长数字串里切出来的一段。"""
    t = str(tid or "").strip()
    if not t:
        return False
    return bool(re.search(r"(?<!\d)" + re.escape(t) + r"(?!\d)", str(blob or "")))


_URL_ID_LEFT = re.compile(r"(?:[?&]id=|detail\?id=)$", re.I)
# 只吃网址字符，遇中文逗号/空白即停，避免把「链接，老师43338」整句吞掉。
_HTTP_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
_MEASURE_RIGHT = re.compile(r"^(?:次|篇|项|字|元|万|人次)")
_ID_NAMED_LABEL = re.compile(r"(?:ID|id|Id|编号|人才号|人才ID)\s*[:：]?\s*$")


def _strip_http_urls(blob: str) -> str:
    """http/https 网址整段不参与抽号（含企微 CDN 十六进制里的伪编号）。"""
    return _HTTP_URL.sub(" ", str(blob or ""))


def _id_hits(tid: str, blob: str) -> list:
    t = str(tid or "").strip()
    s = str(blob or "")
    if not t:
        return []
    return list(re.finditer(r"(?<!\d)" + re.escape(t) + r"(?!\d)", s))


def _id_hit_is_url(blob: str, m) -> bool:
    left = str(blob or "")[max(0, m.start() - 16):m.start()]
    return bool(_URL_ID_LEFT.search(left))


def _id_hit_is_measure(blob: str, m) -> bool:
    """超过 1200 次 / 5000 字 这类计量，不是人才号。"""
    s = str(blob or "")
    right = re.sub(r"\s+", "", s[m.end():m.end() + 8])
    return bool(_MEASURE_RIGHT.match(right))


def _id_only_in_url_query(tid: str, blob: str) -> bool:
    """编号只出现在 ?id= / &id= / detail?id= 里，不是人才号。"""
    hits = _id_hits(tid, blob)
    if not hits:
        return False
    return all(_id_hit_is_url(blob, m) for m in hits)


def _id_only_in_measure(tid: str, blob: str) -> bool:
    hits = _id_hits(tid, blob)
    if not hits:
        return False
    return all(_id_hit_is_measure(blob, m) for m in hits)


def _id_all_hits_junk(tid: str, blob: str) -> bool:
    """每一次出现都是网址参数或计量。"""
    hits = _id_hits(tid, blob)
    if not hits:
        return False
    for m in hits:
        if _id_hit_is_url(blob, m) or _id_hit_is_measure(blob, m):
            continue
        return False
    return True


def _id_named_in(tid: str, blob: str) -> bool:
    """句首、行首、ID：、文件名里的号，当成点名。光一个号不算点名。"""
    t = str(tid or "").strip()
    s = str(blob or "")
    if not t or not s:
        return False
    if _blob_is_bare_id(s, t):
        return False
    if re.search(r"(?:^|[\n\r])[\s>「」\"'：:\-]*" + re.escape(t) + r"(?!\d)", s):
        return True
    for m in _id_hits(t, s):
        left = s[max(0, m.start() - 12):m.start()]
        if _ID_NAMED_LABEL.search(left):
            return True
    if re.search(
        r"(?:^|[\s/\\（(])(?:[A-Za-z]|QM-?)?" + re.escape(t) + r"(?:人?推荐报告|[_-]|材料)",
        s,
    ):
        return True
    return False


def _blob_is_bare_id(blob: str, tid: str) -> bool:
    s = re.sub(r"\s+", "", str(blob or ""))
    s = s.strip("。.!！~～、，,;；:：")
    return bool(tid) and s == str(tid)


def is_talent_id(raw: str, blob: str = "") -> bool:
    """4–6 位编号。排除年份、日期、时分秒、手机号片段、长数字切片、http 网址、计量。"""
    s = str(raw or "").strip()
    if not re.fullmatch(r"\d{4,6}", s):
        return False
    if _YEAR_ID.fullmatch(s) or _TIME_ID.fullmatch(s):
        return False
    if not is_book_num(s):
        return False
    ctx = _strip_http_urls(blob) if blob else ""
    if ctx and _id_in_mobile(s, ctx):
        return False
    if blob and not _id_standalone_in(s, ctx):
        return False
    if ctx and _id_all_hits_junk(s, ctx):
        return False
    return True


def _id_in_mobile(tid: str, blob: str) -> bool:
    compact = re.sub(r"\s+", "", str(blob or ""))
    for mob in _MOBILE.findall(compact):
        if tid and tid in mob:
            return True
    return False


def _id_scan_blob(blob: str) -> str:
    """剥截图/文件时间戳，但不因「有 5–6 位就丢掉 4 位」。"""
    s = _WECOM_SHOT_STAMP.sub(" ", str(blob or ""))
    return _FILE_STAMP.sub(" ", s)


def talent_ids_in(blob: str) -> list:
    out = []
    seen = set()
    raw = _strip_http_urls(str(blob or ""))
    s = _id_scan_blob(raw)
    for n in re.findall(r"(?<!\d)(\d{4,6})(?!\d)", s):
        if n in seen or not is_talent_id(n, raw):
            continue
        seen.add(n)
        out.append(n)
    return out


def chat_corpus(msgs) -> str:
    """只拼正文+文件名，不含我们自己写的 msgid=。"""
    parts = []
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        t = message_blob(m)
        if t:
            parts.append(t)
    return "\n".join(parts)


def id_in_chat(tid: str, msgs) -> bool:
    """人才编号必须出现在聊天原文/文件名里，不能是消息 ID。"""
    tid = str(tid or "").strip()
    return tid in talent_ids_in(chat_corpus(msgs))


def _clean_company(name: str) -> str:
    s = drop_junk_company(name)
    s = re.sub(r"^(放在|在)", "", s)
    return s[:40]


def _id_co_hit(blob: str):
    m = _ID_CO.search(str(blob or ""))
    if not m or not is_talent_id(m.group("id") or "", blob):
        return None
    co = (m.group("co") or "").strip()
    if _DIGIT_CO.match(co):
        co = ""
    return m.group("id"), co


def _id_co_for_tid(tid: str, blob: str) -> str:
    tid = str(tid or "").strip()
    s = str(blob or "")
    if not tid:
        return ""
    for m in _ID_CO.finditer(s):
        if str(m.group("id") or "") == tid:
            return drop_junk_company((m.group("co") or "").strip())
    for p in named_people(s):
        if str(p.get("talent_id") or "") == tid and p.get("company"):
            return drop_junk_company(p.get("company") or "")
    return ""


def _company_for_tid(tid: str, person: dict, extra: dict, window: str, judged: dict) -> str:
    """只认这个编号自己的企业，不把窗口里别人的现任职大学抄过来。"""
    for raw in (
        (person or {}).get("company"),
        (extra or {}).get("company"),
        _id_co_for_tid(tid, window),
        (judged or {}).get("company"),
    ):
        got = drop_junk_company(raw or "")
        if got:
            return got
    return ""


def _first_org_entity(blob: str) -> str:
    """承接企业。跳过「现任/毕业于××大学」这种履历头衔。"""
    s = str(blob or "")
    for m in _CO_ENTITY.finditer(s):
        co = (m.group(1) or "").strip()
        pre = s[max(0, m.start() - 8): m.start()]
        if _JOB_TITLE_PRE.search(pre):
            continue
        if re.search(r"现任|现为|毕业于|曾任|师从|申请人|本科", co):
            continue
        if re.search(r"州立大学", co) and not re.search(r"有限公司|集团|实验室", co):
            continue
        return co
    return ""


def drop_junk_company(name: str) -> str:
    s = _CO_LEAD.sub("", str(name or "").strip())
    s = re.sub(r"^(现任|现为|毕业于|曾任|师从)", "", s).strip()
    if not s or _DIGIT_CO.match(s):
        return ""
    if "_" in s or "__" in s:
        return ""
    if re.search(r"现任|现为|毕业于|曾任|师从|申请人|本科", s):
        return ""
    if re.search(r"州立大学", s) and not re.search(r"有限公司|集团|实验室", s):
        return ""
    if _CO_KEEP.search(s):
        return s[:40]
    if _CO_TOPIC.search(s):
        return ""
    return s[:40]


def named_people(blob: str) -> list:
    """从一句原文抽出「编号 + 可选公司」，按出现顺序去重。"""
    s = str(blob or "")
    rows = []
    seen = set()

    def add(tid, company=""):
        tid = str(tid or "").strip()
        if not is_talent_id(tid, s) or tid in seen:
            return
        seen.add(tid)
        rows.append({"talent_id": tid, "company": _clean_company(company)})

    for m in _PLACE.finditer(s):
        co = m.group("co") or ""
        for tid in talent_ids_in(m.group("ids") or ""):
            add(tid, co)
    for m in _KEEP_CO.finditer(s):
        add(m.group("id"), m.group("co") or "")
    for m in _ID_CO.finditer(s):
        add(m.group("id"), m.group("co") or "")
    for m in _LIST_ROW.finditer(s):
        add(m.group("id"), m.group("co") or "")
    for m in _REPORT_PLUS.finditer(s):
        add(m.group(1), m.group(2) or "")
    for m in _ID_THEN_CO.finditer(s):
        add(m.group("id"), m.group("co") or "")
    for tid in talent_ids_in(s):
        add(tid, "")
    return rows


def teacher_named_actions(blob: str) -> list:
    """老师点了编号且带「放在/不变/要了/出库」这种处置。纯语气、错别字不走这里，交给 Gemini。"""
    s = str(blob or "")
    people = named_people(s)
    if not people:
        return []
    if not (_TEACHER_TAKE.search(s) or _PLACE.search(s) or _KEEP_CO.search(s)):
        return []
    reject = bool(_TEACHER_REJECT.search(s)) and not _PLACE.search(s) and not _KEEP_CO.search(s)
    stance = "reject" if reject else "accept"
    out = []
    for p in people:
        out.append({
            "talent_id": p["talent_id"],
            "company": p.get("company") or "",
            "stance": stance,
            "evidence": s[:160].replace("\n", " / "),
        })
    return out


def teacher_said_something(msg: dict) -> bool:
    """老师这句有口头表态，不是只丢了一个文件。"""
    if not isinstance(msg, dict):
        return False
    skip = {"[图片]", "[文件]", "[图片/文件]", "[photo]", "[file]"}
    for raw in (msg.get("text"), msg.get("snippet")):
        t = str(raw or "").strip()
        if t and t not in skip:
            return True
    q = _quote_dict(msg)
    qt = str(q.get("text") or q.get("content") or "").strip()
    return bool(qt) and qt not in skip


def parse_batch_count(blob: str) -> int:
    """从「要这五个人 / 这5个」抽出个数。少于 2 不当作一批。"""
    m = _BATCH_N.search(str(blob or ""))
    if not m:
        return 0
    raw = str(m.group(1) or "")
    if raw in _CN_NUM:
        n = _CN_NUM[raw]
    else:
        try:
            n = int(raw)
        except ValueError:
            return 0
    if n < 2 or n > MAX_ID_BURST:
        return 0
    return n


def preceding_id_burst(rows: list, idx: int, party_fn) -> list:
    """老师这句之前、连着发的带编号消息。中间插老师说话或隔太久就停。"""
    if idx <= 0:
        return []
    now = parse_msg_time(message_time(rows[idx]))
    collected = []
    last_t = None
    for j in range(idx - 1, -1, -1):
        prev = rows[j]
        party = party_fn(message_sender(prev), "wecom")
        t = parse_msg_time(message_time(prev))
        if party == "甲方":
            break
        if party != "乙方":
            continue
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if last_t and t and abs((last_t - t).total_seconds()) > BURST_GAP_MINUTES * 60:
            break
        blob = message_blob(prev)
        people = named_people(blob)
        if not people:
            people = [{"talent_id": x, "company": ""} for x in talent_ids_in(blob)]
        if not people:
            continue
        if t:
            last_t = t
        for p in reversed(people):
            collected.append(p)
        if len(collected) >= MAX_ID_BURST:
            break
    collected.reverse()
    seen = set()
    out = []
    for p in collected:
        tid = str(p.get("talent_id") or "")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        out.append({"talent_id": tid, "company": p.get("company") or ""})
    return out


def _people_from_blob(blob: str) -> list:
    people = named_people(blob)
    if not people:
        people = [{"talent_id": x, "company": ""} for x in talent_ids_in(blob)]
    out = []
    src = str(blob or "")
    for p in people or []:
        if not isinstance(p, dict):
            continue
        row = dict(p)
        row["src_blob"] = src
        out.append(row)
    return out


def lookback_recent_id_cluster(rows: list, idx: int, party_fn) -> list:
    """问句里可以没有编号：往前找最近一批带号的我方消息。中间可以夹杂老师/闲聊，不必紧挨着。"""
    if idx <= 0:
        return []
    now = parse_msg_time(message_time(rows[idx]))
    start = None
    for j in range(idx - 1, -1, -1):
        t = parse_msg_time(message_time(rows[j]))
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if party_fn(message_sender(rows[j]), "wecom") != "乙方":
            continue
        if _people_from_blob(message_blob(rows[j])):
            start = j
            break
    if start is None:
        return []
    collected = []
    last_t = parse_msg_time(message_time(rows[start]))
    for j in range(start, -1, -1):
        t = parse_msg_time(message_time(rows[j]))
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if party_fn(message_sender(rows[j]), "wecom") != "乙方":
            continue
        src = message_blob(rows[j])
        people = _people_from_blob(src)
        if not people:
            continue
        if last_t and t and abs((last_t - t).total_seconds()) > BURST_GAP_MINUTES * 60:
            break
        if t:
            last_t = t
        for p in reversed(people):
            collected.append(p)
        if len(collected) >= MAX_ID_BURST:
            break
    collected.reverse()
    seen = set()
    out = []
    for p in collected:
        tid = str(p.get("talent_id") or "")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        out.append({
            "talent_id": tid,
            "company": p.get("company") or "",
            "src_blob": p.get("src_blob") or "",
        })
    return out


async def confirm_offer_people(people: list, ask_blob: str, *, llm=None, use_llm: bool = True) -> list:
    """成卡前筛编号：计量丢掉；句首/ID：/文件名/问句点号留下；其余问 Gemini，失败或否决不建。"""
    ask = str(ask_blob or "")
    keep = []
    gray = []
    seen = set()
    for p in people or []:
        if not isinstance(p, dict):
            continue
        tid = str(p.get("talent_id") or "").strip()
        if not tid or tid in seen:
            continue
        src = str(p.get("src_blob") or ask)
        if _id_only_in_measure(tid, src) and not _id_named_in(tid, ask) and not (
            _id_standalone_in(tid, ask) and not _id_only_in_measure(tid, ask)
        ):
            continue
        if (
            _id_named_in(tid, src)
            or _id_named_in(tid, ask)
            or (_id_standalone_in(tid, ask) and not _id_only_in_measure(tid, ask))
        ):
            seen.add(tid)
            keep.append(p)
            continue
        if _blob_is_bare_id(src, tid) and not ask.strip():
            continue
        seen.add(tid)
        gray.append(p)
    if not gray:
        return keep
    if not use_llm:
        return keep
    items = [
        {
            "talent_id": str(p.get("talent_id") or ""),
            "src_blob": str(p.get("src_blob") or ask),
            "ask_blob": ask,
        }
        for p in gray
    ]
    verdicts = {}
    try:
        if llm is not None and hasattr(llm, "judge_talent_ids"):
            verdicts = await llm.judge_talent_ids(items)
        else:
            from . import wecom_recommend_llm as RecLLM
            verdicts = await RecLLM.judge_talent_ids(items)
    except Exception:
        verdicts = {}
    if not isinstance(verdicts, dict):
        verdicts = {}
    for p in gray:
        tid = str(p.get("talent_id") or "")
        if verdicts.get(tid) is True:
            keep.append(p)
    return keep


def _is_report_noise(blob: str) -> bool:
    """推荐报告/清单文件名不算刚推的人。"""
    s = str(blob or "")
    if not _REPORT.search(s):
        return False
    if _is_askish(s):
        return False
    return True


def _dedupe_people(rows: list) -> list:
    order = []
    by_id = {}
    for p in rows or []:
        if not isinstance(p, dict):
            continue
        tid = str(p.get("talent_id") or "").strip()
        if not tid:
            continue
        if tid not in by_id:
            order.append(tid)
            by_id[tid] = {"talent_id": tid, "company": p.get("company") or ""}
        elif p.get("company"):
            by_id[tid]["company"] = p.get("company") or by_id[tid]["company"]
    return [by_id[t] for t in order[:MAX_ID_BURST]]


def _recent_pushed_people(rows: list, idx: int, party_fn) -> list:
    """老师没写号时，上文我方刚推的编号。跳过推荐报告，中间允许夹老师短句。"""
    if idx <= 0:
        return []
    now = parse_msg_time(message_time(rows[idx]))
    start = None
    for j in range(idx - 1, -1, -1):
        t = parse_msg_time(message_time(rows[j]))
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if party_fn(message_sender(rows[j]), "wecom") != "乙方":
            continue
        blob = message_blob(rows[j])
        if _is_report_noise(blob):
            continue
        if _people_from_blob(blob):
            start = j
            break
    if start is None:
        return []
    collected = []
    last_t = parse_msg_time(message_time(rows[start]))
    for j in range(start, -1, -1):
        t = parse_msg_time(message_time(rows[j]))
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if party_fn(message_sender(rows[j]), "wecom") != "乙方":
            continue
        blob = message_blob(rows[j])
        if _is_report_noise(blob):
            continue
        people = _people_from_blob(blob)
        if not people:
            continue
        if last_t and t and abs((last_t - t).total_seconds()) > BURST_GAP_MINUTES * 60:
            break
        if t:
            last_t = t
        for p in reversed(people):
            collected.append(p)
        if len(collected) >= MAX_ID_BURST:
            break
    collected.reverse()
    return _dedupe_people(collected)


def _company_mentioned(blob: str, company: str) -> bool:
    """老师句里点到了这张卡的企业（全称或简称，如吉邦）。"""
    s = str(blob or "")
    co = norm_company(company)
    if len(co) < 2 or not s:
        return False
    if co in s:
        return True
    core = _CO_TAIL.sub("", co)
    if len(core) >= 2 and core in s:
        return True
    for n in range(min(6, len(core)), 1, -1):
        for i in range(0, len(core) - n + 1):
            part = core[i:i + n]
            if part in _WEAK_ORG:
                continue
            if part in s:
                return True
    return False


def _org_cues_from_text(blob: str) -> list:
    """老师这句里点到的企业简称/全称。没有则空，不当作点了企业。"""
    s = str(blob or "")
    raw = []
    for m in _CO_ENTITY.finditer(s):
        raw.append(m.group(1) or "")
    for m in _ORG_NO.finditer(s):
        raw.append(m.group(1) or "")
    for m in _ORG_FROM.finditer(s):
        raw.append(m.group(1) or "")
    for m in _FILE_ORG_PLUS.finditer(s):
        raw.append(m.group(1) or "")
    out = []
    seen = set()
    for item in raw:
        core = _CO_TAIL.sub("", norm_company(item))
        if len(core) < 2 or core in _WEAK_ORG or core in seen:
            continue
        seen.add(core)
        out.append(core)
    return out


def _src_tied_to_org(src: str, company: str, teacher_blob: str, cues: list) -> bool:
    if company and _company_mentioned(teacher_blob, company):
        return True
    hay = str(src or "") + " " + str(company or "")
    for cue in cues or []:
        if cue and cue not in _WEAK_ORG and cue in hay:
            return True
    for a in _FILE_ORG_PLUS.findall(hay):
        if a and a not in _WEAK_ORG and a in str(teacher_blob or ""):
            return True
    return False


def _recent_pushed_tied_to_org(rows: list, idx: int, party_fn, teacher_blob: str, cues: list) -> list:
    """刚推名单里写明配给老师点到的这家企业的人。"""
    if idx <= 0:
        return []
    now = parse_msg_time(message_time(rows[idx]))
    start = None
    for j in range(idx - 1, -1, -1):
        t = parse_msg_time(message_time(rows[j]))
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if party_fn(message_sender(rows[j]), "wecom") != "乙方":
            continue
        blob = message_blob(rows[j])
        if _is_report_noise(blob):
            continue
        if _people_from_blob(blob):
            start = j
            break
    if start is None:
        return []
    collected = []
    last_t = parse_msg_time(message_time(rows[start]))
    for j in range(start, -1, -1):
        t = parse_msg_time(message_time(rows[j]))
        if now and t and (now - t).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        if party_fn(message_sender(rows[j]), "wecom") != "乙方":
            continue
        blob = message_blob(rows[j])
        if _is_report_noise(blob):
            continue
        people = _people_from_blob(blob)
        if not people:
            continue
        if last_t and t and abs((last_t - t).total_seconds()) > BURST_GAP_MINUTES * 60:
            break
        if t:
            last_t = t
        for p in reversed(people):
            if _src_tied_to_org(blob, p.get("company") or "", teacher_blob, cues):
                collected.append(p)
        if len(collected) >= MAX_ID_BURST:
            break
    collected.reverse()
    return _dedupe_people(collected)


def _org_cards_people(blob: str, cards: list) -> list:
    """点到企业名时，该企业下所有未结案卡，不限 48 小时。"""
    out = []
    seen = set()
    s = str(blob or "")
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("status") or "") not in OPEN_STATUSES:
            continue
        tid = str(c.get("talent_id") or "")
        if not tid or tid in seen:
            continue
        ask = str(c.get("ask_text") or "")
        aliases = _FILE_ORG_PLUS.findall(ask)
        hit = _company_mentioned(s, str(c.get("company") or ""))
        if not hit:
            for a in aliases:
                if a and a not in _WEAK_ORG and a in s:
                    hit = True
                    break
        if not hit and any(a in ask and a in s for a in aliases if a and a not in _WEAK_ORG):
            hit = True
        if not hit:
            continue
        seen.add(tid)
        out.append({"talent_id": tid, "company": c.get("company") or ""})
    return out


def _window_open_people(cards: list, rows: list, idx: int) -> list:
    """近窗消息里出现过的未结案卡。"""
    start = max(0, int(idx) - int(WINDOW_BEFORE))
    ids = set()
    for m in rows[start:idx]:
        ids.update(talent_ids_in(message_blob(m)))
    if not ids:
        return []
    out = []
    seen = set()
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("status") or "") not in OPEN_STATUSES:
            continue
        tid = str(c.get("talent_id") or "")
        if not tid or tid not in ids or tid in seen:
            continue
        seen.add(tid)
        out.append({"talent_id": tid, "company": c.get("company") or ""})
    return out


def no_id_stance_people(cards: list, rows: list, idx: int, party_fn, blob: str) -> list:
    """没编号时按老师点名收窄：点了企业只送这家；没点企业才送刚推名单和近窗未结案。"""
    org_people = _org_cards_people(blob, cards)
    cues = _org_cues_from_text(blob)
    if org_people or cues:
        pushed = _recent_pushed_tied_to_org(rows, idx, party_fn, blob, cues)
        return _dedupe_people(list(org_people) + list(pushed))
    people = []
    people.extend(_recent_pushed_people(rows, idx, party_fn))
    people.extend(_window_open_people(cards, rows, idx))
    return _dedupe_people(people)


def staff_ask_people(blob: str, rows: list, idx: int, party_fn) -> list:
    """我方在问要不要人时，编号可在本句，也可在上文（不必紧挨着）。"""
    s = str(blob or "")
    if not ask_seeks_confirm(s):
        return []
    people = _people_from_blob(s)
    if people:
        return people
    return lookback_recent_id_cluster(rows, idx, party_fn)


def open_episode_cards(cards: list, at_time: str) -> list:
    """48 小时内还没关闭的推荐轮。"""
    now = parse_msg_time(at_time)
    out = []
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("status") or "") not in OPEN_STATUSES:
            continue
        at = parse_msg_time(str(c.get("ask_time") or ""))
        if now and at and (now - at).total_seconds() > BATCH_REPLY_HOURS * 3600:
            continue
        out.append(c)
    return out


def teacher_plain_yes(blob: str) -> bool:
    s = re.sub(r"\s+", "", str(blob or "")).strip("。.!！~～、，, ")
    return bool(s) and bool(_PLAIN_YES.match(s))


def teacher_is_noise(blob: str) -> bool:
    s = str(blob or "").strip()
    if not s:
        return True
    if _TEACHER_NOISE.search(s) and not named_people(s) and not parse_batch_count(s):
        return True
    return False


def teacher_context_batch(blob: str, burst: list) -> list:
    """老师没写号、但说要这 N 个，且紧挨着刚发的就是 N 个编号、回复未超时。"""
    s = str(blob or "")
    if named_people(s):
        return []
    n = parse_batch_count(s)
    if not n:
        return []
    if not (_TEACHER_ACCEPT.search(s) or re.search(r"要", s)):
        return []
    if _TEACHER_REJECT.search(s):
        return []
    rows = [p for p in (burst or []) if p.get("talent_id")]
    if len(rows) != n:
        return []
    ev = s[:160].replace("\n", " / ")
    return [{
        "talent_id": p["talent_id"],
        "company": p.get("company") or "",
        "stance": "accept",
        "evidence": ev,
    } for p in rows]


def _is_askish(blob: str) -> bool:
    s = str(blob or "")
    return bool(_COARSE_ASK.search(s) or _QMARK.search(s) or _CONFIRM_ASK.search(s) or _QUESTIONISH.search(s))


def rule_offer_people(blob: str) -> list:
    """只有我方在问老师要不要这个号，才规则建卡。推荐报告/清单文件名不算在推人。"""
    s = str(blob or "")
    if not s or not ask_seeks_confirm(s):
        return []
    ids = talent_ids_in(s)
    if len(ids) != 1:
        return []
    f = extract_fields(s)
    f["talent_id"] = ids[0]
    f["source"] = "rule"
    return [f]


def coarse_offer(blob: str, window: str = "") -> bool:
    """必须像在问老师要不要人。光文件名里有编号、推荐报告，不算。"""
    s = str(blob or "").strip()
    if len(s) < 2:
        return False
    compact = re.sub(r"\s+", "", s)
    if _NOISE_ONLY.match(compact):
        return False
    if not _is_askish(s):
        return False
    if talent_ids_in(s) or _id_co_hit(s):
        return True
    if _CO_ENTITY.search(s):
        return True
    w = str(window or "").strip()
    if w and (talent_ids_in(w) or _id_co_hit(w) or _CO_ENTITY.search(w)):
        return True
    return False


def norm_company(name: str) -> str:
    return re.sub(r"\s+", "", str(name or "")).strip("·.-_—–/／")


def extract_fields(blob: str) -> dict:
    s = str(blob or "")
    talent_id = ""
    company = ""
    hit = _id_co_hit(s)
    if hit:
        talent_id, company = hit[0], hit[1]
    if not talent_id:
        people = named_people(s)
        if people:
            talent_id = people[0]["talent_id"]
            company = people[0].get("company") or company
    if not talent_id:
        nums = talent_ids_in(s)
        talent_id = str(nums[0]) if nums else ""
    if not company:
        m2 = _CO_LABEL.search(s)
        if m2:
            company = (m2.group(1) or "").strip()
    if not company:
        company = _first_org_entity(s)
    company = drop_junk_company(company)
    region = ""
    rm = _REGION.search(s)
    if rm:
        region = next((g for g in rm.groups() if g), "") or ""
    plan = ""
    pm = _PLAN.search(s)
    if pm:
        plan = next((g for g in pm.groups() if g), "") or ""
    return {
        "talent_id": str(talent_id or "").strip(),
        "company": str(company or "").strip()[:40],
        "region": str(region or "").strip()[:16],
        "plan": str(plan or "").strip()[:16],
    }


def sort_messages(messages: list) -> list:
    rows = [m for m in (messages or []) if isinstance(m, dict)]

    def key(m):
        return (message_time(m), message_id_of(m))

    return sorted(rows, key=key)


def assemble_window(messages: list, idx: int, before: int = WINDOW_BEFORE, party_fn=None) -> tuple[str, list]:
    pfn = party_fn or (lambda sender, platform="wecom", data=None: party_of(sender, platform, data))
    start = max(0, int(idx) - int(before))
    chunk = messages[start: int(idx) + 1]
    lines = []
    for i, m in enumerate(chunk):
        party = pfn(message_sender(m), "wecom")
        blob = message_blob(m)[:800]
        fname = str(m.get("attachment_name") or m.get("filename") or "")
        extra = (" 文件名:" + fname) if fname and fname not in blob else ""
        lines.append(
            "[" + str(i) + "] " + party + " " + message_sender(m)
            + " " + message_time(m) + "：" + blob + extra
        )
    return "\n".join(lines), chunk


def parse_msg_time(raw: str):
    s = str(raw or "").strip().replace("/", "-")
    if not s:
        return None
    for fmt, n in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16)):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def card_identity(talent_id: str, company: str) -> str:
    return str(talent_id or "").strip() + "|" + norm_company(company)


def find_open_card(cards: list, talent_id: str, company: str) -> dict | None:
    tid = str(talent_id or "").strip()
    if not tid:
        return None
    co = norm_company(company)
    for c in reversed(cards or []):
        if not isinstance(c, dict):
            continue
        if str(c.get("status") or "") not in OPEN_STATUSES:
            continue
        if str(c.get("talent_id") or "") != tid:
            continue
        if co and norm_company(c.get("company") or "") and norm_company(c.get("company") or "") != co:
            continue
        if co and not norm_company(c.get("company") or ""):
            return c
        if not co:
            return c
        if norm_company(c.get("company") or "") == co:
            return c
    return None


def find_card_by_talent_id(cards: list, talent_id: str, *, open_only: bool = True) -> dict | None:
    """同一编号取最近一张；老师改企业时忽略卡上旧公司。"""
    tid = str(talent_id or "").strip()
    if not tid:
        return None
    hit = None
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("talent_id") or "") != tid:
            continue
        if open_only and str(c.get("status") or "") not in OPEN_STATUSES:
            continue
        hit = c
    return hit


def find_card_by_ask(cards: list, msgid: str) -> dict | None:
    want = str(msgid or "").strip()
    if not want:
        return None
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("ask_message_id") or "") == want:
            return c
        src = c.get("source_message_ids") or []
        if want in {str(x) for x in src}:
            return c
    return None


def open_cards_before(cards: list, before_id: str = "", before_time: str = "") -> list:
    out = []
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("status") or "") not in OPEN_STATUSES:
            continue
        at = str(c.get("ask_time") or "")
        if before_time and at and at > before_time:
            continue
        out.append(c)
    return out[-MAX_OPEN_FOR_STANCE:]


def adjacent_single_ask_card(cards: list, rows: list, idx: int, party_fn) -> dict | None:
    """48 小时内若只有一轮、一个号，老师这句落到那张。问句本身可以没有编号。"""
    recent = open_episode_cards(cards, message_time(rows[idx]))
    if len(recent) == 1:
        return recent[0]
    if idx <= 0:
        return None
    now = parse_msg_time(message_time(rows[idx]))
    for j in range(idx - 1, -1, -1):
        prev = rows[j]
        if party_fn(message_sender(prev), "wecom") != "乙方":
            continue
        blob = message_blob(prev)
        if not ask_seeks_confirm(blob):
            continue
        pt = parse_msg_time(message_time(prev))
        if now and pt and (now - pt).total_seconds() > BATCH_REPLY_HOURS * 3600:
            break
        people = staff_ask_people(blob, rows, j, party_fn)
        if len(people) != 1:
            return None
        return find_card_by_talent_id(cards, people[0]["talent_id"], open_only=True)
    return None


def merge_fields(rule: dict, llm: dict) -> dict:
    rule = rule if isinstance(rule, dict) else {}
    llm = llm if isinstance(llm, dict) else {}
    out = {}
    for k in ("talent_id", "company", "region", "plan"):
        lv = str(llm.get(k) or llm.get({"talent_id": "talentId"}.get(k, k)) or "").strip()
        rv = str(rule.get(k) or "").strip()
        if k == "talent_id":
            out[k] = lv if is_talent_id(lv) else (rv if is_talent_id(rv) else "")
        elif k == "company":
            out[k] = drop_junk_company(lv) or drop_junk_company(rv)
        else:
            out[k] = lv or rv
    return out


def window_preview(window_msgs: list) -> list:
    out = []
    rows = [m for m in (window_msgs or []) if isinstance(m, dict)]
    for m in rows[-8:]:
        text = message_blob(m)[:180]
        if not text:
            continue
        out.append({
            "id": message_id_of(m),
            "time": message_time(m),
            "sender": message_sender(m),
            "text": text,
        })
    return out


def append_preview(card: dict, msg: dict) -> None:
    rows = list(card.get("thread") or [])
    mid = message_id_of(msg)
    if mid and any(str(x.get("id") or "") == mid for x in rows if isinstance(x, dict)):
        return
    text = message_blob(msg)[:180]
    if not text:
        return
    rows.append({
        "id": mid,
        "time": message_time(msg),
        "sender": message_sender(msg),
        "text": text,
    })
    card["thread"] = rows[-12:]


def _new_card(session_id: str, msg: dict, fields: dict, *, source: str, window_msgs=None) -> dict:
    blob = message_blob(msg)
    thread = window_preview(window_msgs)
    if not any(str(x.get("id") or "") == message_id_of(msg) for x in thread):
        thread = thread + window_preview([msg])
    return {
        "id": new_card_id(),
        "session_id": str(session_id or ""),
        "talent_id": str(fields.get("talent_id") or ""),
        "company": str(fields.get("company") or ""),
        "region": str(fields.get("region") or ""),
        "plan": str(fields.get("plan") or ""),
        "status": "pending",
        "ask_message_id": message_id_of(msg),
        "ask_time": message_time(msg),
        "ask_sender": message_sender(msg),
        "ask_text": blob[:400],
        "reply_message_id": "",
        "reply_time": "",
        "reply_sender": "",
        "reply_text": "",
        "stance": "",
        "evidence": str(fields.get("reason") or "")[:400],
        "quote_bound": False,
        "source": source,
        "source_message_ids": [x for x in [message_id_of(msg)] if x],
        "thread": thread[-12:],
    }


def apply_stance(card: dict, stance: str, msg: dict, *, evidence: str = "", quote_bound: bool = False) -> None:
    st = str(stance or "").strip().lower()
    mapping = {
        "accept": "accepted",
        "accepted": "accepted",
        "reject": "rejected",
        "rejected": "rejected",
        "hold": "hold",
        "pending": "pending",
        "unclear": "unclear",
    }
    nxt = mapping.get(st, "unclear")
    cur = str(card.get("status") or "pending")
    if cur in CLOSED_STATUSES and nxt == "unclear":
        return
    if cur == "accepted" and nxt not in ("rejected", "accepted"):
        return
    card["status"] = nxt
    card["stance"] = nxt
    card["reply_message_id"] = message_id_of(msg)
    card["reply_time"] = message_time(msg)
    card["reply_sender"] = message_sender(msg)
    card["reply_text"] = message_blob(msg)[:400]
    if evidence:
        card["evidence"] = str(evidence)[:400]
    if quote_bound:
        card["quote_bound"] = True
    append_preview(card, msg)


def _drop_invalid_cards(cards: list, messages=None) -> list:
    keep = []
    msgs = [m for m in (messages or []) if isinstance(m, dict)]
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        tid = str(c.get("talent_id") or "")
        if msgs:
            if id_in_chat(tid, msgs):
                keep.append(c)
            continue
        if is_talent_id(tid):
            keep.append(c)
    return keep


def _upsert_offer_card(cards: list, sid: str, msg: dict, fields: dict, *, source: str, window_msgs=None) -> str:
    """建卡或补字段。返回 created / updated / skip。"""
    tid = str(fields.get("talent_id") or "")
    if not tid:
        return "skip"
    hit = find_card_by_talent_id(cards, tid, open_only=False)
    if hit:
        for k in ("company", "region", "plan"):
            val = str(fields.get(k) or "").strip()
            if not val:
                continue
            if k == "company":
                val = drop_junk_company(val)
                if not val:
                    continue
                hit[k] = val
            elif not hit.get(k):
                hit[k] = val
        mid = message_id_of(msg)
        if mid and mid not in (hit.get("source_message_ids") or []):
            hit.setdefault("source_message_ids", []).append(mid)
        return "updated"
    cards.append(_new_card(sid, msg, fields, source=source, window_msgs=window_msgs))
    return "created"


def _stance_targets_from_people(sid: str, msg: dict, cards: list, people: list) -> list:
    """按老师这句点到的编号收卡；已有卡（含已成功/失败）不再新建。没有现卡才做幽灵卡。"""
    targets = []
    seen = set()
    for p in people or []:
        if not isinstance(p, dict):
            continue
        tid = str(p.get("talent_id") or "")
        if not tid or tid in seen:
            continue
        seen.add(tid)
        hit = find_card_by_talent_id(cards, tid, open_only=True) or find_card_by_talent_id(
            cards, tid, open_only=False
        )
        if hit:
            targets.append(hit)
            continue
        ghost = _new_card(
            sid, msg,
            {"talent_id": tid, "company": p.get("company") or ""},
            source="gemini",
            window_msgs=[msg],
        )
        ghost["_ghost"] = True
        targets.append(ghost)
    return targets


def _any_accept(items: list) -> bool:
    for row in items or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("stance") or "") in ("accept", "accepted"):
            return True
    return False


def merge_affirm(items: list, affirms: list) -> list:
    """第二步：肯定对象不是推荐人才时，accept 降为 unclear。"""
    rows = [a for a in (affirms or []) if isinstance(a, dict)]
    by_id = {str(a.get("card_id") or ""): a for a in rows}
    out = []
    for row in items or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        st = str(item.get("stance") or "")
        if st in ("accept", "accepted"):
            hit = by_id.get(str(item.get("card_id") or ""))
            if hit is None and len(rows) == 1:
                hit = rows[0]
            if hit is not None and not hit.get("aboutRecommend"):
                item["stance"] = "unclear"
                ev = str(hit.get("evidence") or "").strip()
                if ev:
                    item["evidence"] = ev
        out.append(item)
    return out


async def scan_messages(
    session_id: str,
    messages: list,
    *,
    llm=None,
    party_fn: Callable | None = None,
    use_llm: bool = True,
    full: bool = False,
) -> dict:
    """扫描会话消息。full=True 清空旧卡从开头重判。态度只打老师点到的编号。"""
    sid = str(session_id or "").strip()
    if not sid:
        raise ValueError("缺少 session_id")
    party_fn = party_fn or (lambda sender, platform="wecom", data=None: party_of(sender, platform, data))
    rows = sort_messages(messages)
    pack = load_session(sid)
    if full:
        cards = []
        skipped = set()
    else:
        cards = _drop_invalid_cards(list(pack.get("cards") or []), rows)
        skipped = set(str(x) for x in (pack.get("skipped_ask_ids") or []))
    offer_calls = 0
    stance_calls = 0
    created = 0
    updated = 0
    notes = []
    start_idx = 0
    cursor = "" if full else str(pack.get("scan_cursor") or "").strip()
    if cursor and not full:
        for i, m in enumerate(rows):
            if message_id_of(m) == cursor:
                start_idx = i + 1
                break
    if start_idx >= len(rows) and rows and cursor:
        notes.append("没有新消息")
    handled_id = cursor if start_idx else ""
    capped = False
    batch_n = max(0, len(rows) - start_idx)
    last_idx = start_idx - 1
    set_scan_progress(
        sid,
        running=True,
        done=False,
        full=bool(full),
        total=len(rows),
        start=start_idx,
        batch=batch_n,
        scanned=0,
        offerCalls=0,
        stanceCalls=0,
        maxOffer=MAX_OFFER_CALLS,
        maxStance=MAX_STANCE_CALLS,
        created=0,
        phase="scanning",
        capped=False,
        error="",
    )

    def persist() -> None:
        pack["cards"] = cards
        pack["skipped_ask_ids"] = sorted(skipped)
        if handled_id:
            pack["scan_cursor"] = handled_id
        snap = {
            "session_id": pack.get("session_id") or sid,
            "updated_at": pack.get("updated_at") or "",
            "scan_cursor": pack.get("scan_cursor") or "",
            "skipped_ask_ids": list(pack.get("skipped_ask_ids") or []),
            "cards": [dict(c) for c in cards if isinstance(c, dict)],
        }
        save_session(snap)

    async def persist_async() -> None:
        await asyncio.to_thread(persist)

    async def bump(at_idx: int, phase: str = "scanning") -> None:
        scanned = max(0, int(at_idx) - start_idx + 1) if at_idx >= start_idx else 0
        set_scan_progress(
            sid,
            running=True,
            done=False,
            scanned=scanned,
            current=at_idx,
            offerCalls=offer_calls,
            stanceCalls=stance_calls,
            created=created,
            phase=phase,
            capped=capped,
        )
        # 全量扫只在成功结束时整份替换磁盘，避免中途清空或盖掉旧卡。
        if (not full) and int(at_idx) % 15 == 0:
            await persist_async()
        else:
            await asyncio.sleep(0)

    async def offer_judge(window_text: str, window_msgs: list) -> dict:
        nonlocal offer_calls
        if not use_llm:
            return {"is_offer": False}
        offer_calls += 1
        if llm is not None and hasattr(llm, "judge_offer"):
            return await _gated_llm(llm.judge_offer(window_text, window_msgs))
        from . import wecom_recommend_llm as RecLLM
        return await _gated_llm(RecLLM.judge_offer(window_text, window_msgs))

    async def stance_judge(open_cards: list, teacher_text: str, teacher_msg: dict, window_text: str = "") -> list:
        nonlocal stance_calls
        if not use_llm:
            return []

        async def _first():
            nonlocal stance_calls
            stance_calls += 1
            if llm is not None and hasattr(llm, "judge_stances"):
                return await _gated_llm(llm.judge_stances(
                    open_cards, teacher_text, teacher_msg, window_text=window_text,
                ))
            from . import wecom_recommend_llm as RecLLM
            return await _gated_llm(RecLLM.judge_stances(
                open_cards, teacher_text, teacher_msg, window_text=window_text,
            ))

        async def _second(items: list) -> list:
            nonlocal stance_calls
            if not _any_accept(items):
                return items
            if llm is not None and not hasattr(llm, "judge_affirm_target"):
                return items
            if stance_calls >= MAX_STANCE_CALLS:
                return items
            try:
                stance_calls += 1
                if llm is not None and hasattr(llm, "judge_affirm_target"):
                    affirms = await _gated_llm(llm.judge_affirm_target(
                        open_cards, teacher_text, window_text,
                    ))
                else:
                    from . import wecom_recommend_llm as RecLLM
                    affirms = await _gated_llm(RecLLM.judge_affirm_target(
                        open_cards, teacher_text, window_text,
                    ))
            except Exception as e:
                notes.append("肯定对象判定失败：" + str(e)[:120])
                return items
            return merge_affirm(items, affirms)

        items = await _first()
        return await _second(items)

    def apply_named_teacher(actions: list, msg: dict) -> None:
        nonlocal created, updated
        for a in actions or []:
            tid = str(a.get("talent_id") or "")
            if not tid:
                continue
            card = find_card_by_talent_id(cards, tid, open_only=True)
            if card is None:
                card = _new_card(
                    sid, msg,
                    {"talent_id": tid, "company": a.get("company") or "", "reason": a.get("evidence") or ""},
                    source="rule",
                    window_msgs=[msg],
                )
                cards.append(card)
                created += 1
            if a.get("company"):
                card["company"] = a["company"]
            apply_stance(
                card,
                a.get("stance") or "accept",
                msg,
                evidence=str(a.get("evidence") or "")[:160],
            )
            updated += 1

    if full:
        pack["scan_cursor"] = ""

    try:
        for idx, msg in enumerate(rows):
            if idx < start_idx:
                continue
            last_idx = idx
            await bump(idx)
            sender = message_sender(msg)
            party = party_fn(sender, "wecom")
            blob = message_blob(msg)
            mid = message_id_of(msg)

            if party == "乙方":
                if mid and (find_card_by_ask(cards, mid) or mid in skipped):
                    handled_id = mid or handled_id
                    continue
                window_text, window_msgs = assemble_window(rows, idx, party_fn=party_fn)
                chat = chat_corpus(window_msgs)
                if not coarse_offer(blob, window=chat):
                    handled_id = mid or handled_id
                    continue
                if offer_calls >= MAX_OFFER_CALLS:
                    notes.append("询问判定次数已达上限，其余下次再扫")
                    capped = True
                    break
                await bump(idx, "offer")
                try:
                    judged = await offer_judge(window_text, window_msgs)
                except Exception as e:
                    notes.append("询问判定失败：" + str(e)[:120])
                    handled_id = mid or handled_id
                    continue
                if not isinstance(judged, dict) or not judged.get("is_offer"):
                    if mid:
                        skipped.add(mid)
                    handled_id = mid or handled_id
                    continue
                people = _people_from_blob(blob)
                if not people:
                    people = lookback_recent_id_cluster(rows, idx, party_fn)
                judged_tid = str(judged.get("talent_id") or "")
                if judged_tid and id_in_chat(judged_tid, window_msgs):
                    if not any(str(p.get("talent_id") or "") == judged_tid for p in people):
                        people = [{
                            "talent_id": judged_tid,
                            "company": judged.get("company") or "",
                            "src_blob": blob,
                        }] + list(people)
                people = await confirm_offer_people(
                    people, blob, llm=llm, use_llm=use_llm,
                )
                extra = extract_fields(blob)
                win_rule = extract_fields(chat)
                wrote = False
                for p in people:
                    tid = str(p.get("talent_id") or "")
                    if not id_in_chat(tid, window_msgs):
                        continue
                    fields = {
                        "talent_id": tid,
                        "company": _company_for_tid(tid, p, extra, chat, judged),
                        "region": str(extra.get("region") or judged.get("region") or win_rule.get("region") or ""),
                        "plan": str(extra.get("plan") or judged.get("plan") or win_rule.get("plan") or ""),
                    }
                    op = _upsert_offer_card(
                        cards, sid, msg, fields,
                        source=str(judged.get("source") or "gemini"),
                        window_msgs=window_msgs,
                    )
                    if op == "created":
                        created += 1
                        wrote = True
                    elif op == "updated":
                        updated += 1
                        wrote = True
                if not wrote:
                    if mid:
                        skipped.add(mid)
                handled_id = mid or handled_id

            elif party == "甲方":
                if teacher_is_noise(blob):
                    handled_id = mid or handled_id
                    continue
                if not teacher_said_something(msg):
                    handled_id = mid or handled_id
                    continue
                qid = quote_message_id(msg)
                bound = find_card_by_ask(cards, qid) if qid else None
                quote_bound = False
                targets = []
                blob_people = _people_from_blob(blob)
                ground_people = []
                if bound and str(bound.get("status") or "") in OPEN_STATUSES:
                    targets = [bound]
                    quote_bound = True
                elif blob_people:
                    ground_people = blob_people
                    targets = _stance_targets_from_people(sid, msg, cards, blob_people)
                elif reply_is_ack(blob) or teacher_plain_yes(blob):
                    one = adjacent_single_ask_card(cards, rows, idx, party_fn)
                    if one:
                        targets = [one]
                else:
                    batch = no_id_stance_people(cards, rows, idx, party_fn, blob)
                    if batch:
                        ground_people = batch
                        targets = _stance_targets_from_people(sid, msg, cards, batch)
                    else:
                        one = adjacent_single_ask_card(cards, rows, idx, party_fn)
                        if one:
                            targets = [one]
                if not targets:
                    handled_id = mid or handled_id
                    continue
                if not ground_people and not quote_bound and len(targets) != 1:
                    handled_id = mid or handled_id
                    continue
                if stance_calls >= MAX_STANCE_CALLS:
                    notes.append("老师态度判定次数已达上限")
                    capped = True
                    break
                await bump(idx, "stance")
                try:
                    window_text, _win_msgs = assemble_window(rows, idx, party_fn=party_fn)
                    items = await stance_judge(targets, blob, msg, window_text)
                except Exception as e:
                    notes.append("态度判定失败：" + str(e)[:120])
                    handled_id = mid or handled_id
                    continue
                by_id = {str(c.get("id") or ""): c for c in targets}
                used = set()
                for row in items or []:
                    if not isinstance(row, dict):
                        continue
                    cid = str(row.get("card_id") or row.get("cardId") or "")
                    card = by_id.get(cid)
                    if not card and len(targets) == 1:
                        card = targets[0]
                    if not card or id(card) in used:
                        continue
                    used.add(id(card))
                    st = str(row.get("stance") or "")
                    ev = str(row.get("evidence") or "")
                    if st in ("unclear", "", "pending"):
                        continue
                    if card.get("_ghost"):
                        if st not in ("accept", "accepted", "reject", "rejected"):
                            continue
                        card.pop("_ghost", None)
                        cards.append(card)
                        created += 1
                    if st in ("accept", "accepted"):
                        co_map = {
                            str(p.get("talent_id") or ""): (p.get("company") or "")
                            for p in (blob_people or [])
                            if p.get("company")
                        }
                        co = co_map.get(str(card.get("talent_id") or ""))
                        if co:
                            card["company"] = drop_junk_company(co) or card.get("company") or ""
                    apply_stance(
                        card, st, msg,
                        evidence=ev, quote_bound=quote_bound,
                    )
                    updated += 1
                handled_id = mid or handled_id
            else:
                handled_id = mid or handled_id
    except BaseException as e:
        cancelled = isinstance(e, asyncio.CancelledError)
        if not full:
            persist()
        scanned_n = max(0, last_idx - start_idx + 1) if last_idx >= start_idx else 0
        set_scan_progress(
            sid,
            running=False,
            done=True,
            scanned=scanned_n,
            offerCalls=offer_calls,
            stanceCalls=stance_calls,
            created=created,
            phase="cancelled" if cancelled else "error",
            error="" if cancelled else str(e)[:200],
            capped=capped,
            batch=batch_n,
            total=len(rows),
            start=start_idx,
            maxOffer=MAX_OFFER_CALLS,
            maxStance=MAX_STANCE_CALLS,
        )
        raise

    if handled_id:
        pack["scan_cursor"] = handled_id
    elif rows and not capped:
        pack["scan_cursor"] = message_id_of(rows[-1])
        handled_id = pack["scan_cursor"]
    persist()
    scanned_n = max(0, last_idx - start_idx + 1) if last_idx >= start_idx else 0
    set_scan_progress(
        sid,
        running=False,
        done=True,
        scanned=scanned_n,
        offerCalls=offer_calls,
        stanceCalls=stance_calls,
        created=created,
        phase="done",
        error="",
        capped=capped,
        batch=batch_n,
        total=len(rows),
        start=start_idx,
        maxOffer=MAX_OFFER_CALLS,
        maxStance=MAX_STANCE_CALLS,
    )
    out = public_pack(pack)
    out["created"] = created
    out["updated"] = updated
    out["offerCalls"] = offer_calls
    out["stanceCalls"] = stance_calls
    done_idx = idx if rows else -1
    out["scanned"] = max(0, done_idx - start_idx + (0 if capped else 1)) if rows and done_idx >= start_idx else 0
    out["scanFrom"] = start_idx
    out["scanTotal"] = len(rows)
    out["full"] = bool(full)
    out["incremental"] = bool(cursor) and not full
    out["capped"] = capped
    out["notes"] = notes
    return out
