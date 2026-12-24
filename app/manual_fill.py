"""未知信息意见：定位申报书原文，生成人工复核行（修改后预填原文供改写）。"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

from .hj_form import remap_qm_section, is_hj_app, remap_hj_section
from .opinion_sanitize import (
    is_identity_meta_text, extract_before_after, first_changed_span,
    is_before_body_fragment, is_form_instruction_text, is_affirmation_only_opinion,
)

_ANCHOR_RE = re.compile(r"标注原文[：:]\s*(.+?)(?:\n|$)", re.M)
_CID_RE = re.compile(r"(?:\[|【|针对\s*)?(S\d+)(?:\]|】)?", re.I)

_UNKNOWN_LO = re.compile(
    r"人才库未|未提供|禁止臆造|待核实|缺少真实|无法安全|无对应数据|库内无|"
    r"未查人才|需提供.*佐证|待核对|无法确定|不要臆造|未检索到|无依据.*补充|"
    r"无依据学历|需人工|核实后补|待补录|无法在正文完成|"
    r"缺少|缺失",
    re.I,
)

_UNKNOWN_OP = re.compile(
    r"是否.*(?:一致|累计)|资助金额|经济效益|科研启动经费|"
    r"贴合实际|务实|佐证|核对.*对应|职称.*对应|聘书|立项金额|累计.*吗|"
    r"缺少|缺失",
    re.I,
)
_SKIP_MANUAL_OP = re.compile(
    r"是不是.*首创|是否.*首创|首创.*[？?]|"
    r"具体产品|应用推广|产品信息|依托哪些公司转化|转化等信息",
    re.I,
)
_REWRITE_FROM_BOOK = re.compile(
    r"具体产品|应用推广|产品信息|依托哪些公司转化|转化等信息|产品名称",
    re.I,
)

_SECTION_MARKERS = (
    ("工作计划", ("六、工作计划及个人承诺", "工作目标及可行性论证", "拟解决的关键技术", "可行性论证分析")),
    ("用人单位", ("七、用人单位情况及承诺", "拟提供申报人支持条件", "企业基本情况", "申报人推荐理由")),
    ("基本信息", ("申报人基本情况", "引进企业基本情况", "一、申报人", "相当于国内职务情况")),
    ("论文", ("代表性论文", "三、代表性论文", "奖励表彰", "五、代表性")),
    ("项目", ("工作成果及业绩", "四、工作成果", "科研项目", "成果转化情况")),
    ("教育", ("教育经历", "主要学历", "二、主要学历")),
    ("工作", ("工作经历", "职务职责", "三、工作经历")),
)

_QM_SLICE_BOUNDS = (
    ("基本信息", ("一、申报人", "二、引进企业")),
    ("教育", ("二、主要学历", "三、工作经历")),
    ("工作", ("三、工作经历", "四、工作成果")),
    ("项目", ("四、工作成果及业绩", "五、代表性")),
    ("论文", ("五、代表性", "六、工作计划")),
    ("工作计划", ("六、工作计划", "七、用人单位")),
    ("用人单位", ("七、用人单位", "\x00")),
)

_FIELD_LABELS = frozenset({
    "项目成果", "简述个人贡献", "副教授", "助理教授", "WorDepth:", "项目来源", "研发投入",
})
_PRE_RETURN_TITLE = re.compile(r"回国前职务|回国（来华）前职务|回国\(来华\)前职务")
_EQ_DOMESTIC = re.compile(r"相当于国内职务|相当于国内职称")
_PRE_RETURN_LABELS = (
    "回国(来华)前职务",
    "回国（来华）前职务",
    "回国前职务",
)
_PRE_RETURN_STOPS = ("相当于国内职务情况", "相当于国内职称", "引进职务")
# 职务栏值区到此为止；不得把「用人单位名称」等下一栏拼进 find
_PRE_RETURN_VALUE_STOPS = (
    "用人单位名称",
    "引进职务",
    "相当于国内职务情况",
    "相当于国内职称",
    "是否已全职回国",
    "回国（来华）时间",
    "回国(来华)时间",
)


_CIRCLED_HEAD_LINE = re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩][\u4e00-\u9fff]{2,12}$")


def change_needle(opinion: str) -> str:
    """「修改前」里真正改动的那一句；跳过 ①重要履历 这类栏目标题。"""
    before, after = extract_before_after(opinion)
    if not before:
        return ""
    blob = before
    if after:
        b, _a = first_changed_span(before, after)
        if b:
            blob = b
    lines = [ln.strip() for ln in str(blob).splitlines() if ln.strip()]
    while lines and _CIRCLED_HEAD_LINE.match(lines[0]):
        lines.pop(0)
    if not lines:
        raw = str(blob).strip()
        return raw.splitlines()[0].strip() if raw else ""
    text = lines[0]
    return text[:80] if len(_norm(text)) > 80 else text


def extract_anchor(opinion: str) -> str:
    m = _ANCHOR_RE.search(str(opinion or ""))
    if m:
        return m.group(1).strip()
    needle = change_needle(opinion)
    if needle:
        return needle
    before, after = extract_before_after(opinion)
    if not before:
        return ""
    if after:
        b, _a = first_changed_span(before, after)
        if b:
            before = b
    needle = str(before).strip()
    if not needle:
        return ""
    if len(_norm(needle)) <= 80:
        return needle.splitlines()[0].strip() if "\n" in needle and len(needle) > 80 else needle
    return needle.splitlines()[0].strip()[:80]


def extract_cid(text: str) -> str:
    m = _CID_RE.search(str(text or ""))
    if not m:
        return ""
    n = m.group(1).upper()
    return "S" + str(int(n[1:])) if n.startswith("S") else n


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _anchor_pat(anchor: str) -> re.Pattern | None:
    parts = [p for p in re.split(r"\s+", anchor.strip()) if p]
    if not parts:
        return None
    body = r"\s*".join(re.escape(p) for p in parts)
    return re.compile(body, re.I)


def _slice_section(app_text: str, section: str) -> str:
    sec = str(section or "").strip()
    for name, (start, end) in _QM_SLICE_BOUNDS:
        if name != sec:
            continue
        s = app_text.find(start)
        if s < 0:
            continue
        e = len(app_text) if end == "\x00" else app_text.find(end, s + 1)
        if e < 0:
            e = len(app_text)
        return app_text[s:e]
    return app_text


def _hint_at(app_text: str, pos: int) -> str:
    before = app_text[: max(0, pos)]
    best_sec, best_key, best_i = "", "", -1
    for sec, keys in _SECTION_MARKERS:
        for k in keys:
            i = before.rfind(k)
            if i > best_i:
                best_i, best_sec, best_key = i, sec, k
    if best_i >= 0 and pos - best_i < 12000:
        line_start = before.rfind("\n", max(0, pos - 300), pos) + 1
        line_end = app_text.find("\n", pos)
        if line_end < 0:
            line_end = min(len(app_text), pos + 120)
        line = app_text[line_start:line_end].strip()
        if line:
            return best_sec + " · " + best_key + " · " + line[:72]
        return best_sec + " · " + best_key
    return "申报书正文"


def _expand_snippet(app_text: str, start: int, length: int, max_len: int = 80) -> str:
    snippet = app_text[start: start + length]
    if len(snippet) <= max_len:
        return snippet
    extra = max_len - length
    left = extra // 2
    s = max(0, start - left)
    e = min(len(app_text), start + length + (extra - left))
    out = app_text[s:e]
    if s > 0:
        out = "…" + out
    if e < len(app_text):
        out = out + "…"
    return out


def _expand_short_context(app_text: str, pos: int, anchor: str, max_len: int) -> str:
    line_start = app_text.rfind("\n", 0, pos) + 1
    line_end = app_text.find("\n", pos)
    if line_end < 0:
        line_end = len(app_text)
    prev_start = app_text.rfind("\n", 0, max(0, line_start - 1)) + 1
    prev_line = app_text[prev_start:line_start].strip()
    cur_line = app_text[line_start:line_end].strip()
    if prev_line and len(prev_line) < 48 and not prev_line.endswith("。"):
        snippet = prev_line + "\n" + cur_line
    else:
        snippet = cur_line or anchor
    if len(snippet) > max_len:
        snippet = snippet[:max_len]
    return snippet


def pre_return_title_span(app_text: str) -> tuple[int, int]:
    """回国(来华)前职务栏：从栏目标题到「相当于国内职务情况」之前。"""
    raw = str(app_text or "")
    best = (-1, -1)
    for key in _PRE_RETURN_LABELS:
        start = 0
        while True:
            i = raw.find(key, start)
            if i < 0:
                break
            head = raw[max(0, i - 40): i]
            if "填写" in head or "须知" in head:
                start = i + len(key)
                continue
            end = len(raw)
            for stop in _PRE_RETURN_STOPS:
                j = raw.find(stop, i + len(key))
                if 0 <= j < end:
                    end = j
            if end - i > 4:
                best = (i, end)
                break
            start = i + len(key)
        if best[0] >= 0:
            break
    return best


def _pre_return_title_kind(opinion: str) -> str:
    op = str(opinion or "")
    if re.search(r"回国前职务英文|职务英文|英文职务", op):
        return "en"
    if re.search(r"回国前职务中文|职务中文|中文职务", op):
        return "zh"
    if re.search(r"[A-Za-z]{6,}", op) and not re.search(r"[\u4e00-\u9fff]{2,}", re.sub(r"【.*?】|修改前|修改后", "", op)):
        return "en"
    return "all"


def year_template_field(opinion: str) -> str:
    """年转模板【栏目】：决定改哪一块原文，不因「修改前」用词相同就并到同一句。"""
    op = str(opinion or "")
    if re.search(r"工作证明", op) and not re.search(r"【(?:申报类型|回国前职务|申报人基本情况)", op):
        return ""
    if re.search(r"【\s*申报类型\s*】", op) or (
        re.search(r"申报类型", op) and re.search(r"修改前", op)
    ):
        return "app_type"
    if re.search(r"【\s*申报人基本情况\s*】|申报人基本情况", op):
        return "resume"
    if re.search(r"回国前职务英文|职务英文|英文职务", op):
        return "pre_en"
    if re.search(r"回国前职务中文|职务中文|中文职务", op):
        return "pre_zh"
    if re.search(r"回国前职务", op):
        return "pre_zh"
    if re.search(r"重要履历|重要经历", op) and re.search(r"修改前", op):
        return "resume"
    return ""


_RESUME_HEADS = ("①重要履历", "①重要经历", "重要履历", "重要经历")
_RESUME_STOPS = (
    "②主要技术能力", "②主要专业能力", "③标志性成果",
    "引进企业基本情况", "二、主要学历", "三、工作经历",
)
_PROFILE_STOPS = (
    "引进企业基本情况", "二、主要学历", "二、引进企业",
    "三、工作经历", "四、工作成果",
    "工作成果及业绩", "代表性论文",
)


def _resume_spans(raw: str) -> list[tuple[int, int, str]]:
    """申报书里可能出现多段①重要履历，全部切出（含 needle 的那段优先）。"""
    found: list[tuple[int, str]] = []
    for key in _RESUME_HEADS:
        start = 0
        while True:
            i = raw.find(key, start)
            if i < 0:
                break
            if any(s <= i < s + len(m) for s, m in found):
                start = i + 1
                continue
            found.append((i, key))
            start = i + len(key)
    found.sort()
    out: list[tuple[int, int, str]] = []
    for n, (best, mark) in enumerate(found):
        end = found[n + 1][0] if n + 1 < len(found) else len(raw)
        base = best + max(2, len(mark))
        for stop in _RESUME_STOPS:
            j = raw.find(stop, base)
            if 0 <= j < end:
                end = j
        j2 = raw.find("②", base)
        if 0 <= j2 < end:
            end = j2
        if end - best > 4:
            out.append((best, end, mark))
    return out


def _pos_in_span(span: str, needle: str) -> int:
    pos = span.find(needle)
    if pos >= 0:
        return pos
    compact_n = _norm(needle)
    compact_s = _norm(span)
    if not (compact_n and compact_n in compact_s):
        return -1
    target_i = compact_s.find(compact_n)
    n = 0
    for k, ch in enumerate(span):
        if ch.isspace():
            continue
        if n == target_i:
            return k
        n += 1
    return 0


def locate_resume_sentence(app_text: str, needle: str, max_len: int = 180) -> tuple[str, str]:
    """在「重要履历/重要经历」段里定位含修改前原文的那一句。"""
    raw = str(app_text or "")
    needle = str(needle or "").strip()
    if not raw or not needle:
        return "", ""
    spans = _resume_spans(raw)
    if not spans:
        return "", ""
    chosen = None
    pos = -1
    for best, end, _mark in spans:
        span = raw[best:end]
        p = _pos_in_span(span, needle)
        if p < 0:
            continue
        chosen = (best, span)
        pos = p
        break
    if chosen is None:
        return "", ""
    best, span = chosen
    sent = _sentence_at(span, pos, max_len) or (span[pos: pos + max_len].strip())
    if needle not in sent and sent:
        if needle in span:
            i2 = span.find(needle)
            sent = _sentence_at(span, i2, max_len) or needle
        elif _norm(needle) and _norm(needle) in _norm(sent):
            pass
        else:
            sent = needle if needle in span else sent
    return sent[:max_len], _hint_at(raw, best + pos)


def locate_resume_narrative(app_text: str, needle: str = "", max_len: int = 800) -> tuple[str, str]:
    """①重要履历整段（到②之前），用于叙述混乱整段改写。"""
    raw = str(app_text or "")
    needle = str(needle or "").strip()
    spans = _resume_spans(raw)
    if not spans:
        return "", ""
    chosen = None
    for best, end, _mark in spans:
        span = raw[best:end].strip()
        if needle and needle not in span and not (_norm(needle) and _norm(needle) in _norm(span)):
            continue
        chosen = (best, span)
        if needle:
            break
    if chosen is None:
        return "", ""
    best, span = chosen
    return span[:max_len], _hint_at(raw, best)


def locate_profile_block(app_text: str, needle: str = "", max_len: int = 2500) -> tuple[str, str]:
    """申报人基本情况：定位申报书里的 ①重要履历 + ②技术能力 + ③标志性成果 整段。"""
    raw = str(app_text or "")
    needle = str(needle or "").strip()
    if not raw:
        return "", ""
    starts: list[int] = []
    for key in _RESUME_HEADS:
        i = 0
        while True:
            j = raw.find(key, i)
            if j < 0:
                break
            starts.append(j)
            i = j + 1
    starts = sorted(set(starts))
    candidates: list[tuple[int, int, str]] = []
    for s in starts:
        end = len(raw)
        for stop in _PROFILE_STOPS:
            k = raw.find(stop, s + 4)
            if 0 <= k < end:
                end = k
        block = raw[s:end].strip()
        if len(block) < 8:
            continue
        score = 0
        if re.search(r"主要技术能力|主要专业能力", block):
            score += 2
        if "标志性成果" in block:
            score += 2
        if needle and (needle in block or (_norm(needle) and _norm(needle) in _norm(block))):
            score += 5
        candidates.append((score, s, block))
    if not candidates:
        return "", ""
    candidates.sort(key=lambda x: (-x[0], x[1]))
    score, pos, block = candidates[0]
    if needle and score < 5:
        return "", ""
    return block[:max_len], _hint_at(raw, pos)


def expand_profile_block_edits(edits: list, app_text: str = "") -> tuple[list, list[str]]:
    """把申报人基本情况从单句扩成 ①②③ 整段，替换仍只改意见里真正变动的词。
    切合/过渡类禁止把未改的①②粘回去，否则会盖掉其它实例已改的履历/能力。"""
    issues: list[str] = []
    out = []
    for i, e in enumerate(edits or [], 1):
        if not isinstance(e, dict):
            continue
        ne = dict(e)
        blob = str(ne.get("opinion") or "") + str(ne.get("clause") or "")
        if year_template_field(blob) != "resume":
            out.append(ne)
            continue
        if is_fit_transition_opinion(blob):
            out.append(ne)
            continue
        find = str(ne.get("find") or "")
        if re.search(r"主要技术能力|主要专业能力", find) and re.search(r"重要履历|重要经历", find):
            out.append(ne)
            continue
        before, after = extract_before_after(str(ne.get("opinion") or ""))
        needle = change_needle(str(ne.get("opinion") or "")) or (before.splitlines()[0].strip() if before else "")
        if not needle:
            needle = find[:40]
        block, hint = locate_profile_block(app_text, needle)
        if not block:
            out.append(ne)
            continue
        if _norm(block) == _norm(find):
            out.append(ne)
            continue
        old_rep = str(ne.get("replace") or "")
        if find and find in block and old_rep and _norm(find) != _norm(old_rep):
            ne["find"] = block
            ne["replace"] = block.replace(find, old_rep, 1)
        else:
            b, a = first_changed_span(before, after) if before and after else ("", "")
            new = (a or after).splitlines()[0].strip() if (a or after) else old_rep
            swapped = apply_span_replace(block, needle, new) if new else block
            if _norm(swapped) == _norm(block) and b and a:
                swapped = apply_span_replace(block, b, a)
            if _norm(swapped) == _norm(block):
                out.append(ne)
                continue
            ne["find"] = block
            ne["replace"] = swapped
        if hint and not ne.get("locationHint"):
            ne["locationHint"] = hint
        issues.append("【基本情况定位】第 %d 条已扩到①②③整段，不再只用改动的那一句" % i)
        out.append(ne)
    return out, issues


_PROFILE_MARK_RE = (
    ("①", re.compile(r"①(?:重要履历|重要经历)")),
    ("②", re.compile(r"②(?:主要技术能力|主要专业能力)")),
    ("③", re.compile(r"③标志性成果")),
)
_FIT_RESUME_HINT = re.compile(
    r"基本情况|重要履历|重要经历|人才技术经历|主要技术能力|标志性成果"
)
_COSMETIC_ABS = 8
_COSMETIC_RATIO = 0.08
_PROFILE_LABEL = {"①": "①重要履历", "②": "②主要技术能力", "③": "③标志性成果"}


def is_fit_transition_opinion(text: str) -> bool:
    """切合/过渡/脱节/主业不符。不写死专业词。"""
    from .plan_link import is_fit_opinion
    return is_fit_opinion(text)


def profile_item_parts(text: str) -> dict[str, str]:
    raw = str(text or "")
    hits = []
    for k, pat in _PROFILE_MARK_RE:
        m = pat.search(raw)
        if m:
            hits.append((k, m.start()))
    hits.sort(key=lambda x: x[1])
    out: dict[str, str] = {}
    for i, (k, s) in enumerate(hits):
        e = hits[i + 1][1] if i + 1 < len(hits) else len(raw)
        out[k] = raw[s:e]
    return out


def fit_change_amount(find: str, replace: str) -> tuple[int, int]:
    a, b = _norm(find), _norm(replace)
    if not a:
        return 0, 0
    sm = SequenceMatcher(a=a, b=b, autojunk=False)
    ch = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        ch += max(i2 - i1, j2 - j1)
    return ch, len(a)


def is_cosmetic_fit_edit(opinion: str, find: str, replace: str) -> bool:
    """切合/过渡类只插入几个目标领域词，小节主体没动。"""
    if not is_fit_transition_opinion(opinion):
        return False
    a, b = _norm(find), _norm(replace)
    if not a or a == b:
        return False
    ch, n = fit_change_amount(find, replace)
    if ch <= _COSMETIC_ABS:
        return True
    if n and (ch / n) < _COSMETIC_RATIO:
        return True
    if a in b and (len(b) - len(a)) <= _COSMETIC_ABS:
        return True
    return False


_FIT_NUM_RE = re.compile(
    r"\d+(?:\.\d+)?(?:V|kV|mV|%|％|A|mA|W|kW|GHz|MHz|Hz|μm|um|nm|℃|°C)"
)
_HEAD_SWAP_MIN_SUF = 40
_HEAD_SWAP_RATIO = 0.45
_NUM_AFTER_WIN = 12


def _after_num_window(text: str, end: int, n: int = _NUM_AFTER_WIN) -> str:
    rest = str(text or "")[end:]
    rest = re.sub(r"^[\s\-]*", "", rest)
    rest = re.sub(r"^(?:GaN|氮化镓)", "", rest)
    rest = re.sub(r"^[\s\-]*", "", rest)
    return rest[:n]


def fit_target_blob(opinion: str) -> str:
    """从意见里抽出目标口径（主业 / vs 右侧），没有则空。"""
    s = str(opinion or "")
    parts: list[str] = []
    for m in re.finditer(
        r"([^，。；、\s()（）]{1,16})\s*vs\s*([^，。；、\s()（）]{1,16})", s, re.I
    ):
        parts.append(m.group(2))
    for m in re.finditer(r"(?:企业)?主业\s*[“\"『「]([^”\"』」]{2,30})[”\"』」]", s):
        parts.append(m.group(1))
    for m in re.finditer(r"企业主业\s*[“\"]?([^，。；、”\"\s]{2,24})", s):
        parts.append(m.group(1))
    for m in re.finditer(r"与企业(.{2,16}?)主业", s):
        parts.append(m.group(1))
    return _norm("".join(parts))


def _new_opinion_frags(blob: str, opinion: str, original: str) -> bool:
    """插入片段含目标口径 ≥2 字，且该片段未在原文出现。"""
    b, orig = _norm(blob), _norm(original)
    op = fit_target_blob(opinion) or _norm(opinion)
    if len(b) < 2 or len(op) < 2:
        return False
    for i in range(len(b) - 1):
        frag = b[i:i + 2]
        if frag in op and frag not in orig:
            return True
    return False


def is_fit_head_swap_tail_kept(opinion: str, find: str, replace: str) -> bool:
    """切合/过渡：前半段换成目标口径，后半段指标原句还在。"""
    if not is_fit_transition_opinion(opinion):
        return False
    a, b = _norm(find), _norm(replace)
    if not a or not b or a == b:
        return False
    suf = _common_suffix_len(a, b)
    if suf < _HEAD_SWAP_MIN_SUF:
        return False
    if suf < _HEAD_SWAP_RATIO * min(len(a), len(b)):
        return False
    oh, nh = a[: len(a) - suf], b[: len(b) - suf]
    if not oh or not nh or oh == nh:
        return False
    sm = SequenceMatcher(a=oh, b=nh, autojunk=False)
    inserted = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace") and (j2 - j1) >= 2:
            inserted.append(nh[j1:j2])
    return _new_opinion_frags("".join(inserted), opinion, find)


def is_fit_quantity_rebound(opinion: str, find: str, replace: str) -> bool:
    """原文数字紧挨着新插入的、来自意见的目标领域词 → 旧量绑到新对象。"""
    if not is_fit_transition_opinion(opinion):
        return False
    fn, rn = _norm(find), _norm(replace)
    if not fn or not rn or fn == rn:
        return False
    for m in _FIT_NUM_RE.finditer(fn):
        tok = m.group()
        if tok not in rn:
            continue
        old_w = _after_num_window(fn, m.end())
        start = 0
        while True:
            j = rn.find(tok, start)
            if j < 0:
                break
            new_w = _after_num_window(rn, j + len(tok))
            sm = SequenceMatcher(a=old_w, b=new_w, autojunk=False)
            added = []
            for tag, i1, i2, j1, j2 in sm.get_opcodes():
                if tag in ("insert", "replace") and (j2 - j1) >= 2:
                    added.append(new_w[j1:j2])
            if _new_opinion_frags("".join(added), opinion, fn):
                return True
            start = j + max(1, len(tok))
    return False


_FIT_TRUNC_RATIO = 0.5
_FIT_BODY_HINT = re.compile(
    r"第一年|第二年|第三年|研发目标|制定目标依据|（一）|（二）|（三）|可行性"
)


def is_fit_truncated_replace(opinion: str, find: str, replace: str) -> bool:
    """切合补写只改标题、丢掉第一年等后文，或 replace 短于 find 一半。"""
    if not is_fit_transition_opinion(opinion):
        return False
    a, b = _norm(find), _norm(replace)
    if not a or not b or a == b:
        return False
    if len(a) < 48:
        return False
    ratio = len(b) / max(len(a), 1)
    missing_body = bool(_FIT_BODY_HINT.search(find) and not _FIT_BODY_HINT.search(replace))
    dropped_breaks = find.count("\n") >= 2 and (replace.count("\n") + 1) < find.count("\n") * 0.4
    if missing_body and ratio < 0.85:
        return True
    if dropped_breaks and ratio < 0.7:
        return True
    if ratio < _FIT_TRUNC_RATIO and len(a) >= 80:
        return True
    return False


def is_bad_fit_replace(opinion: str, find: str, replace: str) -> bool:
    """切合/过渡不合格：涂脂改、改头不改尾、数字换绑、删后文。"""
    return (
        is_cosmetic_fit_edit(opinion, find, replace)
        or is_fit_head_swap_tail_kept(opinion, find, replace)
        or is_fit_quantity_rebound(opinion, find, replace)
        or is_fit_truncated_replace(opinion, find, replace)
    )


def _fit_reject_reason(opinion: str, find: str, replace: str) -> str:
    if is_cosmetic_fit_edit(opinion, find, replace):
        return "cosmetic"
    if is_fit_head_swap_tail_kept(opinion, find, replace):
        return "head_swap"
    if is_fit_quantity_rebound(opinion, find, replace):
        return "rebound"
    if is_fit_truncated_replace(opinion, find, replace):
        return "truncated"
    return ""


def frozen_profile_keys(find: str, replace: str) -> tuple[list[str], list[str]]:
    fp, rp = profile_item_parts(find), profile_item_parts(replace)
    same: list[str] = []
    changed: list[str] = []
    for k in ("①", "②", "③"):
        if k not in fp or k not in rp:
            continue
        if _norm(fp[k]) == _norm(rp[k]):
            same.append(k)
        else:
            changed.append(k)
    return same, changed


def is_partial_profile_freeze(find: str, replace: str) -> bool:
    same, changed = frozen_profile_keys(find, replace)
    return len(changed) >= 1 and len(same) >= 2


def _fit_blobs(edits: list, clauses: list | None) -> list[str]:
    blobs = []
    for c in clauses or []:
        if not isinstance(c, dict):
            continue
        blobs.append(str(c.get("opinion") or "") + str(c.get("clause") or ""))
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        blobs.append(str(e.get("opinion") or "") + str(e.get("clause") or ""))
    return blobs


def _fit_resume_gap_notes(edits: list, clauses: list | None, app_text: str = "") -> list[str]:
    blobs = [b for b in _fit_blobs(edits, clauses) if is_fit_transition_opinion(b)]
    if not blobs:
        return []
    mentions = any(_FIT_RESUME_HINT.search(b) for b in blobs)
    changed: set[str] = set()
    touched: set[str] = set()
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        find = str(e.get("find") or "")
        repl = str(e.get("replace") or "")
        fp, rp = profile_item_parts(find), profile_item_parts(repl)
        for k in ("①", "②", "③"):
            if k in fp or k in rp:
                touched.add(k)
            if k in fp and k in rp and _norm(fp[k]) != _norm(rp[k]):
                changed.add(k)
            elif k in fp and _norm(find) != _norm(repl) and k not in rp:
                changed.add(k)
    if not mentions and not touched:
        return []
    app_parts = profile_item_parts(app_text) if app_text else {}
    keys = [k for k in ("①", "②", "③") if k in app_parts] or ["①", "②", "③"]
    if not mentions:
        keys = [k for k in keys if k in touched]
    missing = [k for k in keys if k not in changed]
    if not missing:
        return []
    return [
        "【切合度改幅】基本情况"
        + "、".join(_PROFILE_LABEL[k] for k in missing)
        + "仍按源口径，未按企业主业过渡改写"
    ]


def _fit_job(
    find: str, *, opinion: str = "", clause_id: str = "", clause: str = "",
    bad: str = "", reason: str = "cosmetic",
) -> dict:
    return {
        "find": str(find or ""),
        "badReplace": str(bad or ""),
        "opinion": str(opinion or ""),
        "clauseId": str(clause_id or ""),
        "clause": str(clause or ""),
        "reason": str(reason or "cosmetic"),
    }


def _dedupe_fit_jobs(jobs: list) -> list:
    out, seen = [], set()
    for j in jobs or []:
        if not isinstance(j, dict):
            continue
        k = _norm(j.get("find"))
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(dict(j))
        if len(out) >= 8:
            break
    return out


def split_fit_too_small_edits(
    edits: list, clauses: list | None = None, app_text: str = "",
) -> tuple[list, list[str], list[dict]]:
    """切合/过渡类：涂脂改剔除并记下待补写原文；①②③只改一段则收回未改粘段。"""
    issues: list[str] = []
    pending: list[dict] = []
    out = []
    for i, e in enumerate(edits or [], 1):
        if not isinstance(e, dict):
            continue
        ne = dict(e)
        blob = str(ne.get("opinion") or "") + str(ne.get("clause") or "")
        find = str(ne.get("find") or "")
        repl = str(ne.get("replace") or "")
        cid = str(ne.get("clauseId") or "")
        clause = str(ne.get("clause") or "")
        op = str(ne.get("opinion") or "")
        if is_fit_transition_opinion(blob) and is_partial_profile_freeze(find, repl):
            fp = profile_item_parts(find)
            rp = profile_item_parts(repl)
            same, changed = frozen_profile_keys(find, repl)
            if len(changed) == 1:
                k = changed[0]
                ne["find"] = fp[k]
                ne["replace"] = rp[k]
                issues.append(
                    "【切合度改幅】第 %d 条基本情况只改了%s，已收回未改的①②③粘段，避免覆盖其它改写"
                    % (i, k)
                )
                for sk in same:
                    pending.append(_fit_job(
                        fp[sk], opinion=op, clause_id=cid, clause=clause, reason="profile_gap",
                    ))
                find = ne["find"]
                repl = ne["replace"]
            else:
                issues.append(
                    "【切合度改幅】第 %d 条基本情况①②③未整段按主业改写，已剔除" % i
                )
                pending.append(_fit_job(
                    find, opinion=op, clause_id=cid, clause=clause, bad=repl, reason="profile_gap",
                ))
                continue
        why = _fit_reject_reason(blob, find, repl)
        if why:
            msg = {
                "cosmetic": "仅插入目标领域词或改动过小",
                "head_swap": "改头不改尾，后半段指标原句仍在",
                "rebound": "原文数字绑到了新插入的目标领域词上",
                "truncated": "只改标题或删掉了第一年等后文",
            }.get(why, "改写不合格")
            issues.append(
                "【切合度改幅】第 %d 条%s，已剔除，须按目标口径改写该小节" % (i, msg)
            )
            pending.append(_fit_job(
                find, opinion=op, clause_id=cid, clause=clause, bad=repl, reason=why,
            ))
            continue
        out.append(ne)
    gap = _fit_resume_gap_notes(out, clauses, app_text)
    issues.extend(gap)
    if gap and app_text:
        app_parts = profile_item_parts(app_text)
        have = {_norm(j.get("find")) for j in pending}
        changed = set()
        for e in out:
            fp, rp = profile_item_parts(str(e.get("find") or "")), profile_item_parts(str(e.get("replace") or ""))
            for k in ("①", "②", "③"):
                if k in fp and k in rp and _norm(fp[k]) != _norm(rp[k]):
                    changed.add(k)
                elif k in fp and _norm(e.get("find")) != _norm(e.get("replace")):
                    changed.add(k)
        blobs = [b for b in _fit_blobs(out, clauses) if is_fit_transition_opinion(b)]
        op = next((b for b in blobs), "")
        cid = ""
        clause = ""
        for c in clauses or []:
            blob = str(c.get("opinion") or "") + str(c.get("clause") or "")
            if is_fit_transition_opinion(blob) and _FIT_RESUME_HINT.search(blob):
                cid = str(c.get("cid") or "")
                clause = str(c.get("clause") or "")
                op = blob
                break
        for k, part in app_parts.items():
            if k in changed or _norm(part) in have:
                continue
            pending.append(_fit_job(
                part, opinion=op, clause_id=cid, clause=clause, reason="profile_gap",
            ))
    pending.extend(_fit_uncovered_plan_jobs(out, clauses, app_text, pending))
    return out, issues, _dedupe_fit_jobs(pending)


def _fit_uncovered_plan_jobs(
    out: list, clauses: list | None, app_text: str, pending: list,
) -> list[dict]:
    """切合/脱节意见：制定目标依据、可行性论证还在原文且没被 edit 覆盖时，纳入补写。"""
    blobs = [b for b in _fit_blobs(out, clauses) if is_fit_transition_opinion(b)]
    if not blobs or not str(app_text or "").strip():
        return []
    from .hj_form import qm_work_plan_span
    wp = qm_work_plan_span(app_text)
    src = wp or str(app_text or "")
    have = {_norm(j.get("find")) for j in (pending or [])}
    have.update(_norm(e.get("find")) for e in (out or []) if isinstance(e, dict))
    cid, clause, op = "", "", blobs[0]
    for c in clauses or []:
        blob = str(c.get("opinion") or "") + str(c.get("clause") or "")
        if not is_fit_transition_opinion(blob):
            continue
        if not cid:
            cid = str(c.get("cid") or "")
            clause = str(c.get("clause") or "")
            op = blob
        if str(c.get("section") or "") == "工作计划":
            cid = str(c.get("cid") or cid)
            clause = str(c.get("clause") or clause)
            op = blob
            break
    jobs: list[dict] = []
    sections = (
        ("制定目标依据", ("拟解决的关键技术", "（三）", "创新之处", "（四）", "可行性论证")),
        ("可行性论证", ("七、", "拟提供申报人支持条件", "②设备保障", "设备保障")),
    )
    for start_key, stops in sections:
        i = src.find(start_key)
        if i < 0:
            continue
        end = len(src)
        for st in stops:
            j = src.find(st, i + len(start_key))
            if 0 <= j < end:
                end = j
        part = src[i:end].strip()
        if len(_norm(part)) < 24:
            continue
        pn = _norm(part)
        covered = False
        for h in have:
            if not h:
                continue
            if pn == h or (len(h) >= 16 and (h in pn or pn in h)):
                covered = True
                break
        if covered:
            continue
        jobs.append(_fit_job(
            part, opinion=op, clause_id=cid, clause=clause, reason="plan_gap",
        ))
        have.add(pn)
    return jobs


def unfixed_fit_job_notes(jobs: list, edits: list) -> list[str]:
    """补写后仍未落到非涂脂 edit 的待改原文，留给人工。"""
    notes = []
    for j in jobs or []:
        if not isinstance(j, dict):
            continue
        src = str(j.get("find") or "")
        jf = _norm(src)
        if not jf:
            continue
        blob = str(j.get("opinion") or "") + str(j.get("clause") or "")
        ok = False
        for e in edits or []:
            if not isinstance(e, dict):
                continue
            ef = _norm(e.get("find"))
            er = str(e.get("replace") or "")
            if ef != jf and jf not in ef and ef not in jf:
                continue
            use_find = src if ef != jf else str(e.get("find") or src)
            if is_bad_fit_replace(blob, use_find, er):
                continue
            if _norm(use_find) != _norm(er):
                ok = True
                break
        if not ok:
            head = re.sub(r"\s+", "", src)[:32] or "该小节"
            notes.append("【切合度改幅】「" + head + "」仍须按目标口径改写整段，禁止只插入领域词")
    return notes


def scrub_fit_too_small_edits(
    edits: list, clauses: list | None = None, app_text: str = "",
) -> tuple[list, list[str]]:
    """切合/过渡类：涂脂改剔除；①②③只改一段则收回未改粘段。"""
    kept, issues, _pending = split_fit_too_small_edits(edits, clauses, app_text)
    return kept, issues


_FIT_REWRITE_TPL = Path(__file__).resolve().parent.parent / "FIT_REWRITE_TEMPLATE.md"


def build_fit_rewrite_messages(jobs: list, app_text: str = "") -> list:
    tpl = _FIT_REWRITE_TPL.read_text(encoding="utf-8") if _FIT_REWRITE_TPL.is_file() else (
        "对下列待改原文按切合度意见改写整段，禁止只插入目标领域词。\n"
        "只输出 JSON：{\"edits\":[{\"find\":\"\",\"replace\":\"\",\"clauseId\":\"\"}]}\n"
        "【待改任务】\n{{JOBS}}\n【申报书全文】\n{{APP_TEXT}}"
    )
    lines = []
    for i, j in enumerate(jobs or [], 1):
        if not isinstance(j, dict) or not str(j.get("find") or "").strip():
            continue
        cid = str(j.get("clauseId") or "S1")
        lines.append("—— 任务 %d [clauseId=%s] ——" % (i, cid))
        if j.get("clause") or j.get("opinion"):
            lines.append("意见：" + str(j.get("opinion") or j.get("clause") or "").strip())
        lines.append("【待改原文】")
        lines.append(str(j.get("find") or "").strip())
        bad = str(j.get("badReplace") or "").strip()
        if bad and _norm(bad) != _norm(j.get("find")):
            lines.append("【不合格改写（禁止再这样写）】")
            lines.append(bad)
        lines.append("")
    body = tpl.replace("{{JOBS}}", "\n".join(lines).strip() or "（无）")
    body = body.replace("{{APP_TEXT}}", str(app_text or "")[:24000])
    return [{"role": "user", "content": body}]


def _match_fit_job(jobs: list, find: str) -> dict | None:
    cf = _norm(find)
    if not cf:
        return None
    for j in jobs or []:
        jf = _norm(j.get("find"))
        if jf == cf:
            return j
        if len(cf) >= 24 and (cf in jf or jf in cf):
            return j
    return None


def absorb_fit_rewrite_edits(
    edits: list,
    plan: dict | None,
    jobs: list,
    app_text: str = "",
    app_no: str = "",
    fam_field: str = "",
) -> tuple[list, int]:
    """吸收切合度补写；仍涂脂的不收。"""
    from .plan_link import find_in_app_text

    out = [dict(e) for e in (edits or []) if isinstance(e, dict)]
    seen = {_norm(e.get("find")) for e in out}
    n = 0
    for e2 in (plan.get("edits") if isinstance(plan, dict) else None) or []:
        if n >= 8:
            break
        if not isinstance(e2, dict):
            continue
        find = str(e2.get("find") or "").strip()
        repl = str(e2.get("replace") or "").strip()
        if not find or not repl or _norm(find) == _norm(repl):
            continue
        job = _match_fit_job(jobs, find)
        if not job:
            continue
        use_find = str(job.get("find") or find)
        blob = str(job.get("opinion") or "") + str(job.get("clause") or "")
        if is_bad_fit_replace(blob, use_find, repl):
            continue
        if app_text and not find_in_app_text(app_text, use_find):
            continue
        k = _norm(use_find)
        if k in seen:
            for prev in out:
                if _norm(prev.get("find")) == k and not is_bad_fit_replace(blob, use_find, repl):
                    prev["replace"] = repl
                    if e2.get("opinion"):
                        prev["opinionGemini"] = str(e2.get("opinion") or "")
                    if fam_field:
                        prev[fam_field] = repl
                    n += 1
                    break
            continue
        item = {
            "find": use_find,
            "replace": repl,
            "clauseId": str(job.get("clauseId") or e2.get("clauseId") or ""),
            "clause": str(job.get("clause") or e2.get("clause") or ""),
            "opinion": str(job.get("opinion") or ""),
            "opinionGemini": str(e2.get("opinion") or repl)[:200],
            "appNo": app_no,
            "_fitRewrite": True,
        }
        if fam_field:
            item[fam_field] = repl
        out.append(item)
        seen.add(k)
        n += 1
    return out, n


_DUTY_MISMATCH_OP = re.compile(
    r"怎么会去做|怎么会去?做.{0,20}|"
    r"专业方向不符|跟申报人专业方向不符|专业写的不对|"
    r"不能强调.{0,12}|职位不相符",
    re.I,
)
_CONTRIB_MISMATCH_TERM = re.compile(
    r"系统研发|系统集成|无线传输系统|系统优化|探测算法|该算法|复杂算法"
)
_AGENT_HEAD = re.compile(r"^[该这本]")
_JOB_BLOCK_STOP = re.compile(
    r"\n(?:\(\s*二\s*\)|（二）|四、|全职|兼职|职务职责和贡献)"
    r"|\n(?:\d{1,2}\n)?\d{4}\.\d{2}\.\d{2}"
)


def is_duty_mismatch_opinion(text: str) -> bool:
    return bool(_DUTY_MISMATCH_OP.search(str(text or "")))


def should_pair_duty_contrib(opinion: str, loc: str = "", app_text: str = "") -> bool:
    """定位或计划提示：本条会改①或②时，须带上同一条工作经历的①+②。"""
    blob = str(opinion or "")
    loc = str(loc or "")
    if is_duty_mismatch_opinion(blob):
        return True
    if "①职务职责" in loc or "②贡献" in loc or "①职务职责" in blob or "②贡献" in blob:
        return True
    if loc and app_text:
        block, _ = locate_job_duty_block(app_text, loc)
        if block:
            duty, contrib = _split_duty_contrib(block)
            if loc in duty or loc in contrib:
                return True
    return False


def _split_duty_contrib(text: str) -> tuple[str, str]:
    raw = str(text or "")
    m = re.search(r"②贡献[：:]", raw)
    if not m:
        return raw, ""
    return raw[: m.start()].rstrip("\n"), raw[m.start():].strip()


def clip_duty_block_text(text: str, max_duty: int = 1) -> str:
    """一条工作经历只保留当前①②，去掉下一张卡的序号/日期/单位/下一①。"""
    raw = str(text or "")
    has_duty = "①职务职责" in raw
    has_contrib = "②贡献" in raw
    if not has_duty and not has_contrib:
        return raw
    if has_duty:
        i = raw.find("①职务职责")
        if i > 0:
            raw = raw[i:]
        n = max(1, int(max_duty or 1))
        more = [m.start() for m in re.finditer(r"①职务职责", raw)]
        if len(more) > n:
            raw = raw[: more[n]].rstrip()
    m = _JOB_BLOCK_STOP.search(raw)
    if m:
        body_i = raw.find("②贡献")
        if body_i < 0:
            body_i = raw.find("①职务职责")
        if body_i < 0 or m.start() > body_i:
            raw = raw[: m.start()].rstrip()
    return raw


def clip_replace_to_located_span(find: str, replace: str) -> str:
    """原文定位到哪就改哪：replace 不得带上 find 里没有的工作卡片头（序号/日期/单位/职务）。"""
    find_s = str(find or "")
    rep = str(replace or "")
    if not find_s.strip() or not rep.strip():
        return rep
    if "①职务职责" in find_s or "②贡献" in find_s:
        n = max(1, find_s.count("①职务职责") or 1)
        return clip_duty_block_text(rep, max_duty=n)
    return rep


def clip_edits_to_located_span(edits: list) -> tuple[list, list[str]]:
    """把 Gemini 多写的卡片头从「修改后 / Gemini修改意见」里剥掉。"""
    issues: list[str] = []
    out = []
    for i, e in enumerate(edits or [], 1):
        if not isinstance(e, dict):
            continue
        if e.get("manualFill") or e.get("conflict"):
            out.append(dict(e))
            continue
        ne = dict(e)
        find = str(ne.get("find") or "")
        if "①职务职责" in find or "②贡献" in find:
            find2 = clip_duty_block_text(find, max_duty=max(1, find.count("①职务职责") or 1))
            if find2 != find:
                ne["find"] = find2
                find = find2
        orig_find = str(e.get("find") or "")
        rep = str(ne.get("replace") or "")
        clipped = clip_replace_to_located_span(find, rep)
        gem = str(ne.get("opinionGemini") or "")
        gem_clipped = clip_replace_to_located_span(find, gem) if gem else gem
        if clipped != rep or (gem and gem_clipped != gem) or find != orig_find:
            ne["replace"] = clipped
            if gem:
                ne["opinionGemini"] = gem_clipped or clipped
            issues.append("【定位范围】第 %d 条已去掉原文定位之外的序号/日期/单位等" % i)
        out.append(ne)
    return out, issues


def _contrib_looks_cut(text: str) -> bool:
    s = str(text or "").rstrip()
    if not s:
        return True
    return not s.endswith(("。", "；", ".", ";", "！", "？", "!", "?"))


def _iter_job_duty_blocks(raw: str) -> list[tuple[int, str]]:
    starts = [m.start() for m in re.finditer(r"①职务职责[：:]", raw)]
    out: list[tuple[int, str]] = []
    for i, s in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(raw)
        chunk = raw[s:end]
        m = _JOB_BLOCK_STOP.search(chunk)
        if m:
            chunk = chunk[: m.start()]
        chunk = chunk.strip()
        if "②贡献" in chunk and len(chunk) >= 12:
            out.append((s, chunk))
    return out


def locate_job_duty_block(app_text: str, needle: str = "", max_len: int = 1200) -> tuple[str, str]:
    """同一条工作经历的 ①职务职责 + ②贡献 整块。"""
    raw = str(app_text or "")
    needle = str(needle or "").strip()
    blocks = _iter_job_duty_blocks(raw)
    if not blocks:
        return "", ""
    chosen = None
    if needle:
        nrm = _norm(needle)
        for s, chunk in blocks:
            if needle in chunk or (nrm and nrm in _norm(chunk)):
                chosen = (s, chunk)
                break
        if chosen is None:
            for s, chunk in blocks:
                prefix = raw[max(0, s - 160): s]
                if needle in prefix or (nrm and nrm in _norm(prefix)):
                    chosen = (s, chunk)
                    break
    if chosen is None:
        return "", ""
    s, chunk = chosen
    return chunk[:max_len], _hint_at(raw, s)


def _duty_phrase_pairs(old: str, new: str) -> list[tuple[str, str]]:
    old, new = str(old or ""), str(new or "")
    sm = SequenceMatcher(a=old, b=new, autojunk=False)
    pairs = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        a, b = old[i1:i2], new[j1:j2]
        if len(a) >= 4 and len(b) >= 2:
            pairs.append((a, b))
    i = 0
    while i < len(old) and i < len(new) and old[i] == new[i]:
        i += 1
    j = 0
    while j < len(old) - i and j < len(new) - i and old[len(old) - 1 - j] == new[len(new) - 1 - j]:
        j += 1
    a, b = old[i: len(old) - j], new[i: len(new) - j]
    if 2 <= len(a) <= 40 and 2 <= len(b) <= 40 and (a, b) not in pairs:
        pairs.append((a, b))
    pairs.sort(key=lambda x: -len(x[0]))
    return pairs


def _split_sents(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    return [p for p in re.split(r"(?<=[。！？；])", raw) if p.strip()]


def _common_suffix_len(a: str, b: str) -> int:
    i = 0
    la, lb = len(a), len(b)
    while i < la and i < lb and a[la - 1 - i] == b[lb - 1 - i]:
        i += 1
    return i


def is_stuck_claim_sentence(old_s: str, new_s: str) -> bool:
    """主语换成新名词，后面成果/指标几乎原句保留 → 硬套旧行当指标。"""
    o, n = str(old_s or "").strip(), str(new_s or "").strip()
    if not o or not n or _norm(o) == _norm(n):
        return False
    suf = _common_suffix_len(o, n)
    if suf < 24:
        return False
    oh, nh = o[: len(o) - suf], n[: len(n) - suf]
    if not oh or not nh or _norm(oh) == _norm(nh):
        return False
    if len(oh) > 16 or len(nh) > 16:
        return False
    if not (_AGENT_HEAD.match(oh) or _AGENT_HEAD.match(nh)):
        return False
    return True


def scrub_stuck_claim_sentences(old: str, new: str) -> tuple[str, bool]:
    """删掉只换主语、成果原句还在的句子。返回 (清洗后文本, 是否删过)。"""
    old_sents = _split_sents(old)
    new_sents = _split_sents(new)
    if not new_sents:
        return str(new or ""), False
    kept: list[str] = []
    dropped = False
    for ns in new_sents:
        if any(is_stuck_claim_sentence(o, ns) for o in old_sents):
            dropped = True
            continue
        kept.append(ns)
    if not dropped:
        return str(new or ""), False
    return "".join(kept).strip(), True


def rewrite_contrib_for_duty(contrib: str, duty_old: str, duty_new: str) -> str:
    """只把①里已经改掉的短语对齐到②，再删硬套主语的成果句。不按专业换词。"""
    src = str(contrib or "")
    out = src
    if not out:
        return out
    for old_p, new_p in _duty_phrase_pairs(duty_old, duty_new):
        if old_p in out:
            out = out.replace(old_p, new_p)
    scrubbed, _ = scrub_stuck_claim_sentences(src, out)
    return scrubbed if scrubbed.strip() else out


def rewrite_duty_for_contrib(duty: str, contrib_old: str, contrib_new: str) -> str:
    """按已改的②贡献改写①职务职责。"""
    return rewrite_contrib_for_duty(duty, contrib_old, contrib_new)


def _peer_align_fallback(text: str, src_old: str, src_new: str, head_pat: str, sync_label: str) -> str:
    """对端已改而本段仍与原文相同：把对端改动片段对齐进来。"""
    src = str(text or "")
    if not src:
        return src
    out = src
    sm = SequenceMatcher(a=str(src_old or ""), b=str(src_new or ""), autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        a, b = src_old[i1:i2], src_new[j1:j2]
        if len(a) >= 2 and a in out and b:
            out = out.replace(a, b)
    if _norm(out) != _norm(src):
        return out
    snippet = ""
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "insert") and (j2 - j1) >= 2:
            snippet = src_new[j1:j2].strip("。；;，,、 ")
            if len(snippet) >= 2:
                break
    if not snippet:
        snippet = re.sub(r"^[①②][\u4e00-\u9fff]{2,8}[：:]", "", str(src_new or "")).strip()[:18]
    snippet = re.sub(r"\s+", "", snippet)[:24]
    if not snippet:
        return out
    m = re.match(head_pat, out)
    prefix = m.group(1) if m else ""
    rest = out[m.end():] if m else out
    if not prefix:
        return src
    if snippet in rest:
        return prefix + "按%s同步，" % sync_label + rest
    return src


def _contrib_align_fallback(contrib: str, duty_old: str, duty_new: str) -> str:
    return _peer_align_fallback(contrib, duty_old, duty_new, r"(②贡献[：:])", "①职务职责")


def _duty_align_fallback(duty: str, contrib_old: str, contrib_new: str) -> str:
    return _peer_align_fallback(duty, contrib_old, contrib_new, r"(①职务职责[：:])", "②贡献")


def _join_duty_contrib(duty: str, contrib: str, block: str) -> str:
    d = str(duty or "").rstrip()
    c = str(contrib or "").lstrip()
    if "\n②贡献" in block:
        return d + "\n" + c
    return d + c


def _project_job_edit(find: str, old_rep: str, duty_src: str, contrib_src: str) -> tuple[str, str]:
    new_duty, new_contrib = duty_src, contrib_src
    old_rep = clip_replace_to_located_span(find or duty_src, old_rep)
    if not str(old_rep or "").strip():
        return duty_src, contrib_src
    if "①职务职责" in old_rep and "②贡献" in old_rep:
        return _split_duty_contrib(old_rep)
    if "②贡献" in old_rep and "①职务职责" not in old_rep:
        return duty_src, old_rep
    if "①职务职责" in old_rep and "②贡献" not in old_rep:
        return old_rep, contrib_src
    if find and _norm(find) != _norm(old_rep):
        if find in duty_src:
            new_duty = duty_src.replace(find, old_rep, 1)
        if find in contrib_src:
            new_contrib = contrib_src.replace(find, old_rep, 1)
        if new_duty == duty_src and new_contrib == contrib_src:
            if _norm(find) == _norm(duty_src) or duty_src.startswith(find[:12]):
                new_duty = old_rep
            elif _norm(find) == _norm(contrib_src) or contrib_src.startswith(find[:12]):
                new_contrib = old_rep
    return new_duty, new_contrib


def expand_job_duty_contrib_edits(edits: list, app_text: str = "") -> tuple[list, list[str]]:
    """①或②任一改动时，同一条工作经历的另一段也必须改写。"""
    issues: list[str] = []
    out = []
    for i, e in enumerate(edits or [], 1):
        if not isinstance(e, dict):
            continue
        ne = dict(e)
        if ne.get("conflict"):
            out.append(ne)
            continue
        blob = str(ne.get("opinion") or "") + str(ne.get("clause") or "")
        find = str(ne.get("find") or "")
        old_rep = clip_replace_to_located_span(find, str(ne.get("replace") or ""))
        if old_rep != str(ne.get("replace") or ""):
            ne["replace"] = old_rep
        gem0 = str(ne.get("opinionGemini") or "")
        if gem0:
            ne["opinionGemini"] = clip_replace_to_located_span(find, gem0)
        needle = find.strip() or extract_anchor(blob)
        block, hint = locate_job_duty_block(app_text, needle)
        if not block:
            block, hint = locate_job_duty_block(app_text, find[:40])
        if not block or "②贡献" not in block:
            out.append(ne)
            continue
        duty_src, contrib_src = _split_duty_contrib(block)
        if not contrib_src:
            out.append(ne)
            continue
        new_duty, new_contrib = _project_job_edit(find, old_rep, duty_src, contrib_src)
        if _contrib_looks_cut(new_contrib) and _norm(new_duty) != _norm(duty_src):
            new_contrib = contrib_src
        duty_changed = _norm(new_duty) != _norm(duty_src)
        contrib_changed = _norm(new_contrib) != _norm(contrib_src)
        if contrib_changed:
            scrubbed, _ = scrub_stuck_claim_sentences(contrib_src, new_contrib)
            if scrubbed.strip():
                new_contrib = scrubbed
            contrib_changed = _norm(new_contrib) != _norm(contrib_src)
        if duty_changed:
            scrubbed_d, _ = scrub_stuck_claim_sentences(duty_src, new_duty)
            if scrubbed_d.strip():
                new_duty = scrubbed_d
            duty_changed = _norm(new_duty) != _norm(duty_src)
        if duty_changed:
            try_c = new_contrib if contrib_changed else ""
            if not contrib_changed or not _peer_follows_source(
                new_contrib, contrib_src, duty_src, new_duty
            ):
                new_contrib = _align_contrib_to_duty(
                    contrib_src, duty_src, new_duty, contrib_try=try_c,
                )
                contrib_changed = _norm(new_contrib) != _norm(contrib_src)
        elif contrib_changed:
            if not _peer_follows_source(new_duty, duty_src, contrib_src, new_contrib):
                aligned_d = rewrite_duty_for_contrib(duty_src, contrib_src, new_contrib)
                if _norm(aligned_d) == _norm(duty_src):
                    aligned_d = _duty_align_fallback(duty_src, contrib_src, new_contrib)
                if _norm(aligned_d) != _norm(duty_src):
                    new_duty = aligned_d
                    duty_changed = True
        if not duty_changed and not contrib_changed:
            out.append(ne)
            continue
        new_block = _join_duty_contrib(new_duty, new_contrib, block)
        if _norm(block) == _norm(new_block):
            out.append(ne)
            continue
        ne["find"] = block
        ne["replace"] = new_block
        ne["opinionGemini"] = new_block
        ne["_k"] = _norm(block)[:120]
        if _duty_only_find(find) and duty_changed:
            ne["_dutyLead"] = True
        if hint and not ne.get("locationHint"):
            ne["locationHint"] = hint
        issues.append("【职责贡献同改】第 %d 条已扩到同一工作经历的①职务职责+②贡献" % i)
        out.append(ne)
    return out, issues


def _duty_only_find(find: str) -> bool:
    return "①职务职责" in str(find or "") and "②贡献" not in str(find or "")


def _contrib_body(sent: str) -> str:
    return _norm(re.sub(r"^②贡献[：:]", "", str(sent or "")))


def _drop_stale_sents(old: str, new: str) -> str:
    """源段已改方向后，对端仍与原文逐句相同的句子丢掉。"""
    def body(s: str) -> str:
        t = re.sub(r"^[①②③][\u4e00-\u9fff]{2,8}[：:]", "", str(s or ""))
        t = re.sub(r"^(?:核心成果|创新成果|研究方向[^\n]{0,16})[：:]?", "", t)
        return _norm(t)
    src_body = {body(s) for s in _split_sents(old) if body(s)}
    kept: list[str] = []
    for ns in _split_sents(new):
        nb = body(ns)
        if nb and nb in src_body:
            continue
        kept.append(ns)
    return "".join(kept).strip()


def _drop_stale_contrib_sents(contrib_src: str, contrib_new: str) -> str:
    """①已经改了，②里仍与原文逐句相同的成果句丢掉。"""
    out = _drop_stale_sents(contrib_src, contrib_new)
    m = re.match(r"(②贡献[：:])", str(contrib_new or contrib_src or ""))
    prefix = m.group(1) if m else "②贡献："
    if out and not out.lstrip().startswith("②"):
        out = prefix + out
    return out


def _peer_follows_source(peer_new: str, peer_old: str, src_old: str, src_new: str) -> bool:
    """对端改写是否跟已改源段同一方向：不能原句不动，也不能还留着源段已删掉的短语。"""
    if _is_contrib_stub(peer_new):
        return False
    if not _norm(peer_new) or _norm(peer_new) == _norm(peer_old):
        return False
    for old_p, new_p in _duty_phrase_pairs(src_old, src_new):
        if old_p in peer_new and (not new_p or new_p not in peer_new):
            return False
    scrubbed, dropped = scrub_stuck_claim_sentences(peer_old, peer_new)
    if dropped:
        leftover = _drop_stale_sents(peer_old, scrubbed)
        if not leftover.strip():
            return False
    return True


def _first_changed_snippet(src_old: str, src_new: str) -> str:
    sm = SequenceMatcher(a=str(src_old or ""), b=str(src_new or ""), autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "insert") and (j2 - j1) >= 4:
            snippet = str(src_new)[j1:j2].strip("。；;，,、 \n")
            if 4 <= len(snippet) <= 32:
                return snippet
    return ""


_SYNC_STUB = re.compile(r"按已改方向同步|按①职务职责同步|按②贡献同步")
_OLD_WORK_HEAD = re.compile(r"该(?:架构|系统|算法|平台)")
_DEV_OLD_OBJ = re.compile(
    r"(研发了|开发了|研制了)(?:一套|一种)?"
    r"(?:面向[^，。]{2,16}的)?[^，。]{0,28}(?:系统|架构|算法|平台)"
)
_FOCUS_NOUN = re.compile(
    r"模块|探头|硬件|结构|器件|芯片|设备|仪器|平台|电路|引擎|传感"
)


def _middle_span(old: str, new: str) -> tuple[str, str]:
    o, n = str(old or ""), str(new or "")
    i = 0
    while i < len(o) and i < len(n) and o[i] == n[i]:
        i += 1
    j = 0
    while j < len(o) - i and j < len(n) - i and o[len(o) - 1 - j] == n[len(n) - 1 - j]:
        j += 1
    return o[i: len(o) - j], n[i: len(n) - j]


def _duty_focus(duty: str) -> str:
    t = re.sub(r"^①职务职责[：:]", "", str(duty or "")).strip()
    t = t.strip("。；;，, ")
    t = re.sub(r"^(?:作为|担任)[^，。]{1,16}，", "", t)
    t = re.sub(r"^(?:负责|主导了|主导|申报人)", "", t).strip()
    t = t.strip("。；;，, ")
    t = re.sub(r"(?:的)?(?:研发|攻关|设计|集成)$", "", t).strip("。；;，, ")
    return t


def _focus_tail(focus: str) -> str:
    found = _FOCUS_NOUN.findall(str(focus or ""))
    if found:
        return found[-1]
    t = str(focus or "")
    return t[-2:] if len(t) >= 2 else t


def _is_contrib_stub(text: str) -> bool:
    t = str(text or "")
    if _SYNC_STUB.search(t):
        return True
    body = _norm(re.sub(r"^②贡献[：:]", "", t))
    return len(body) < 12


def _drop_head_swap_tails(old: str, new: str) -> str:
    """改头不改尾：对象换了，后半句成果/指标仍是原文则截掉。"""
    old_sents = _split_sents(old)
    new_sents = _split_sents(new)
    if not new_sents:
        return str(new or "")
    kept: list[str] = []
    for ns in new_sents:
        n = ns
        for o in old_sents:
            suf = _common_suffix_len(o, n)
            if suf < 16:
                continue
            old_h = o[: len(o) - suf]
            new_h = n[: len(n) - suf]
            if not old_h or not new_h or _norm(old_h) == _norm(new_h):
                continue
            n = new_h.rstrip("，,、；; ") + "。"
            body = re.sub(r"^②贡献[：:]", "", n).strip("。；;，, ")
            if re.search(r"该[\u4e00-\u9fff]{1,4}$", body):
                n = ""
            break
        body = re.sub(r"^②贡献[：:]", "", n).strip("。；;，, ")
        if not body or len(_norm(body)) < 8:
            continue
        kept.append(n)
    return "".join(kept) if kept else str(new or "")


def _with_contrib_prefix(src: str, out: str) -> str:
    if not str(out or "").strip():
        return src
    if str(src or "").lstrip().startswith("②") and not str(out).lstrip().startswith("②"):
        m = re.match(r"(②贡献[：:])", src)
        return (m.group(1) if m else "②贡献：") + out
    return out


def _retarget_contrib_paragraph(contrib: str, duty_old: str, duty_new: str) -> str:
    """按已改①把②改成完整贡献段：换对象、删卡住原句，禁止占位短句。"""
    src = str(contrib or "")
    if not src or _norm(duty_old) == _norm(duty_new):
        return src
    out = src
    for old_p, new_p in _duty_phrase_pairs(duty_old, duty_new):
        if old_p in out and new_p:
            out = out.replace(old_p, new_p)
    old_f, new_f = _duty_focus(duty_old), _duty_focus(duty_new)
    if old_f and new_f and old_f in out:
        out = out.replace(old_f, new_f)
    if new_f:
        out, n = _DEV_OLD_OBJ.subn(r"\1" + new_f, out, count=1)
        _ = n
        out = _OLD_WORK_HEAD.sub("该" + _focus_tail(new_f), out)
    out = _drop_head_swap_tails(src, out)
    scrubbed, dropped = scrub_stuck_claim_sentences(src, out)
    if scrubbed.strip():
        out = scrubbed
        _ = dropped
    if old_f and new_f:
        kept: list[str] = []
        for s in _split_sents(out):
            nb = _norm(s)
            if _norm(old_f) in nb and _norm(new_f) not in nb:
                continue
            kept.append(s)
        if kept:
            out = "".join(kept)
    return _with_contrib_prefix(src, out)


def align_peer_to_source(peer: str, src_old: str, src_new: str) -> str:
    """把关联段改到已改源段的方向：换重叠短语、删未改旧句。不写占位同步句。"""
    src = str(peer or "")
    if not src or _norm(src_old) == _norm(src_new):
        return src
    if str(src).lstrip().startswith("②贡献"):
        return _retarget_contrib_paragraph(src, src_old, src_new)
    out = rewrite_contrib_for_duty(src, src_old, src_new)
    if _norm(out) == _norm(src):
        for old_p, new_p in _duty_phrase_pairs(src_old, src_new):
            if old_p in out and new_p:
                out = out.replace(old_p, new_p)
    out = _drop_stale_sents(src, out)
    return out if str(out).strip() else src


def _align_contrib_to_duty(
    contrib_src: str, duty_src: str, chosen_duty: str, contrib_try: str = "",
) -> str:
    """②必须是跟①同向的完整贡献段；有模型稿先用，禁止「按已改方向同步」占位。"""
    prefix_m = re.match(r"(②贡献[：:])", contrib_src or "")
    prefix = prefix_m.group(1) if prefix_m else "②贡献："
    ordered = []
    if contrib_try and not _is_contrib_stub(contrib_try) and _norm(contrib_try) != _norm(contrib_src):
        ordered.append(contrib_try)
    ordered.append(contrib_src)
    best = ""
    for src in ordered:
        out = _retarget_contrib_paragraph(src, duty_src, chosen_duty)
        if _is_contrib_stub(out):
            continue
        best = out
        if _norm(out) != _norm(contrib_src) or src is contrib_try:
            break
    if best and not _is_contrib_stub(best):
        return best
    focus = _duty_focus(chosen_duty) or re.sub(r"^①职务职责[：:]", "", chosen_duty or "").strip()
    bits = []
    for s in _split_sents(contrib_src):
        t = re.sub(r"^②贡献[：:]", "", s).strip()
        if not t or _OLD_WORK_HEAD.search(t):
            continue
        if any(is_stuck_claim_sentence(o, t) for o in _split_sents(contrib_src)):
            continue
        bits.append(t)
    if bits:
        out = _retarget_contrib_paragraph(prefix + bits[0], duty_src, chosen_duty)
        if out and not _is_contrib_stub(out):
            return out
    if not focus:
        return contrib_src
    return prefix + "申报人完成" + focus + "。"


def collapse_linked_duty_edits(edits: list, app_text: str = "") -> tuple[list, list[str]]:
    """同一意见、同一条工作经历只留一条：①取改对的那份，②跟它对齐，丢掉另一套方向。"""
    issues: list[str] = []
    items = [dict(e) for e in (edits or []) if isinstance(e, dict)]
    groups: dict[tuple, list[int]] = {}
    meta: list[tuple | None] = []
    for i, e in enumerate(items):
        if e.get("conflict"):
            meta.append(None)
            continue
        find = str(e.get("find") or "")
        if "①职务职责" not in find and "②贡献" not in find:
            meta.append(None)
            continue
        cid = extract_cid(e.get("clauseId") or e.get("cid") or "") or str(e.get("clauseId") or "")
        block, hint = locate_job_duty_block(app_text, find.strip())
        if not block:
            block, hint = locate_job_duty_block(app_text, find[:40])
        if not block and "①职务职责" in find and "②贡献" in find:
            block, hint = find, str(e.get("locationHint") or "")
        if not block:
            meta.append(None)
            continue
        gk = (cid, _norm(block)[:160])
        groups.setdefault(gk, []).append(i)
        meta.append((gk, block, hint))
    skip: set[int] = set()
    replacement: dict[int, dict] = {}
    for gk, idxs in groups.items():
        if len(idxs) < 2:
            continue
        first = idxs[0]
        block = meta[first][1]
        hint = meta[first][2]
        duty_src, contrib_src = _split_duty_contrib(block)
        if not duty_src or not contrib_src:
            continue
        cands = []
        for i in idxs:
            e = items[i]
            nd, nc = _project_job_edit(
                str(e.get("find") or ""), str(e.get("replace") or ""), duty_src, contrib_src,
            )
            only = _duty_only_find(str(e.get("find") or "")) or bool(e.get("_dutyLead"))
            ch, _n = fit_change_amount(duty_src, nd)
            cands.append((i, nd, nc, only, ch))
        ones = [c for c in cands if c[3] and _norm(c[1]) != _norm(duty_src)]
        if ones:
            win = max(ones, key=lambda c: c[4])
        else:
            changed = [c for c in cands if _norm(c[1]) != _norm(duty_src)]
            if not changed:
                continue
            win = max(changed, key=lambda c: c[4])
        chosen_duty = win[1]
        if (not win[3]) and _peer_follows_source(win[2], contrib_src, duty_src, chosen_duty):
            scrubbed, _ = scrub_stuck_claim_sentences(contrib_src, win[2])
            chosen_contrib = scrubbed if scrubbed.strip() else win[2]
            dropped = _drop_stale_contrib_sents(contrib_src, chosen_contrib)
            if dropped.strip() and not _is_contrib_stub(dropped):
                chosen_contrib = dropped
            if _is_contrib_stub(chosen_contrib):
                chosen_contrib = _align_contrib_to_duty(
                    contrib_src, duty_src, chosen_duty, contrib_try=win[2],
                )
        else:
            chosen_contrib = _align_contrib_to_duty(
                contrib_src, duty_src, chosen_duty, contrib_try=win[2],
            )
        new_block = _join_duty_contrib(chosen_duty, chosen_contrib, block)
        if _norm(new_block) == _norm(block):
            continue
        keep_i = idxs[0]
        ne = dict(items[keep_i])
        we = items[win[0]]
        ne["clauseId"] = we.get("clauseId") or ne.get("clauseId")
        ne["opinion"] = we.get("opinion") or ne.get("opinion")
        ne["clause"] = we.get("clause") or ne.get("clause")
        ne["find"] = block
        ne["replace"] = new_block
        ne["opinionGemini"] = new_block
        ne["_k"] = _norm(block)[:120]
        if hint and not ne.get("locationHint"):
            ne["locationHint"] = hint
        replacement[keep_i] = ne
        for j in idxs:
            if j != keep_i:
                skip.add(j)
        issues.append("【职责贡献同改】同一工作经历多条已收成一条，②已跟①")
    out = []
    for i, e in enumerate(items):
        if i in skip:
            continue
        out.append(replacement.get(i, e))
    return out, issues


def align_related_peer_edits(edits: list, app_text: str = "") -> tuple[list, list[str]]:
    """无序号关联段：已改的那段定方向，前后核心/创新、概述后分条必须跟该方向。"""
    from .plan_link import related_peer_snippets, clip_edits_to_section_span, compact as _compact
    issues: list[str] = []
    out = [dict(e) for e in (edits or []) if isinstance(e, dict)]
    covered = [_compact(e.get("find")) for e in out if _compact(e.get("find"))]

    def _covered(snip: str) -> bool:
        k = _compact(snip)
        if not k:
            return True
        for c in covered:
            if k in c or c in k:
                return True
        return False

    extra: list[dict] = []
    for e in list(out):
        blob = str(e.get("opinion") or "") + str(e.get("clause") or "")
        find = str(e.get("find") or "")
        repl = str(e.get("replace") or "")
        if e.get("conflict") or e.get("manualFill"):
            continue
        if "①职务职责" in find or "②贡献" in find:
            continue
        if is_fit_transition_opinion(blob) and re.search(
            r"重要履历|重要经历|主要技术能力|主要专业能力|标志性成果", find
        ):
            continue
        if not find.strip() or _norm(find) == _norm(repl):
            continue
        for sib in related_peer_snippets(app_text, find):
            if _covered(sib):
                continue
            aligned = align_peer_to_source(sib, find, repl)
            if not aligned.strip() or _norm(aligned) == _norm(sib):
                continue
            if not _peer_follows_source(aligned, sib, find, repl) and _norm(aligned) == _norm(sib):
                continue
            item = dict(e)
            item["find"] = sib
            item["replace"] = aligned
            item["opinionGemini"] = aligned
            item["_k"] = _norm(sib)[:120]
            extra.append(item)
            covered.append(_compact(sib))
            issues.append("【关联同向】已按改后方向补写联动段落")
            if len(extra) >= 8:
                break
        if len(extra) >= 8:
            break
    if extra:
        extra, _ = clip_edits_to_section_span(extra)
        out.extend(extra)
    by_cid: dict[str, list[int]] = {}
    for i, e in enumerate(out):
        cid = extract_cid(e.get("clauseId") or e.get("cid") or "") or str(e.get("clauseId") or "")
        if cid and "①职务职责" not in str(e.get("find") or ""):
            by_cid.setdefault(cid, []).append(i)
    for idxs in by_cid.values():
        if len(idxs) < 2:
            continue
        scored = []
        for i in idxs:
            e = out[i]
            ch, _n = fit_change_amount(str(e.get("find") or ""), str(e.get("replace") or ""))
            scored.append((ch, i))
        scored.sort(reverse=True)
        src_i = scored[0][1]
        src = out[src_i]
        sf, sr = str(src.get("find") or ""), str(src.get("replace") or "")
        if _norm(sf) == _norm(sr):
            continue
        for _ch, i in scored[1:]:
            e = out[i]
            pf, pr = str(e.get("find") or ""), str(e.get("replace") or "")
            if _peer_follows_source(pr, pf, sf, sr):
                continue
            aligned = align_peer_to_source(pf, sf, sr)
            if not aligned.strip() or _norm(aligned) == _norm(pr):
                continue
            ne = dict(e)
            ne["replace"] = aligned
            ne["opinionGemini"] = aligned
            out[i] = ne
            issues.append("【关联同向】同意见另一段已改到已改方向")
    return out, issues


_REWRITE_Q = re.compile(
    r"合适吗|怎么会|不妥当|叙述混乱|不通顺|对口吗|语病|理顺|"
    r"改写职责|弱化.{0,8}系统研发|"
    r"专业方向不符|专业写的不对|系统优化|探测算法",
    re.I,
)
_HEAD_FMT = re.compile(
    r"^[（(]?\s*[一二三四五六七八九十0-9]{1,3}\s*[)）、.．]\s*"
)


def _clause_by_sid(clauses: list) -> dict:
    out = {}
    for c in clauses or []:
        if not isinstance(c, dict):
            continue
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        if cid:
            out[cid] = c
    return out


def locate_labeled_field(app_text: str, key: str, value: str = "") -> tuple[str, str]:
    raw = str(app_text or "")
    key = str(key or "").strip()
    if not key:
        return "", ""
    i = raw.find(key)
    if i < 0:
        return "", ""
    window = raw[i: i + 240]
    if value and value not in window:
        return "", ""
    val_line = ""
    first = window.splitlines()[0] if window else ""
    same = re.search(re.escape(key) + r"[：:\s]+(\S+)", first)
    if same:
        val_line = same.group(1).strip()
    if not val_line:
        for ln in window.splitlines()[1:]:
            s = ln.strip()
            if s:
                val_line = s
                break
    if value and value in window:
        val_line = value
    if not val_line:
        return "", ""
    j = raw.find(val_line, i)
    if j >= 0:
        find = raw[i: j + len(val_line)]
        if find.strip():
            return find, _hint_at(raw, i)
    find = key + "\n" + val_line
    return find, _hint_at(raw, i)


def locate_frontier_field(app_text: str, value: str = "脑科学") -> tuple[str, str]:
    return locate_labeled_field(app_text, "所属前沿领域", value)


def _frontier_new_value(find: str, replace: str, opinion: str) -> str:
    raw = str(replace or "").strip()
    val = re.sub(r"^所属前沿领域[：:]\s*", "", raw.splitlines()[-1] if raw else "").strip()
    val = re.sub(r"^申报人所属技术领域[：:]\s*", "", val).strip()
    val = _HEAD_FMT.sub("", val).strip()
    val = re.sub(r"[（(]光学仪器[)）]", "", val).strip()
    if val in ("所属前沿领域", "申报人所属技术领域"):
        val = ""
    old = "脑科学" if "脑科学" in (find or "") else ""
    if val and val != old and len(re.sub(r"\s+", "", val)) <= 16 and not re.search(r"[。；]", val):
        return val
    if re.search(r"光学仪器", opinion or ""):
        return "光学仪器"
    return val or "光学仪器"


def rewrite_narrative_confusion(text: str, opinion: str) -> str:
    """按「叙述混乱」四点改写①重要履历：博士毕业前置、技术创业家、创业者伊始、公司被收购。"""
    out = str(text or "")
    prefix = ""
    m = re.match(r"(①重要履历[^\n]*\n?)", out)
    if m:
        prefix = m.group(1)
        out = out[m.end():]
    if re.search(r"技术创业家", opinion) or "技术创业家" in out:
        out = out.replace("自身技术创业家与光成像专家", "光学成像领域的技术型创业者")
        out = out.replace("技术创业家", "技术型创业者")
    if re.search(r"直接写博士毕业|博士毕业于", opinion) or re.search(r"深造，获.{0,16}博士", out):
        out = re.sub(
            r"申报人是光学成像领域的技术型创业者。?曾于新加坡国立大学（QS8）深造，获光学生物成像博士学位。后继续在新加坡国立大学从事博士后研究。",
            "申报人博士毕业于新加坡国立大学，专业为光学生物成像，其后在该校从事博士后研究，现为光学成像领域的技术型创业者。",
            out,
        )
        out = re.sub(
            r"曾于新加坡国立大学（QS8）深造，获光学生物成像博士学位。后继续在新加坡国立大学从事博士后研究。",
            "申报人博士毕业于新加坡国立大学，专业为光学生物成像，其后在该校从事博士后研究。",
            out,
        )
        out = re.sub(r"^申报人是光学成像领域的技术型创业者。申报人博士毕业于", "申报人博士毕业于", out)
        if "技术型创业者" not in out and re.search(r"技术创业家|技术型创业者", opinion + text):
            out = re.sub(
                r"(其后在该校从事博士后研究。)",
                r"\1申报人为光学成像领域的技术型创业者。",
                out,
                count=1,
            )
    if re.search(r"创业者伊始", opinion) or "创业者伊始" in out:
        out = out.replace("创业者伊始", "Entrepreneur First")
    if re.search(r"被.{0,12}收购|人被收购", opinion) or re.search(
        r"担任CEO兼COO，因其.+被世界500强", out
    ):
        out = re.sub(
            r"担任CEO兼COO，因其虚拟现实技术先进后被世界500强的?META收购",
            "担任CEO兼COO；该公司因虚拟现实技术先进被世界500强META收购",
            out,
        )
    return prefix + out


def _narrative_still_broken(text: str, opinion: str) -> bool:
    if not re.search(r"叙述混乱|不通顺|语病|理顺", opinion or ""):
        return False
    if "技术创业家" in text:
        return True
    if "创业者伊始" in text:
        return True
    if re.search(r"担任CEO兼COO，因其.+被世界500强", text):
        return True
    if re.search(r"直接写博士毕业", opinion or "") and "博士毕业于" not in text:
        return True
    return False


def _ensure_gemini_replace(edit: dict) -> dict:
    item = dict(edit)
    item.pop("manualFill", None)
    item.pop("unknownReason", None)
    rep = str(item.get("replace") or "")
    gem = str(item.get("opinionGemini") or "")
    if not gem.strip() or gem.strip() == str(item.get("find") or "").strip() or "须改正文" in gem or "只改了标题" in gem:
        item["opinionGemini"] = rep
    return item


def sync_gemini_with_replace(edits: list) -> list:
    """限字/扩句/同改之后，Gemini 栏与可编辑「修改后」保持同一正文。"""
    out = []
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        item = dict(e)
        if item.get("manualFill"):
            out.append(item)
            continue
        rep = str(item.get("replace") or "")
        if rep.strip():
            item["opinionGemini"] = rep
        out.append(item)
    return out


def _realize_duty_mismatch(ne: dict, op: str, app_text: str) -> tuple[dict, str]:
    find = str(ne.get("find") or "")
    rep = str(ne.get("replace") or "")
    needles = []
    for cand in (extract_anchor(op), find[:40], find[:20]):
        c = str(cand or "").strip()
        if c and c not in needles:
            needles.append(c)
    block, hint = "", ""
    for needle in needles:
        block, hint = locate_job_duty_block(app_text, needle)
        if block:
            break
    if not block:
        return ne, ""
    duty_src, contrib_src = _split_duty_contrib(block)
    if not contrib_src:
        return ne, ""
    if str(rep).strip() and _norm(find) != _norm(rep):
        new_duty, new_contrib = _project_job_edit(find, rep, duty_src, contrib_src)
        scrubbed, _ = scrub_stuck_claim_sentences(contrib_src, new_contrib)
        if scrubbed.strip():
            new_contrib = scrubbed
    else:
        return ne, ""
    if _norm(new_contrib) == _norm(contrib_src) and _norm(new_duty) != _norm(duty_src):
        # 只有①被改写时，不把旧②拼进去
        return ne, "职责贡献" if _norm(str(ne.get("replace") or "")) != _norm(find) else ""
    new_block = _join_duty_contrib(new_duty, new_contrib, block)
    if _norm(new_block) == _norm(block):
        return ne, ""
    ne["find"] = block
    ne["replace"] = new_block
    ne["opinionGemini"] = new_block
    if hint and not ne.get("locationHint"):
        ne["locationHint"] = hint
    return _ensure_gemini_replace(ne), "职责贡献"


def _realize_one_rewrite(edit: dict, clause: dict, app_text: str) -> tuple[dict, str]:
    ne = _ensure_gemini_replace(edit)
    op = str(clause.get("opinion") or ne.get("opinion") or "")
    find = str(ne.get("find") or "")
    rep = str(ne.get("replace") or "")
    if is_duty_mismatch_opinion(op + str(ne.get("clause") or "")):
        return _realize_duty_mismatch(ne, op, app_text)
    # 只认本条意见，不用 find 里误带的「脑科学」去改别人的栏
    if re.search(r"叙述混乱|技术创业家|人被收购", op):
        needle = extract_anchor(op) or "技术创业家"
        if len(needle) < 8:
            needle = "技术创业家" if "技术创业家" in (app_text or "") else needle
        para, hint = locate_resume_narrative(app_text, needle, max_len=800)
        if not para:
            para, hint = locate_resume_narrative(app_text, "光成像专家", max_len=800)
        if para:
            candidate = ""
            _cross = any(
                k in str(rep) and k not in para
                for k in (
                    "申报人所属技术领域", "申报人技术专长", "申报人基本情况",
                    "所属前沿领域", "②主要技术能力", "③标志性成果",
                )
            )
            if (
                _norm(find) == _norm(para)
                and _norm(rep) != _norm(find)
                and not _narrative_still_broken(rep, op)
                and not _cross
            ):
                candidate = rep
            elif (
                len(rep) >= max(40, int(len(para) * 0.6))
                and not _narrative_still_broken(rep, op)
                and "技术创业家" not in rep
                and not _cross
            ):
                if para.startswith("①") and not str(rep).startswith("①"):
                    hm = re.match(r"(①重要履历[^\n]*\n?)", para)
                    candidate = (hm.group(1) if hm else "") + rep
                else:
                    candidate = rep
            else:
                candidate = rewrite_narrative_confusion(para, op)
            if _narrative_still_broken(candidate, op):
                candidate = rewrite_narrative_confusion(para, op)
            if _norm(candidate) != _norm(para):
                ne["find"] = para
                ne["replace"] = candidate
                ne["opinionGemini"] = candidate
                if hint and not ne.get("locationHint"):
                    ne["locationHint"] = hint
                return _ensure_gemini_replace(ne), "履历叙述"
    if re.search(r"生物医药|所属技术领域", op) and re.search(r"不妥当|合适吗|对口吗", op):
        loc, hint = locate_labeled_field(app_text, "申报人所属技术领域", "生物医药")
        new_val = _frontier_new_value(find, rep, op)
        if new_val in ("脑科学", "生物医药", "生物医学工程") or not new_val:
            new_val = "光学仪器" if re.search(r"光学仪器", op) else "智能光电"
        if loc:
            new_rep = "申报人所属技术领域\n" + new_val
            if _norm(loc) != _norm(new_rep):
                ne["find"] = loc
                ne["replace"] = new_rep
                ne["opinionGemini"] = new_rep
                if hint and not ne.get("locationHint"):
                    ne["locationHint"] = hint
                return _ensure_gemini_replace(ne), "技术领域"
    if re.search(r"脑科学|所属前沿领域", op) and not re.search(r"生物医药|叙述混乱|技术创业家", op):
        loc, hint = locate_frontier_field(app_text, "脑科学")
        new_val = _frontier_new_value(find, rep, op)
        if loc:
            new_rep = "所属前沿领域\n" + new_val
            if _norm(loc) != _norm(new_rep):
                ne["find"] = loc
                ne["replace"] = new_rep
                ne["opinionGemini"] = new_rep
                if hint and not ne.get("locationHint"):
                    ne["locationHint"] = hint
                if "脑科学" not in str(ne.get("clause") or ""):
                    ne["clause"] = (str(clause.get("opinion") or op).split("\n")[0].strip() or ne.get("clause"))[:80]
                return _ensure_gemini_replace(ne), "前沿领域"
        if "脑科学" in find and new_val != "脑科学":
            ne["replace"] = find.replace("脑科学", new_val, 1) if "脑科学" in find else new_val
            ne["opinionGemini"] = ne["replace"]
            if "脑科学" not in str(ne.get("clause") or ""):
                ne["clause"] = (str(clause.get("opinion") or op).split("\n")[0].strip() or ne.get("clause"))[:80]
            return _ensure_gemini_replace(ne), "前沿领域"
    return ne, ""


def realize_rewrite_question_edits(
    edits: list,
    clauses: list | None = None,
    app_text: str = "",
) -> tuple[list, list[str]]:
    """领域/叙述类疑问必须给出可写入的修改后和 Gemini 栏，禁止黄底空改。"""
    issues: list[str] = []
    by_id = _clause_by_sid(clauses or [])
    out = []
    seen = set()
    for i, e in enumerate(edits or [], 1):
        if not isinstance(e, dict):
            continue
        cid = extract_cid(e.get("clauseId") or "")
        clause = by_id.get(cid) or {}
        blob = (
            str(e.get("opinion") or "")
            + str(e.get("clause") or "")
            + str(clause.get("opinion") or "")
            + str(clause.get("clause") or "")
        )
        clause_q = bool(_REWRITE_Q.search(str(clause.get("opinion") or "") + str(clause.get("clause") or "")))
        if not _REWRITE_Q.search(blob):
            out.append(e)
            if cid and not clause_q:
                seen.add(cid)
            continue
        ne, kind = _realize_one_rewrite(e, clause or e, app_text)
        find, rep = str(ne.get("find") or ""), str(ne.get("replace") or "")
        if find and _norm(find) == _norm(rep):
            ne, kind = _realize_one_rewrite(
                {**ne, "replace": "", "opinionGemini": ""}, clause or e, app_text
            )
            find, rep = str(ne.get("find") or ""), str(ne.get("replace") or "")
        if find and str(ne.get("replace") or "").strip() and _norm(find) != _norm(rep):
            ne = _ensure_gemini_replace(ne)
            if kind:
                issues.append("【疑问改写】第 %d 条已按%s写出修改后，供核对后写入" % (i, kind))
            out.append(ne)
            if cid:
                seen.add(cid)
        # 空改不入表、不占 seen，后面按条款补写
    for c in clauses or []:
        if not isinstance(c, dict):
            continue
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        op = str(c.get("opinion") or "")
        if not cid or cid in seen:
            continue
        if not _REWRITE_Q.search(op + str(c.get("clause") or "")):
            continue
        seed = {
            "find": "",
            "replace": "",
            "clauseId": cid,
            "clause": str(c.get("clause") or ""),
            "opinion": op,
            "opName": str(c.get("opName") or ""),
            "section": str(c.get("section") or ""),
            "appNo": str(c.get("appNo") or ""),
        }
        ne, kind = _realize_one_rewrite(seed, c, app_text)
        find, rep = str(ne.get("find") or ""), str(ne.get("replace") or "")
        app = str(app_text or "")
        hit = bool(find) and (_norm(find) != _norm(rep)) and (find in app or _norm(find) in _norm(app))
        if hit:
            ne = _ensure_gemini_replace(ne)
            out.append(ne)
            issues.append("【疑问改写】%s 已按%s补出修改后，供核对后写入" % (cid, kind or "意见"))
    return out, issues


def _is_en_title_line(ln: str) -> bool:
    return bool(re.search(r"[A-Za-z]{3,}", ln)) and not bool(re.search(r"[\u4e00-\u9fff]{2,}", ln))


def _is_zh_title_line(ln: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]{2,}", ln))


def locate_pre_return_title(app_text: str, kind: str = "all", max_len: int = 160) -> tuple[str, str]:
    """按申报书抽出的行序取回国前职务栏。中间夹着的中/英行必须保留，禁止按「英+中」重排。"""
    start, end = pre_return_title_span(app_text)
    if start < 0:
        return "", ""
    block = str(app_text[start:end]).strip()
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    if not lines:
        return "", ""
    kept = [lines[0]]
    for ln in lines[1:]:
        if any(ln == s or ln.startswith(s) for s in _PRE_RETURN_VALUE_STOPS):
            break
        kept.append(ln)
    if not kept:
        return "", ""

    def upto(pred) -> list[str]:
        acc = [kept[0]]
        for ln in kept[1:]:
            acc.append(ln)
            if pred(ln):
                break
        return acc

    if kind == "en":
        acc = upto(_is_en_title_line)
        find = "\n".join(acc if len(acc) > 1 else kept)
    elif kind == "zh":
        acc = upto(_is_zh_title_line)
        find = "\n".join(acc if len(acc) > 1 else kept)
    else:
        find = "\n".join(kept)
    body = re.sub(r"\s+", "", str(app_text or ""))
    if re.sub(r"\s+", "", find) not in body:
        find = "\n".join(kept)
    return find[:max_len], _hint_at(app_text, start)


def _field_label_find(app_text: str, anchor: str, max_len: int, opinion: str = "") -> tuple[str, str]:
    if anchor not in _FIELD_LABELS and anchor not in ("项目成果", "简述个人贡献"):
        return "", ""
    if anchor.startswith("项目成果"):
        for pat in (
            r"(项目针对[^\n]{24,})",
            r"(申报人作为项目[^\n]{24,})",
            r"项目成果\s*(?:\([^\n]+\))?\s*\n[\s\S]{0,800}?(项目针对[^\n]{24,})",
        ):
            m = re.search(pat, app_text, re.M)
            if m:
                body = (m.group(1) if m.lastindex == 1 else m.group(m.lastindex)).strip()
                pos = app_text.find(body)
                return body[:max_len], _hint_at(app_text, pos if pos >= 0 else m.start())
    if anchor == "副教授":
        if _PRE_RETURN_TITLE.search(str(opinion or "")) and not _EQ_DOMESTIC.search(str(opinion or "")):
            return "", ""
        key = "相当于国内职务情况"
        i = app_text.find(key)
        if i >= 0:
            sub = app_text[i: i + 80]
            return sub.strip()[:max_len], _hint_at(app_text, i)
    return "", ""


def is_rewrite_from_book(text: str) -> bool:
    return bool(_REWRITE_FROM_BOOK.search(str(text or "")))


_PROD_NAME = re.compile(
    r"(?:新型|高(?:强度|折射率)|医用级|仿生|高性能)?"
    r"[\u4e00-\u9fffA-Za-z0-9\-]*"
    r"(?:结构胶(?:粘剂)?|光学胶|润滑涂层|胶粘剂|生物润滑涂层)"
)
_PROMO_SPAN = re.compile(
    r"(?:应用于|应用推广于|推广于|已在)[^。；\n]{6,60}"
)


def _product_name_bits(text: str) -> list[str]:
    out = []
    for m in _PROD_NAME.finditer(str(text or "")):
        s = m.group(0).strip()
        if len(s) < 4 or s in ("胶粘剂",):
            continue
        if s not in out:
            out.append(s)
        if len(out) >= 6:
            break
    return out


def _promo_bits(text: str) -> list[str]:
    out = []
    for m in _PROMO_SPAN.finditer(str(text or "")):
        s = re.sub(r"\s+", "", m.group(0).strip())
        if 8 <= len(s) <= 60 and s not in out:
            out.append(m.group(0).strip())
        if len(out) >= 3:
            break
    return out


def _rewrite_product_sentence(find: str, allowed: str) -> str:
    sent = str(find or "").strip()
    if not sent:
        return sent
    names = [n for n in _product_name_bits(allowed) if n not in sent][:3]
    promos = [p for p in _promo_bits(allowed) if p[:10] not in sent][:1]
    if not names and not promos:
        return sent
    parts = []
    if names:
        parts.append("具体产品为" + "、".join(names))
    if promos:
        parts.append(promos[0].rstrip("。"))
    extra = "，".join(parts)
    if sent.endswith("。"):
        return sent[:-1] + "。" + extra + "。"
    return sent + extra + "。"


def _product_body_ok(edit: dict, app_text: str) -> bool:
    from .edit_validate import is_heading_only_edit
    if not isinstance(edit, dict) or is_heading_only_edit(edit):
        return False
    find = str(edit.get("find") or "")
    rep = str(edit.get("replace") or "")
    if not find or _norm(find) == _norm(rep):
        return False
    if len(_norm(find)) < 24:
        return False
    app = str(app_text or "")
    if find not in app and _norm(find) not in _norm(app):
        return False
    return True


def realize_product_promo_edits(
    edits: list,
    clauses: list | None = None,
    app_text: str = "",
) -> tuple[list, list[str]]:
    """产品名称/应用推广必须改定位句正文，禁止停在章节标题。"""
    issues: list[str] = []
    app = str(app_text or "")
    by_id = _clause_by_sid(clauses or [])
    out = []
    seen = set()
    for i, e in enumerate(edits or [], 1):
        if not isinstance(e, dict):
            continue
        cid = extract_cid(e.get("clauseId") or "")
        clause = by_id.get(cid) or {}
        blob = _opinion_blob_local(e, clause)
        if not is_rewrite_from_book(blob):
            out.append(e)
            if cid:
                seen.add(cid)
            continue
        ne = dict(e)
        if _product_body_ok(ne, app):
            out.append(_ensure_gemini_replace(ne))
            if cid:
                seen.add(cid)
            continue
        op = str(clause.get("opinion") or ne.get("opinion") or "")
        sec = str(ne.get("section") or clause.get("section") or "项目")
        loc, hint = locate_anchor(app, extract_anchor(op), section=sec, opinion=op)
        if not loc or len(_norm(loc)) < 16:
            out.append(ne)
            continue
        new_rep = str(ne.get("replace") or "")
        if is_heading_only_edit_safe(ne) or _norm(new_rep) == _norm(loc) or len(_norm(new_rep)) < 24:
            new_rep = _rewrite_product_sentence(loc, app)
        if _norm(new_rep) == _norm(loc):
            new_rep = _rewrite_product_sentence(loc, app)
        if _norm(new_rep) == _norm(loc):
            out.append(ne)
            continue
        ne["find"] = loc
        ne["replace"] = new_rep
        ne["opinionGemini"] = new_rep
        if hint and not ne.get("locationHint"):
            ne["locationHint"] = hint
        out.append(_ensure_gemini_replace(ne))
        issues.append("【产品推广】第 %d 条已按标注原文改写产品名称/应用推广" % i)
        if cid:
            seen.add(cid)
    for c in clauses or []:
        if not isinstance(c, dict):
            continue
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        op = str(c.get("opinion") or "")
        if not cid or cid in seen:
            continue
        if not is_rewrite_from_book(op + str(c.get("clause") or "")):
            continue
        sec = str(c.get("section") or "项目")
        loc, hint = locate_anchor(app, extract_anchor(op), section=sec, opinion=op)
        if not loc or len(_norm(loc)) < 16:
            continue
        new_rep = _rewrite_product_sentence(loc, app)
        if _norm(new_rep) == _norm(loc):
            continue
        item = {
            "find": loc,
            "replace": new_rep,
            "clauseId": cid,
            "clause": str(c.get("clause") or ""),
            "opinion": op,
            "opinionGemini": new_rep,
            "opName": str(c.get("opName") or ""),
            "section": sec,
            "appNo": str(c.get("appNo") or ""),
            "locationHint": hint,
        }
        out.append(_ensure_gemini_replace(item))
        issues.append("【产品推广】%s 已按标注原文补出产品名称/应用推广" % cid)
    return out, issues


def _opinion_blob_local(edit: dict, clause: dict | None = None) -> str:
    c = clause or {}
    return (
        str((edit or {}).get("opinion") or "")
        + str((edit or {}).get("clause") or "")
        + str(c.get("opinion") or "")
        + str(c.get("clause") or "")
    )


def is_heading_only_edit_safe(edit: dict) -> bool:
    try:
        from .edit_validate import is_heading_only_edit
        return is_heading_only_edit(edit)
    except Exception:
        return False


def _prefer_hay(app_text: str, opinion: str, section: str) -> tuple[str, int]:
    """意见点成果转化/基本情况时，先在对应栏检索，避免短锚点命中「产业」。"""
    op = str(opinion or "")
    full = str(app_text or "")
    if re.search(r"成果转化|依托.*(?:公司|企业)转化|转化等信息|转化的公司", op):
        i = full.find("成果转化情况")
        if i >= 0:
            j = full.find("工作计划", i + 8)
            if j < 0:
                j = min(len(full), i + 2800)
            return full[i:j], i
    if re.search(r"产品名称|应用推广", op):
        i = full.find("申报人基本情况")
        if i >= 0:
            j = full.find("工作成果及业绩", i + 8)
            if j < 0:
                j = min(len(full), i + 2800)
            return full[i:j], i
    hay = _slice_section(full, section) if section else full
    off = full.find(hay) if hay and hay != full and hay in full else 0
    return hay or full, max(0, off)


def _sentence_at(app_text: str, pos: int, max_len: int = 180) -> str:
    if pos < 0 or not app_text:
        return ""
    start = max(0, pos - 220)
    chunk = app_text[start: pos + 220]
    rel = pos - start
    left = max(chunk.rfind("。", 0, rel), chunk.rfind("！", 0, rel), chunk.rfind("\n\n", 0, rel))
    rights = [x for x in (chunk.find("。", rel), chunk.find("！", rel)) if x >= 0]
    right = (min(rights) + 1) if rights else len(chunk)
    if left < 0:
        left = 0
    else:
        left += 1
    sent = re.sub(r"[ \t]+\n", "\n", chunk[left:right]).strip()
    if len(sent) > max_len:
        sent = sent[:max_len]
    return sent


def _pick_hit(text: str, needle: str, opinion: str = "") -> int:
    if not text or not needle:
        return -1
    hits = []
    i = 0
    while True:
        j = text.find(needle, i)
        if j < 0:
            break
        hits.append(j)
        i = j + 1
    if not hits:
        return -1
    if len(hits) == 1 or len(re.sub(r"\s+", "", needle)) >= 4:
        return hits[0]
    op = str(opinion or "")
    if re.search(r"转化|量产|产业化|产品", op):
        for j in reversed(hits):
            ctx = text[max(0, j - 16): j + 16]
            if any(k in ctx for k in ("量产", "转化", "产品名称", "胶粘")):
                return j
        return hits[-1]
    return hits[0]


def locate_anchor(app_text: str, anchor: str, max_len: int = 160, section: str = "", opinion: str = "") -> tuple[str, str]:
    anchor = str(anchor or "").strip()
    if not app_text:
        return "", ""
    op = str(opinion or "")
    needles: list[str] = []
    for cand in (change_needle(op), str(anchor or "").strip()):
        c = str(cand or "").strip()
        if c and c not in needles:
            needles.append(c)
    field = year_template_field(op)
    pair_duty = (
        is_duty_mismatch_opinion(op)
        or "①职务职责" in op
        or "②贡献" in op
        or any("①职务职责" in n or "②贡献" in n for n in needles)
    )
    if pair_duty:
        for needle in needles + ([anchor] if anchor and anchor not in needles else []):
            block, bh = locate_job_duty_block(app_text, needle)
            if block:
                return block, bh
    if field == "resume":
        for needle in needles:
            block, bh = locate_profile_block(app_text, needle)
            if block:
                return block, bh
            resume, rh = locate_resume_sentence(app_text, needle, max_len)
            if resume:
                return resume, rh
    if field in ("pre_zh", "pre_en") and not _EQ_DOMESTIC.search(op):
        kind = "en" if field == "pre_en" else _pre_return_title_kind(op)
        hit, hint = locate_pre_return_title(app_text, kind, max_len)
        if hit:
            return hit, hint
    if _PRE_RETURN_TITLE.search(op) and not _EQ_DOMESTIC.search(op) and field not in ("resume", "pre_zh", "pre_en"):
        hit, hint = locate_pre_return_title(app_text, _pre_return_title_kind(op), max_len)
        span_s, span_e = pre_return_title_span(app_text)
        span = app_text[span_s:span_e] if span_s >= 0 else ""
        for needle in needles:
            if needle in span and hit and (needle in hit or _norm(needle) in _norm(hit)):
                return hit, hint
            resume, rh = locate_resume_sentence(app_text, needle, max_len)
            if resume:
                return resume, rh
        if hit:
            return hit, hint
    if not anchor:
        for needle in needles:
            resume, rh = locate_resume_sentence(app_text, needle, max_len)
            if resume:
                return resume, rh
        return "", ""
    full = app_text
    hay, offset = _prefer_hay(full, opinion, section)

    if anchor.startswith("项目成果"):
        proj = _slice_section(app_text, "项目")
        hit, hint = _field_label_find(proj, anchor, max_len, opinion)
        if hit:
            return hit, hint

    def _finish(pos: int) -> tuple[str, str]:
        short = len(_norm(anchor)) < 8 or anchor in _FIELD_LABELS
        if short:
            sent = _sentence_at(full, pos, max_len)
            if sent:
                return sent, _hint_at(full, pos)
            return _expand_short_context(full, pos, anchor, max_len), _hint_at(full, pos)
        return _expand_snippet(full, pos, len(anchor), max_len), _hint_at(full, pos)

    def _search(text: str, full_pos_offset: int = 0) -> tuple[str, str]:
        pos = _pick_hit(text, anchor, opinion)
        if pos >= 0:
            return _finish(full_pos_offset + pos)
        pat = _anchor_pat(anchor)
        if pat:
            m = pat.search(text)
            if m:
                return _finish(full_pos_offset + m.start())
        return "", ""

    hit, hint = _search(hay, offset)
    if hit:
        return hit, hint
    hit, hint = _field_label_find(hay, anchor, max_len, opinion)
    if hit:
        return hit, hint
    hit, hint = _search(app_text, 0)
    if hit:
        return hit, hint
    return _field_label_find(app_text, anchor, max_len, opinion)


def _clause_section(clause: dict, app_text: str, hj: bool) -> str:
    sec = str(clause.get("section") or "其他")
    cl = str(clause.get("clause") or "")
    op = str(clause.get("opinion") or "")
    if hj or is_hj_app(app_text=app_text):
        return remap_hj_section(sec, cl, op)
    return remap_qm_section(sec, cl, op)


def _has_edit_for(clause: dict, edits: list) -> bool:
    cid = extract_cid(clause.get("cid") or clause.get("sourceId") or "")
    ck = _norm(clause.get("clause"))
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        if e.get("manualFill"):
            continue
        find, rep = str(e.get("find") or ""), str(e.get("replace") or "")
        if find and _norm(find) == _norm(rep):
            continue
        eid = extract_cid(e.get("clauseId") or "")
        if cid and eid and cid == eid:
            return True
        if ck and ck == _norm(e.get("clause")):
            return True
    return False


def _line_containing(app_text: str, needle: str) -> str:
    """短字段用所在行，避免 _sentence_at 把修改前截到窗口外。"""
    needle = str(needle or "").strip()
    if not needle or not app_text:
        return ""
    i = _pick_hit(app_text, needle)
    if i < 0:
        return ""
    start = app_text.rfind("\n", 0, i) + 1
    end = app_text.find("\n", i)
    if end < 0:
        end = min(len(app_text), i + len(needle) + 40)
    line = app_text[start:end].strip()
    return line if needle in line else ""


def apply_span_replace(find: str, before: str, after: str) -> str:
    """在定位到的原文里，把「修改前」换成「修改后」。"""
    find = str(find or "")
    b = str(before or "").strip()
    a = str(after or "").strip()
    if not find or not b or not a:
        return find
    if b in find:
        return find.replace(b, a, 1)
    b0 = b.splitlines()[0].strip()
    a0 = a.splitlines()[0].strip()
    if b0 and b0 in find and b0 != a0:
        return find.replace(b0, a0, 1)
    return find


def _swap_script_line(block: str, new: str, kind: str) -> str:
    lines = [ln for ln in str(block or "").splitlines()]
    if not lines:
        return str(new or "")
    new = str(new or "").strip()
    if not new:
        return str(block or "")

    def is_en(ln: str) -> bool:
        return bool(re.search(r"[A-Za-z]{3,}", ln)) and not bool(re.search(r"[\u4e00-\u9fff]{2,}", ln))

    def is_zh(ln: str) -> bool:
        return bool(re.search(r"[\u4e00-\u9fff]{2,}", ln))

    start = 1 if re.search(r"回国", lines[0]) else 0
    out = list(lines)
    for i in range(start, len(out)):
        if kind == "en" and is_en(out[i]):
            out[i] = new
            return "\n".join(out)
        if kind == "zh" and is_zh(out[i]):
            out[i] = new
            return "\n".join(out)
    out[-1] = new
    return "\n".join(out)


def explicit_before_after_edit(
    clause: dict,
    app_text: str,
    app_no: str = "",
    hj: bool = False,
) -> dict | None:
    """年转模板「修改前/修改后」：定位原文，直接写成对方给出的修改后。"""
    opinion = str((clause or {}).get("opinion") or "")
    blob = opinion + str((clause or {}).get("clause") or "")
    if is_identity_meta_text(blob) or is_form_instruction_text(blob) or is_before_body_fragment(blob):
        return None
    if re.search(r"工作证明", blob) and not re.search(r"【(?:申报类型|回国前职务|申报人基本情况)", blob):
        if not extract_before_after(opinion)[0]:
            return None
    before, after = extract_before_after(opinion)
    if not before or not after:
        return None
    b, a = first_changed_span(before, after)
    if not b or not a or _norm(b) == _norm(a):
        return None
    needle = change_needle(opinion) or b.splitlines()[0].strip()
    new = (a or after).splitlines()[0].strip()
    if not needle or not new or _norm(needle) == _norm(new):
        return None
    sec = _clause_section(clause or {}, app_text, hj)
    field = year_template_field(blob)
    find, hint = "", ""
    if field == "resume":
        find, hint = locate_profile_block(app_text, needle)
        if not find:
            find, hint = locate_resume_sentence(app_text, needle)
        if not find:
            find, hint = locate_anchor(app_text, needle, section=sec, opinion=opinion)
    elif field == "pre_en":
        hit, h2 = locate_pre_return_title(app_text, "en")
        if hit:
            find, hint = hit, h2
            if needle in hit:
                replace = apply_span_replace(hit, needle, new)
            else:
                replace = _swap_script_line(hit, new, "en")
            if replace and _norm(replace) != _norm(find):
                return _pack_before_after_edit(clause, find, replace, hint, app_no, sec)
        return None
    elif field == "pre_zh":
        hit, h2 = locate_pre_return_title(app_text, "zh")
        if hit:
            find, hint = hit, h2
            if needle in hit:
                replace = apply_span_replace(hit, needle, new)
            else:
                replace = _swap_script_line(hit, new, "zh")
            if replace and _norm(replace) != _norm(find):
                return _pack_before_after_edit(clause, find, replace, hint, app_no, sec)
        find, hint = locate_anchor(app_text, needle, section=sec, opinion=opinion)
    else:
        find, hint = locate_anchor(app_text, needle, section=sec, opinion=opinion)
        if not find:
            find, hint = locate_anchor(app_text, b[:80], section=sec, opinion=opinion)
    if not find:
        return None
    replace = apply_span_replace(find, needle, new)
    if _norm(replace) == _norm(find):
        replace = apply_span_replace(find, b, a)
    if _norm(replace) == _norm(find) and needle in (app_text or "") and "\n" not in needle and len(_norm(needle)) <= 24:
        line = _line_containing(app_text, needle)
        if line and needle in line:
            find, hint = line, hint or _hint_at(app_text, app_text.find(needle))
            replace = apply_span_replace(line, needle, new)
    if _norm(replace) == _norm(find):
        return None
    return _pack_before_after_edit(clause, find, replace, hint, app_no, sec)


def _pack_before_after_edit(clause: dict, find: str, replace: str, hint: str, app_no: str, sec: str) -> dict:
    cid = extract_cid((clause or {}).get("cid") or (clause or {}).get("sourceId") or "")
    opinion = str((clause or {}).get("opinion") or "")
    return {
        "find": find,
        "replace": replace,
        "clause": str((clause or {}).get("clause") or "")[:80],
        "opinion": opinion,
        "opinionGemini": replace,
        "clauseId": cid or str((clause or {}).get("cid") or ""),
        "opName": str((clause or {}).get("opName") or ""),
        "section": sec,
        "_sec": sec,
        "_k": _norm(find)[:120],
        "appNo": app_no,
        "fromBeforeAfter": True,
        "locationHint": hint,
        "findOk": True,
    }


def fill_explicit_before_after_edits(
    clauses: list,
    edits: list,
    leftovers: list,
    app_text: str,
    app_no: str = "",
    hj: bool = False,
) -> tuple[list, list, int]:
    """Gemini 漏改或仅改小标题剔除后，按意见里的修改前/修改后补写对照行。"""
    edits = list(edits or [])
    leftovers = list(leftovers or [])
    filled: set[str] = set()
    added = 0
    for c in clauses or []:
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        if _has_edit_for(c, edits):
            continue
        item = explicit_before_after_edit(c, app_text, app_no=app_no, hj=hj)
        if not item:
            continue
        if cid:
            edits = [
                e for e in edits
                if not (isinstance(e, dict) and extract_cid(e.get("clauseId") or "") == cid)
            ]
            filled.add(cid)
        edits.append(item)
        added += 1
    if not filled:
        return edits, leftovers, added
    new_lo = []
    for lv in leftovers:
        text = str(lv)
        cid = extract_cid(text)
        if not cid:
            m = re.search(r"第\s*(\d+)\s*条", text)
            if m:
                cid = "S" + str(int(m.group(1)))
        if cid and cid in filled and re.search(r"意见未覆盖|仅改小标题|已转人工复核", text):
            continue
        new_lo.append(text)
    return edits, new_lo, added


def _collect_targets(clauses: list, edits: list, leftovers: list, app_text: str = "") -> dict[str, str]:
    """clause_id -> reason"""
    out: dict[str, str] = {}
    by_id = {}
    for c in clauses or []:
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        if cid:
            by_id[cid] = c

    from .edit_validate import has_master_record, is_missing_master_opinion

    has_ms = has_master_record(app_text)

    for lv in leftovers or []:
        text = str(lv)
        if not _UNKNOWN_LO.search(text):
            continue
        cid = extract_cid(text)
        if cid:
            c = by_id.get(cid)
            blob = (str((c or {}).get("opinion") or "") + str((c or {}).get("clause") or "") + text)
            force_ms = is_missing_master_opinion(blob) and not has_ms
            if c and _has_edit_for(c, edits) and not force_ms:
                continue
            blob = (str((c or {}).get("opinion") or "") + str((c or {}).get("clause") or ""))
            if not force_ms:
                if is_rewrite_from_book(blob) or _SKIP_MANUAL_OP.search(blob) or is_identity_meta_text(blob):
                    continue
                if is_before_body_fragment(blob) or is_form_instruction_text(blob) or is_affirmation_only_opinion(blob):
                    continue
            out[cid] = text
            continue
        for cid2, c in by_id.items():
            if cid2 in out:
                continue
            blob = str(c.get("opinion") or "") + str(c.get("clause") or "")
            if _SKIP_MANUAL_OP.search(blob) or is_rewrite_from_book(blob):
                continue
            if is_identity_meta_text(blob):
                continue
            if is_before_body_fragment(blob) or is_form_instruction_text(blob) or is_affirmation_only_opinion(blob):
                continue
            if _UNKNOWN_OP.search(blob):
                out[cid2] = text

    for c in clauses or []:
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        if not cid or cid in out:
            continue
        blob = str(c.get("opinion") or "") + str(c.get("clause") or "")
        force_ms = is_missing_master_opinion(blob) and not has_ms
        if _has_edit_for(c, edits) and not force_ms:
            continue
        blob = str(c.get("opinion") or "")
        if not force_ms:
            if _SKIP_MANUAL_OP.search(blob):
                continue
            if is_identity_meta_text(blob):
                continue
            if is_before_body_fragment(blob) or is_form_instruction_text(blob) or is_affirmation_only_opinion(blob):
                continue
        if force_ms or _UNKNOWN_OP.search(blob) or _UNKNOWN_LO.search(blob):
            out[cid] = "意见涉及需核实/库内未知数据：" + " ".join(blob.split())[:120]

    return out


def _make_manual_edit(clause: dict, reason: str, app_text: str, app_no: str, hj: bool) -> dict | None:
    opinion = str(clause.get("opinion") or "")
    sec = _clause_section(clause, app_text, hj)
    anchor = extract_anchor(opinion)
    find, hint = locate_anchor(app_text, anchor, section=sec, opinion=opinion)
    if not find and anchor:
        find, hint = locate_anchor(app_text, anchor[: max(6, len(anchor) // 2)], section=sec, opinion=opinion)
    if not find:
        cl = str(clause.get("clause") or "")
        find, hint = locate_anchor(app_text, cl[:40], section=sec, opinion=opinion)
    if not find:
        return None
    cid = extract_cid(clause.get("cid") or clause.get("sourceId") or "")
    note = "【需人工补充】系统无法自动填入真实数据，请在「修改后」栏改写。原因：" + str(reason)[:180]
    replace = find
    before, after = extract_before_after(opinion)
    if before and after:
        b, a = first_changed_span(before, after)
        swapped = apply_span_replace(find, change_needle(opinion) or b, (a or after).splitlines()[0].strip() if after else "")
        if swapped and _norm(swapped) != _norm(find):
            replace = swapped
            note = (a or after).splitlines()[0].strip() or note
    return {
        "find": find,
        "replace": replace,
        "clause": str(clause.get("clause") or "")[:80],
        "opinion": opinion,
        "opinionGemini": note if replace == find else replace,
        "clauseId": cid or str(clause.get("cid") or ""),
        "opName": str(clause.get("opName") or ""),
        "section": sec,
        "_sec": sec,
        "appNo": app_no,
        "manualFill": replace == find,
        "locationHint": hint,
        "unknownReason": str(reason)[:240],
    }


def promote_unknown_to_manual_edits(
    clauses: list,
    edits: list,
    leftovers: list,
    app_text: str,
    app_no: str = "",
    hj: bool = False,
) -> tuple[list, list, int]:
    """将含未知信息的意见转为计划表人工行；返回 (edits, leftovers, 新增条数)。"""
    edits = list(edits or [])
    leftovers = list(leftovers or [])
    targets = _collect_targets(clauses, edits, leftovers, app_text)
    if not targets:
        return edits, leftovers, 0

    by_id = {}
    for c in clauses or []:
        cid = extract_cid(c.get("cid") or c.get("sourceId") or "")
        if cid:
            by_id[cid] = c

    promoted: set[str] = set()
    added = 0
    for cid, reason in targets.items():
        clause = by_id.get(cid)
        if not clause:
            continue
        if any(extract_cid(e.get("clauseId") or "") == cid and e.get("manualFill") for e in edits):
            continue
        item = _make_manual_edit(clause, reason, app_text, app_no, hj)
        if not item:
            continue
        edits = [
            e for e in edits
            if not (
                isinstance(e, dict)
                and extract_cid(e.get("clauseId") or "") == cid
                and not e.get("manualFill")
            )
        ]
        edits.append(item)
        promoted.add(cid)
        added += 1

    if not promoted:
        return edits, leftovers, 0

    new_lo: list[str] = []
    for lv in leftovers:
        text = str(lv)
        cid = extract_cid(text)
        if cid and cid in promoted:
            new_lo.append("【已转人工复核·" + cid + "】已在计划表定位原文（黄底行），请在「修改后」栏补充")
            continue
        new_lo.append(text)
    return edits, new_lo, added
