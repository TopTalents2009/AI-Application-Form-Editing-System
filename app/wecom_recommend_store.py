"""企微推荐人才卡落盘：按会话一份 JSON。"""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime
from pathlib import Path

from .config import DATA_DIR, atomic_replace

_STORE_DIR = DATA_DIR / "data" / "wecom_recommend"
_SAFE = re.compile(r"[^\w.\-]+")

STATUSES = ("pending", "hold", "accepted", "rejected", "unclear")
STATUS_LABEL = {
    "pending": "待确认",
    "hold": "暂缓",
    "accepted": "成功",
    "rejected": "失败",
    "unclear": "无法判断",
}


def _now() -> str:
    return datetime.now().strftime("%Y/%m/%d %H:%M:%S")


def new_card_id() -> str:
    return datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(3)


def session_key(session_id: str) -> str:
    raw = str(session_id or "").strip()
    if not raw:
        raise ValueError("缺少 session_id")
    return _SAFE.sub("_", raw)[:120] or "session"


def session_path(session_id: str) -> Path:
    _STORE_DIR.mkdir(parents=True, exist_ok=True)
    return _STORE_DIR / (session_key(session_id) + ".json")


def empty_pack(session_id: str) -> dict:
    return {
        "session_id": str(session_id or "").strip(),
        "updated_at": "",
        "scan_cursor": "",
        "skipped_ask_ids": [],
        "cards": [],
    }


def load_session(session_id: str) -> dict:
    path = session_path(session_id)
    if not path.exists():
        return empty_pack(session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return empty_pack(session_id)
    if not isinstance(data, dict):
        return empty_pack(session_id)
    cards = data.get("cards") if isinstance(data.get("cards"), list) else []
    skipped = data.get("skipped_ask_ids") if isinstance(data.get("skipped_ask_ids"), list) else []
    return {
        "session_id": str(data.get("session_id") or session_id).strip(),
        "updated_at": str(data.get("updated_at") or ""),
        "scan_cursor": str(data.get("scan_cursor") or ""),
        "skipped_ask_ids": [str(x) for x in skipped if str(x).strip()],
        "cards": [c for c in cards if isinstance(c, dict)],
    }


def save_session(pack: dict) -> dict:
    if not isinstance(pack, dict):
        raise ValueError("推荐卡数据无效")
    sid = str(pack.get("session_id") or "").strip()
    if not sid:
        raise ValueError("缺少 session_id")
    pack = dict(pack)
    pack["session_id"] = sid
    pack["updated_at"] = _now()
    pack["cards"] = [c for c in (pack.get("cards") or []) if isinstance(c, dict)]
    pack["skipped_ask_ids"] = [str(x) for x in (pack.get("skipped_ask_ids") or []) if str(x).strip()]
    path = session_path(sid)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    atomic_replace(tmp, path)
    return pack


def public_card(card: dict) -> dict:
    c = card if isinstance(card, dict) else {}
    st = str(c.get("status") or "pending").strip()
    if st not in STATUSES:
        st = "pending"
    return {
        "id": str(c.get("id") or ""),
        "talentId": str(c.get("talent_id") or ""),
        "company": str(c.get("company") or ""),
        "region": str(c.get("region") or ""),
        "plan": str(c.get("plan") or ""),
        "status": st,
        "statusLabel": STATUS_LABEL.get(st, st),
        "askMessageId": str(c.get("ask_message_id") or ""),
        "askTime": str(c.get("ask_time") or ""),
        "askSender": str(c.get("ask_sender") or ""),
        "askText": str(c.get("ask_text") or "")[:400],
        "replyMessageId": str(c.get("reply_message_id") or ""),
        "replyTime": str(c.get("reply_time") or ""),
        "replySender": str(c.get("reply_sender") or ""),
        "replyText": str(c.get("reply_text") or "")[:400],
        "stance": str(c.get("stance") or ""),
        "evidence": str(c.get("evidence") or "")[:400],
        "quoteBound": bool(c.get("quote_bound")),
        "source": str(c.get("source") or ""),
        "thread": [
            {
                "id": str(x.get("id") or ""),
                "time": str(x.get("time") or ""),
                "sender": str(x.get("sender") or ""),
                "text": str(x.get("text") or "")[:180],
            }
            for x in (c.get("thread") or [])
            if isinstance(x, dict)
        ][:12],
    }


def public_pack(pack: dict) -> dict:
    cards = [public_card(c) for c in (pack.get("cards") or []) if isinstance(c, dict)]
    counts = {k: 0 for k in STATUSES}
    for c in cards:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    updated = str(pack.get("updated_at") or "")
    cursor = str(pack.get("scan_cursor") or "")
    return {
        "ok": True,
        "session_id": str(pack.get("session_id") or ""),
        "updatedAt": updated,
        "scanCursor": cursor,
        "hasCursor": bool(cursor.strip()),
        "ran": bool(updated or cursor or cards),
        "count": len(cards),
        "counts": counts,
        "cards": cards,
    }


def override_status(session_id: str, card_id: str, status: str, *, note: str = "") -> dict:
    st = str(status or "").strip()
    if st not in STATUSES:
        raise ValueError("结果只能是待确认/暂缓/成功/失败/无法判断")
    pack = load_session(session_id)
    cid = str(card_id or "").strip()
    hit = None
    for c in pack.get("cards") or []:
        if str(c.get("id") or "") == cid:
            hit = c
            break
    if not hit:
        raise ValueError("没有这张推荐卡")
    hit["status"] = st
    hit["stance"] = st
    if note:
        hit["evidence"] = str(note)[:400]
    hit["source"] = "manual"
    save_session(pack)
    return public_pack(pack)


def export_xlsx_bytes(pack: dict) -> bytes:
    from io import BytesIO
    try:
        from openpyxl import Workbook
    except ImportError as e:
        raise ValueError("服务器未安装 openpyxl，无法导出 Excel") from e
    wb = Workbook()
    ws = wb.active
    ws.title = "推荐人才"
    ws.append(["编号", "公司", "区域", "计划", "结果", "询问时间", "询问人", "老师回复", "依据", "是否引用绑定"])
    for c in pack.get("cards") or []:
        if not isinstance(c, dict):
            continue
        st = str(c.get("status") or "pending")
        ws.append([
            str(c.get("talent_id") or ""),
            str(c.get("company") or ""),
            str(c.get("region") or ""),
            str(c.get("plan") or ""),
            STATUS_LABEL.get(st, st),
            str(c.get("ask_time") or ""),
            str(c.get("ask_sender") or ""),
            str(c.get("reply_text") or "")[:500],
            str(c.get("evidence") or "")[:500],
            "是" if c.get("quote_bound") else "否",
        ])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
