# -*- coding: utf-8 -*-
"""同意见多定位：一条意见可对应多处原文，计划表重复条款、find/replace 不同。"""
from __future__ import annotations
import re
from difflib import SequenceMatcher
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def norm_find(s) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def norm_sid(s) -> str:
    s = str(s or "").strip().upper().strip("[]() ")
    m = re.fullmatch(r"S(\d+)([A-Z]*)", s) or re.fullmatch(r"(\d+)([A-Z]*)", s)
    if m:
        return "S" + str(int(m.group(1))) + (m.group(2) or "")
    return s


def find_in_app_text(app_text: str, find: str) -> bool:
    f = norm_find(find)
    if not f or len(f) < 4:
        return False
    body = norm_find(app_text)
    if f in body:
        return True
    if len(f) >= 8:
        return f[: max(6, int(len(f) * 0.8))] in body
    return False


def unique_cid(base: str, used: set) -> str:
    cid = base or "C"
    n = 2
    while cid in used:
        extra = chr(ord("A") + n - 1) if n < 26 else str(n)
        cid = (base or "C") + extra
        n += 1
    used.add(cid)
    return cid

_LINK_OP = re.compile(
    r"全文梳理|全文核对|内容重复|考虑整合|进行整合|去重|"
    r"切合|关联性|技术迁移|应用场景|"
    r"化学专业|材料专业|"
    r"英科|INK\s*AI|"
    r"另一(段|处|章)|前后矛盾|联动",
    re.I,
)
_MAJOR_FIX = re.compile(r"全文梳理|化学专业|材料专业")
_FIT = re.compile(
    r"切合|关联性|技术迁移|应用场景|"
    r"过渡不充分|过渡不足|"
    r"脱节|"
    r"企业主业|与企业主业|主业不符|"
    r"技术经历与企业|"
    r"(?i:\s+vs\s+|\bvs\b)|"
    r"偏向.{0,40}脱节"
)
_MERGE_DUP = re.compile(r"内容重复|考虑整合|进行整合|核心成果.{0,12}创新成果|创新成果.{0,12}核心成果")
_DEFER_LO = re.compile(r"并行实例|其他正文章节|由对应|无须在封面|无需在封面|交由.{0,8}章节")
_NAME_LIKE_OK = re.compile(r"[A-Za-z]{2,}|有限公司|公司|专业|大学|学院")
_NAME_SKIP = {
    "申报企业", "申报人", "有限公司", "专业", "大学", "公司",
    "系统", "研发", "技术", "材料", "成果", "创新",
}
_IDENTITY_WIN = re.compile(r"有效证件姓名|申报人姓名|出生日期")
_NAME_CLAUSE_JUNK = re.compile(r"[。！？；;]|开发了|提出了|针对")
_SINGLE_ACRONYM = re.compile(r"^[A-Z0-9]{4,12}$")
_MERGE_FIND_OK = re.compile(r"核心成果|研究方向|创新成果|成果\s*[1-5一二三四五]|概述")

HJ_MAJOR_SECS = ("个人基本信息", "教育", "专长成果")
QM_MAJOR_SECS = ("基本信息", "教育", "工作")
HJ_FIT_SECS = ("工作", "工作设想", "专长成果", "用人单位")
QM_FIT_SECS = ("工作", "工作计划", "基本信息")


def compact(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def is_link_opinion(text: str) -> bool:
    return bool(_LINK_OP.search(str(text or "")))


def is_merge_dup_opinion(text: str) -> bool:
    return bool(_MERGE_DUP.search(str(text or "")))


def is_major_fix_opinion(text: str) -> bool:
    return bool(_MAJOR_FIX.search(str(text or "")))


def is_fit_opinion(text: str) -> bool:
    return bool(_FIT.search(str(text or "")))


def clause_blob(c: dict) -> str:
    return str((c or {}).get("opinion") or "") + str((c or {}).get("clause") or "")


def _ws_idx(text: str) -> list[int]:
    return [i for i, ch in enumerate(text) if not ch.isspace()]


def compact_spans(text: str, needle: str) -> list[tuple[int, int]]:
    """去空白匹配 needle，返回原文 [start, end) 区间。"""
    raw = str(text or "")
    n = compact(needle)
    if len(n) < 4:
        return []
    body = compact(raw)
    idx = _ws_idx(raw)
    if len(idx) != len(body):
        return []
    out = []
    start = 0
    while True:
        j = body.find(n, start)
        if j < 0:
            break
        out.append((idx[j], idx[j + len(n) - 1] + 1))
        start = j + max(1, len(n))
    return out


_FIELD_STOPS = (
    "所属前沿领域", "申报人所属技术领域", "申报人技术专长", "申报人基本情况",
    "引进企业基本情况",
    "①重要履历", "①重要经历", "②主要技术能力", "②主要专业能力", "③标志性成果",
    "①职务职责", "②贡献",
    "回国(来华)前职务", "相当于国内职务情况",
    "是否属于以下领域", "主要研究类型",
)
_INNER_FIELD_STOPS = (
    "是否属于以下领域", "主要研究类型", "所属技术领域",
    "申报人所属技术领域", "所属前沿领域", "相当于国内职务情况",
)

# 下一栏目/表格标题：扩句只补全当前句，不得跨过这些边界（栏目由模型判断，边界是申报书结构）。
_SECTION_STOPS = (
    "工作成果及业绩", "四、工作成果",
    "代表性论文", "五、代表性",
    "二、主要学历", "教育经历（",
    "三、工作经历",
    "引进企业基本情况",
    "拟提供申报人支持条件",
    "六、工作计划", "工作计划及",
    "申报情况", "本人郑重承诺",
    "用人单位情况",
    "支持条件（包括工作和生活",
)
_TABLE_HEADER_LINES = {
    "序号", "起止时间", "资助和来源", "经费总额",
    "完成人排序", "申报人角色和任务",
}


def _is_line_start(raw: str, pos: int) -> bool:
    return pos <= 0 or (pos <= len(raw) and raw[pos - 1] in "\n\r")


def _line_at(raw: str, pos: int) -> str:
    if pos < 0 or pos >= len(raw):
        return ""
    end = raw.find("\n", pos)
    if end < 0:
        end = len(raw)
    return raw[pos:end].strip()


def _is_section_title(line: str) -> bool:
    b = str(line or "").strip()
    if not b or len(b) > 48:
        return False
    for st in _SECTION_STOPS:
        if b.startswith(st):
            return True
    if re.search(r"（至多\d+条|不超过\d+条", b) and len(b) < 40:
        return True
    return False


def _is_table_header_line(line: str) -> bool:
    return str(line or "").strip().rstrip("：:") in _TABLE_HEADER_LINES


def _next_section_title(raw: str, from_pos: int) -> int:
    """从 from_pos 起第一个行首栏目标题；没有则 -1。"""
    i = max(0, from_pos)
    n = len(raw)
    while i < n:
        if not _is_line_start(raw, i):
            nl = raw.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if _is_section_title(_line_at(raw, i)):
            return i
        nl = raw.find("\n", i)
        i = n if nl < 0 else nl + 1
    return -1


def _next_table_pair(raw: str, from_pos: int) -> int:
    """连续两行表头（序号+起止时间等）的起点；没有则 -1。"""
    i = max(0, from_pos)
    n = len(raw)
    while i < n:
        if not _is_line_start(raw, i):
            nl = raw.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        line1 = _line_at(raw, i)
        nl = raw.find("\n", i)
        if nl >= 0 and _is_table_header_line(line1) and _is_table_header_line(_line_at(raw, nl + 1)):
            return i
        i = n if nl < 0 else nl + 1
    return -1


def _section_cut_from(raw: str, from_pos: int) -> int:
    """下一栏目或（正文句号之后的）项目表头。"""
    title = _next_section_title(raw, from_pos)
    table = _next_table_pair(raw, from_pos)
    cuts = [x for x in (title, table) if x >= 0]
    if not cuts:
        return -1
    cut = min(cuts)
    if table == cut and "。" not in raw[max(0, from_pos):cut]:
        # 本身就是项目表（标题下直接是序号/起止时间），不要把表体裁掉
        if title < 0 or title > cut:
            return title
    return cut


def _first_inner_section_cut(text: str) -> int:
    """跳过首行后，正文里下一个栏目/表头的下标；没有则 -1。"""
    raw = str(text or "")
    if not raw:
        return -1
    nl = raw.find("\n")
    start = (nl + 1) if nl >= 0 else 0
    cut = _section_cut_from(raw, start)
    return cut if 0 < cut < len(raw) else -1


def _clip_text_to_inner_fields(text: str) -> str:
    """专长句不得拖进下一格（是否属于领域 / 研究类型 / 勾选行）。本格标题开头的 find 不裁。"""
    raw = str(text or "")
    if not raw.strip():
        return raw
    head = raw.lstrip()
    best = -1
    for stop in _INNER_FIELD_STOPS:
        if head.startswith(stop):
            continue
        j = raw.find("\n" + stop)
        if j < 0:
            j = raw.find(stop)
            if j <= 0:
                continue
            prev = raw[max(0, j - 12):j]
            if "\n" not in prev and "。" not in prev and "；" not in prev:
                continue
        if j > 0 and (best < 0 or j < best):
            best = j
    skip_box = (
        head.startswith("是否属于") or head.startswith("主要研究类型")
        or head.startswith("□") or head.startswith("■")
    )
    m = re.search(r"\n[□■☑☒]", raw)
    if (not skip_box) and m and m.start() > 0 and (best < 0 or m.start() < best):
        best = m.start()
    if best > 0 and raw[:best].strip():
        return raw[:best].rstrip("；;，,\n ")
    return raw


def _clip_text_to_section(text: str) -> str:
    raw = str(text or "")
    cut = _first_inner_section_cut(raw)
    if cut > 0:
        raw = raw[:cut].rstrip()
    return _clip_text_to_inner_fields(raw)


def _clip_edit_to_section(item: dict) -> dict:
    out = dict(item)
    for key in ("find", "replace", "opinionGemini"):
        val = out.get(key)
        if val:
            out[key] = _clip_text_to_section(str(val))
    return out


def clip_edits_to_section_span(edits: list) -> tuple[list, int]:
    """定位/改写不得带上下一栏目或项目表。模型判断改哪一段；这里只裁结构边界。"""
    out = []
    n = 0
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        item = _clip_edit_to_section(e)
        if str(item.get("find") or "") != str(e.get("find") or ""):
            n += 1
        out.append(item)
    return out, n


_REL_PAIR_MARKS = (
    ("核心成果", "创新成果"),
    ("研究方向及成果概述", "创新成果"),
    ("研究方向概述", "创新成果"),
    ("成果概述", "创新成果"),
)
_ITEM_HEAD_RE = re.compile(
    r"(?:成果\s*[1-5一二三四五][：:.．、 ]|[（(][一二三四五1-5][)）])"
)


def _slice_from_mark(window: str, mark: str, stops: tuple) -> str:
    i = window.find(mark)
    if i < 0:
        return ""
    rest = window[i:]
    cut = len(rest)
    for st in stops:
        if not st or st == mark:
            continue
        j = rest.find("\n" + st)
        if j < 0:
            j = rest.find(st, max(len(mark), 1))
            if j > 0 and "\n" not in rest[:j] and rest[j - 1] not in "\n。；":
                continue
        if 0 < j < cut:
            cut = j
    return rest[:cut].rstrip()


def related_peer_snippets(app_text: str, find: str) -> list[str]:
    """与 find 同栏、语义联动的前后段（核心/创新、概述后的分条）。不含工作经历①②，不含下一格。"""
    raw = str(app_text or "")
    find = str(find or "")
    if not raw.strip() or len(compact(find)) < 8:
        return []
    if "①职务职责" in find or "②贡献" in find:
        return []
    spans = compact_spans(raw, find)
    if not spans:
        pos = raw.find(find.strip()[:24]) if find.strip() else -1
        if pos < 0:
            return []
        spans = [(pos, pos + min(len(find), 24))]
    s, e = spans[0]
    fa, fb = _field_window(raw, s, e)
    window = raw[fa:fb]
    if len(window) < 12:
        return []
    stops = _FIELD_STOPS + _INNER_FIELD_STOPS + _SECTION_STOPS + tuple(
        x for pair in _REL_PAIR_MARKS for x in pair
    )
    out: list[str] = []
    seen: set[str] = set()
    cf = compact(find)

    def _add(body: str):
        body = _clip_text_to_section(str(body or "").strip())
        k = compact(body)
        if len(k) < 8 or k in seen or k == cf or cf in k or k in cf:
            return
        if len(k) > 800:
            return
        seen.add(k)
        out.append(body)

    for a, b in _REL_PAIR_MARKS:
        body_a = _slice_from_mark(window, a, stops)
        body_b = _slice_from_mark(window, b, stops)
        if not body_a or not body_b:
            continue
        ca, cb = compact(body_a), compact(body_b)
        if cf in ca or ca in cf:
            _add(body_b)
        elif cf in cb or cb in cf:
            _add(body_a)
    if not _ITEM_HEAD_RE.match(find.strip()):
        after = raw[e:fb]
        pos = 0
        n_item = 0
        while n_item < 4:
            m = _ITEM_HEAD_RE.search(after, pos)
            if not m or m.start() > 400:
                break
            start = e + m.start()
            rest = raw[start:fb]
            m2 = _ITEM_HEAD_RE.search(rest, 1)
            end = start + (m2.start() if m2 else len(rest))
            _add(raw[start:end])
            pos = m.end()
            n_item += 1
    return out


def _field_window(raw: str, s: int, e: int) -> tuple[int, int]:
    """当前栏目标起止：扩句不得越过上一个/下一个栏目名。"""
    start = 0
    for stop in _FIELD_STOPS:
        j = raw.rfind(stop, 0, min(len(raw), s + max(len(stop), 1)))
        if 0 <= j <= s and j >= start:
            start = j
    end = len(raw)
    search_from = max(e, start + 1)
    for stop in _FIELD_STOPS:
        if raw.startswith(stop, start) and start == s:
            search_from = max(search_from, start + len(stop))
            break
    for stop in _FIELD_STOPS:
        j = raw.find(stop, search_from)
        if 0 <= j < end:
            end = j
    return start, end


def _clip_unrelated_fields(raw: str, a: int, b: int, s: int, e: int) -> tuple[int, int]:
    fa, fb = _field_window(raw, s, e)
    a = max(a, fa)
    b = min(b, fb)
    sec = _section_cut_from(raw, s + 1)
    if 0 <= sec < b:
        b = sec
    if a > s:
        a = s
    if b < e:
        if 0 <= sec < e:
            b = min(b, sec)
        else:
            b = e
    return a, b


def _at_span_stop(raw: str, pos: int) -> bool:
    if pos <= 0 or pos >= len(raw):
        return True
    if pos >= 2 and raw[pos - 2:pos] == "\n\n":
        return True
    if _is_line_start(raw, pos) and (
        _is_section_title(_line_at(raw, pos)) or _next_table_pair(raw, pos) == pos
    ):
        return True
    return False


def _sentence_bounds(raw: str, start: int, end: int, max_len: int, *, complete: bool = False) -> tuple[int, int]:
    """扩到当前句的句号。complete=True 时不因 320 字把长句截断，但仍停在下一栏目。"""
    marks = "。！？；"
    hard = 900 if complete else max_len
    a = start
    while a > 0 and raw[a - 1] not in marks and (end - a) < hard:
        if _at_span_stop(raw, a):
            break
        a -= 1
    while a < start and raw[a] in " \t\r\n":
        a += 1
    b = end
    while b < len(raw) and raw[b] not in marks and (b - a) < hard:
        if raw[b:b + 2] == "\n\n":
            break
        if _at_span_stop(raw, b):
            break
        b += 1
    if b < len(raw) and raw[b] in marks:
        b += 1
    return a, b


def snippet_sentence(text: str, start: int, end: int, max_len: int = 160) -> str:
    """从命中处扩到句界，避免半词截断。换行不断句（申报书常折行）。"""
    raw = str(text or "")
    if not raw or start < 0 or end > len(raw) or start >= end:
        return ""
    a, b = _sentence_bounds(raw, start, end, max_len)
    a, b = _clip_unrelated_fields(raw, a, b, start, end)
    snip = raw[a:b].strip()
    if len(compact(snip)) < 8:
        return snippet_around(raw, start, end)
    return snip


_HEAD_ONLY_FIND = re.compile(
    r"^[（(]?\s*[一二三四五六七八九十0-9]{1,3}\s*[)）、.．]\s*\S{1,24}$"
)


def expand_truncated_find_edits(edits: list, app_text: str, max_len: int = 320) -> tuple[list, int]:
    """半截定位扩成完整句。同段可带少量上下文；下一栏目/整表视为过多，裁掉。"""
    raw = str(app_text or "")
    out = []
    n = 0
    boundary = _FIELD_STOPS + _SECTION_STOPS
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        item = _clip_edit_to_section(dict(e))
        find = str(item.get("find") or "")
        rep = str(item.get("replace") or "")
        if not raw or not find or len(compact(find)) < 6:
            out.append(item)
            continue
        if find.count("\n") >= 4 and "。" not in find:
            out.append(item)
            continue
        if _HEAD_ONLY_FIND.match(find.strip()) and "。" not in find:
            out.append(item)
            continue
        spans = compact_spans(raw, find)
        if not spans:
            pos = raw.find(find)
            if pos < 0:
                out.append(item)
                continue
            spans = [(pos, pos + len(find))]
        s, epos = spans[0]
        a, b = _sentence_bounds(raw, s, epos, max_len, complete=True)
        a, b = _clip_unrelated_fields(raw, a, b, s, epos)
        new_find = raw[a:b]
        if not new_find.strip() or compact(new_find) == compact(find):
            out.append(_clip_edit_to_section(item))
            continue
        pre, suf = raw[a:s], raw[epos:b]
        fa, _fb = _field_window(raw, s, epos)
        for st in boundary:
            if st not in pre or st in find:
                continue
            # 当前栏目标题在句首保留；其它栏目名出现在前缀则缩回
            if raw.startswith(st, fa) and pre.strip().startswith(st):
                continue
            a = s
            pre = ""
            new_find = raw[a:b]
            break
        if any(st in suf and st not in find for st in boundary):
            b = epos
            suf = ""
            new_find = raw[a:b]
        item["find"] = new_find
        if item.get("manualFill") and compact(rep) == compact(find):
            item["replace"] = new_find
        elif not str(rep).strip():
            item["replace"] = ""
        else:
            item["replace"] = pre + rep + suf
        n += 1
        out.append(_clip_edit_to_section(item))
    return out, n


def snippet_around(text: str, start: int, end: int, radius: int = 40) -> str:
    raw = str(text or "")
    a = max(0, start - radius)
    b = min(len(raw), end + radius)
    nl = raw.rfind("\n", a, start)
    if nl >= a:
        a = nl + 1
    nl2 = raw.find("\n", end, b)
    if nl2 >= 0:
        b = nl2
    snip = raw[a:b].strip()
    if len(compact(snip)) < 8:
        snip = raw[max(0, start - 24): min(len(raw), end + 24)].strip()
    return snip


def replace_span(text: str, old: str, new: str) -> str:
    raw = str(text or "")
    if old and old in raw:
        return raw.replace(old, str(new or ""), 1)
    spans = compact_spans(raw, old)
    if not spans:
        return raw
    s, e = spans[0]
    return raw[:s] + str(new or "") + raw[e:]


def _name_like(s: str) -> bool:
    t = str(s or "").strip()
    if not t or t in _NAME_SKIP:
        return False
    if len(t) < 4 or len(t) > 24:
        return False
    if not _NAME_LIKE_OK.search(t):
        return False
    if re.fullmatch(r"[\u4e00-\u9fff]{1,3}", t):
        return False
    if _NAME_CLAUSE_JUNK.search(t):
        return False
    # CFRTPC / COLED 这类单段全大写缩写不是单位名；「INK AI」带空格仍算品牌。
    if _SINGLE_ACRONYM.fullmatch(compact(t)) and not re.search(r"[\s\u4e00-\u9fff]", t):
        return False
    # 「低介电LCP薄膜」是材料表述，不是单位/专业名。
    if re.search(r"[A-Z]{3,}", t) and re.search(r"[\u4e00-\u9fff]", t) and not re.search(
        r"有限公司|大学|学院|专业", t
    ):
        return False
    return True


def _is_rename_pair(old: str, new: str, find: str, replace: str) -> bool:
    """真改名才扩散：新写法不能本来就在原文里（改写对齐会把 CFRTPC 对上「复合材料」）。"""
    if not _name_like(old) or not str(new or "").strip():
        return False
    if compact(old) == compact(new):
        return False
    if compact(new) in compact(find) and compact(new) not in compact(old):
        return False
    return True


def name_like_pairs(find: str, replace: str) -> list[tuple[str, str]]:
    a, b = str(find or ""), str(replace or "")
    if not a or not b or compact(a) == compact(b):
        return []
    out = []
    seen = set()
    sm = SequenceMatcher(a=a, b=b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        old, new = a[i1:i2].strip(), b[j1:j2].strip()
        if not _is_rename_pair(old, new, a, b):
            continue
        key = (compact(old), compact(new))
        if key not in seen:
            seen.add(key)
            out.append((old, new))
    return out


def _covered_compacts(edits: list) -> list[str]:
    keys = []
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        k = compact(e.get("find"))
        if k:
            keys.append(k)
    return keys


def _span_covered(snip: str, covered: list[str]) -> bool:
    c = compact(snip)
    if not c:
        return True
    for k in covered:
        if c in k or k in c:
            return True
    return False


def expand_same_token_edits(edits: list, app_text: str, max_extra: int = 8) -> tuple[list, int]:
    """已有 find/replace 改了名称/专业后，把正文里尚未覆盖的同一用词再各出一行。"""
    raw = str(app_text or "")
    if not raw:
        return list(edits or []), 0
    out = [dict(e) for e in (edits or []) if isinstance(e, dict)]
    extra_n = 0
    covered = _covered_compacts(out)
    for src in list(out):
        if extra_n >= max_extra:
            break
        if is_merge_dup_opinion(clause_blob(src)):
            continue
        pairs = name_like_pairs(str(src.get("find") or ""), str(src.get("replace") or ""))
        if not pairs:
            continue
        cid = str(src.get("clauseId") or "")
        for old, new in pairs:
            if extra_n >= max_extra:
                break
            for s, e in compact_spans(raw, old):
                if extra_n >= max_extra:
                    break
                snip = snippet_sentence(raw, s, e) or snippet_around(raw, s, e)
                if _IDENTITY_WIN.search(snip):
                    continue
                if _span_covered(snip, covered):
                    continue
                if not find_in_app_text(raw, snip):
                    continue
                repl = replace_span(snip, old, new)
                if compact(repl) == compact(snip):
                    continue
                item = dict(src)
                item["find"] = snip
                item["replace"] = repl
                item["_k"] = norm_find(snip)
                item["_linkExtra"] = True
                # 本行改法，禁止把父行综述复制到每一处。
                item["opinionGemini"] = repl
                out.append(item)
                covered.append(compact(snip))
                extra_n += 1
                _ = cid
    return out, extra_n


def expand_multi_location_clauses(clauses: list, hj: bool = False) -> list:
    """全文梳理 / 切合度：把同一 sourceId 复制到可能出现该表述的其它章。"""
    out = list(clauses or [])
    used = {str(c.get("cid") or "") for c in out}
    have = {}
    for c in out:
        have.setdefault(str(c.get("sourceId") or c.get("cid") or ""), set()).add(str(c.get("section") or ""))
    extras = []
    for c in clauses or []:
        blob = clause_blob(c)
        sid = str(c.get("sourceId") or c.get("cid") or "")
        got = have.setdefault(sid, set())
        want = []
        if is_major_fix_opinion(blob):
            want.extend(HJ_MAJOR_SECS if hj else QM_MAJOR_SECS)
        if is_fit_opinion(blob):
            want.extend(HJ_FIT_SECS if hj else QM_FIT_SECS)
        parent = str(c.get("cid") or sid)
        for sec in want:
            if sec in got:
                continue
            cid = unique_cid(parent + "L", used)
            extras.append({
                "cid": cid,
                "sourceId": c.get("sourceId") or sid,
                "section": sec,
                "clause": c.get("clause") or "",
                "opinion": c.get("opinion") or "",
                "opName": c.get("opName") or "",
                "_linkParent": parent,
            })
            got.add(sec)
    return out + extras


def attach_clause_meta(item: dict, src: dict | None) -> dict:
    """计划行挂回原条款：fan-out 副本的编号仍用父条款。"""
    from .runner import clause_display
    parent_id = str((src or {}).get("_linkParent") or "").strip()
    cid = parent_id or str((src or {}).get("cid") or "") or str(item.get("clauseId") or "")
    item["clauseId"] = cid
    item["clause"] = clause_display(src, str(item.get("clause") or ""))
    item["opinion"] = ((src or {}).get("opinion") if src else "") or item.get("opinion") or item.get("clause") or ""
    item["opName"] = ((src or {}).get("opName") if src else "") or item.get("opName") or ""
    return item


def should_run_link_pass(clauses: list, leftovers: list) -> bool:
    if any(is_link_opinion(clause_blob(c)) for c in (clauses or [])):
        return True
    blob = "\n".join(str(x) for x in (leftovers or []))
    return bool(_DEFER_LO.search(blob) or "【意见未覆盖】" in blob)


def prune_deferred_leftovers(leftovers: list, edits: list) -> list:
    """已产出编辑的条款，去掉「交其它章处理 / 意见未覆盖」类遗留。"""
    hit = set()
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        sid = norm_sid(e.get("clauseId"))
        if sid:
            hit.add(sid)
    out = []
    for lv in leftovers or []:
        s = str(lv or "")
        m = re.search(r"【意见未覆盖】(S\d+[A-Z]*)", s)
        if m and norm_sid(m.group(1)) in hit:
            continue
        m2 = re.search(r"针对\s*\[?(S\d+[A-Z]*)\]?", s)
        if m2 and norm_sid(m2.group(1)) in hit and _DEFER_LO.search(s):
            continue
        out.append(lv)
    return out


def _allowed_ids(clauses: list) -> set[str]:
    ids = set()
    for c in clauses or []:
        for k in (c.get("cid"), c.get("sourceId"), c.get("_linkParent")):
            n = norm_sid(k)
            if n:
                ids.add(n)
    return ids


def absorb_link_edits(
    edits: list,
    plan: dict | None,
    clauses: list,
    app_text: str,
    app_no: str = "",
    fam_field: str = "",
    max_n: int = 40,
) -> tuple[list, int]:
    """合并全文一致性扫描产出的额外 edit；find 必须能在申报书正文命中。"""
    by = {}
    for c in clauses or []:
        by[norm_sid(c.get("cid"))] = c
        sid = norm_sid(c.get("sourceId"))
        if sid and sid not in by:
            by[sid] = c
    allowed = _allowed_ids(clauses)
    out = list(edits or [])
    seen = {norm_find(e.get("find")) for e in out if isinstance(e, dict)}
    n = 0
    for e2 in (plan.get("edits") if isinstance(plan, dict) else None) or []:
        if n >= max_n:
            break
        if not isinstance(e2, dict) or not str(e2.get("find") or "").strip():
            continue
        find = str(e2.get("find") or "").strip()
        repl = str(e2.get("replace") or "").strip()
        if not repl or compact(find) == compact(repl):
            continue
        if len(find) > 2000 or len(repl) > 8000:
            continue
        if not find_in_app_text(app_text, find):
            continue
        k = norm_find(find)
        if not k or k in seen:
            continue
        cid = norm_sid(e2.get("clauseId"))
        src = by.get(cid)
        if cid and cid not in allowed and src is None:
            continue
        if src:
            opb = clause_blob(src)
            if re.search(r"所属前沿领域|脑科学", find) and not re.search(r"脑科学|前沿领域", opb):
                continue
            if re.search(r"生物医药|所属技术领域", find) and not re.search(r"生物医药|技术领域", opb):
                continue
            if re.search(r"①重要履历|技术创业家", find) and not re.search(
                r"叙述混乱|技术创业家|履历|不通顺", opb
            ):
                continue
        if src and is_merge_dup_opinion(clause_blob(src)):
            cf = compact(find)
            if len(cf) < 40:
                continue
            if not _MERGE_FIND_OK.search(find) and len(cf) < 80:
                continue
        item = dict(e2)
        item["_k"] = k
        item["_linkExtra"] = True
        item["appNo"] = app_no
        if src:
            attach_clause_meta(item, src)
            item["section"] = item.get("section") or src.get("section") or ""
        else:
            item["clauseId"] = str(e2.get("clauseId") or "")
        if fam_field:
            item[fam_field] = str(item.get("replace") or "")
        out.append(item)
        seen.add(k)
        n += 1
    return out, n


def build_link_messages(clauses: list, edits: list, leftovers: list, app_text: str) -> list:
    tpl = (ROOT_DIR / "LINK_PLAN_TEMPLATE.md").read_text(encoding="utf-8")
    lines = []
    by_sid = {}
    for c in clauses or []:
        sid = norm_sid(c.get("sourceId") or c.get("cid"))
        by_sid.setdefault(sid, c)
    grouped = {}
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        sid = norm_sid(e.get("clauseId"))
        grouped.setdefault(sid, []).append(e)
    for sid, c in by_sid.items():
        if not (is_link_opinion(clause_blob(c)) or grouped.get(sid)):
            continue
        lines.append("[" + str(c.get("cid") or sid) + "] " + str(c.get("clause") or ""))
        op = str(c.get("opinion") or "").strip()
        if op:
            lines.append("原文：" + op[:800])
        for i, e in enumerate(grouped.get(sid) or [], 1):
            lines.append(
                "已有定位%d find：%s"
                % (i, re.sub(r"\s+", " ", str(e.get("find") or ""))[:220])
            )
            lines.append(
                "已有定位%d replace：%s"
                % (i, re.sub(r"\s+", " ", str(e.get("replace") or ""))[:220])
            )
        lines.append("")
    lo = []
    for x in leftovers or []:
        s = str(x or "")
        if _DEFER_LO.search(s) or "【意见未覆盖】" in s or "全文" in s or "化学" in s:
            lo.append(s[:300])
    body = tpl.replace("{{CLAUSES}}", "\n".join(lines) or "（无）")
    body = body.replace("{{LEFTOVERS}}", "\n".join(lo) or "（无）")
    body = body.replace("{{APP_TEXT}}", str(app_text or "")[:60000])
    return [{"role": "user", "content": body}]
