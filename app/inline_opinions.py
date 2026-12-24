# -*- coding: utf-8 -*-
"""从申报书标注栏（Word 批注 / Excel 批注 / PDF 批注）抽出修改意见。"""
from __future__ import annotations
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NO_OPINION_MSG = "未找到修改意见"
INLINE_OP_NAME = "申报书标注意见.txt"
_MARK = re.compile(r"^<<<标注\s+\d+>>>", re.M)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WORD_EXT = {".docx", ".docm", ".wps"}
EXCEL_EXT = {".xlsx", ".xlsm"}
PDF_EXT = {".pdf"}

# 点在表头上的批注 = 该列每一行都要改
COL_HEADERS = (
    "申报人角色和任务", "项目成果", "简述个人贡献", "角色与贡献",
    "经费总额", "完成人排序", "发表载体", "作者排序",
)
_COL_ALL = re.compile(r"这一栏|本栏|该栏|每一项|各项|全部条目|每一行")


def _local(tag: str) -> str:
    return tag.split("}")[-1] if tag else ""


def _w_id(el) -> str:
    return str(el.get(W + "id") or el.get("id") or "")


def _para_text(pnode) -> str:
    parts = []
    for node in pnode.iter():
        name = _local(node.tag)
        if name == "t":
            parts.append(node.text or "")
        elif name in ("br", "cr"):
            parts.append("\n")
        elif name == "tab":
            parts.append("\t")
    return "".join(parts)


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def is_column_header(text: str) -> str:
    """若文本是已知列表头，返回规范表头，否则空串。"""
    c = _compact(text)
    if not c or len(c) > 24:
        return ""
    for h in COL_HEADERS:
        if c == _compact(h) or c.endswith(_compact(h)):
            return h
    return ""


def is_column_wide_opinion(opinion: str, anchor: str = "") -> bool:
    """批注针对整列（「这一栏」或标注原文就是表头）。"""
    if _COL_ALL.search(str(opinion or "")):
        return True
    return bool(is_column_header(anchor))


def count_project_rows(app_text: str) -> int:
    """工作成果及业绩表的项目条数（用于「这一栏」必须逐项改）。"""
    raw = str(app_text or "")
    start = raw.find("工作成果及业绩")
    if start < 0:
        start = raw.find("四、工作成果")
    if start < 0:
        return 0
    end = -1
    for mark in ("五、代表性", "五、技术专长", "代表性论著", "六、工作计划"):
        end = raw.find(mark, start + 8)
        if end > start:
            break
    chunk = raw[start:end if end > start else min(len(raw), start + 14000)]
    n = 0
    for m in re.finditer(r"(?m)^[ \t]*(\d{1,2})[ \t]*$", chunk):
        nxt = chunk[m.end(): m.end() + 120]
        if re.search(r"20\d{2}", nxt):
            n += 1
    if n >= 2:
        return n
    n2 = len(re.findall(r"(?m)^[ \t]*\d{1,2}[ \t]+\d{4}[.\-/]", chunk))
    return n2 if n2 >= 2 else n


def _cell_text(tc) -> str:
    return " ".join(_para_text(p).strip() for p in tc.iter(W + "p") if _para_text(p).strip())


def _anchor_too_short(s: str) -> bool:
    """点选/末字批注只有「产」「16MPa」时，改用所在段落，避免定位到「产业」。"""
    n = re.sub(r"\s+", "", str(s or ""))
    if not n:
        return True
    if len(n) <= 4:
        return True
    if len(n) <= 8 and re.fullmatch(r"[\d.]+[A-Za-zμµ%]{0,4}", n):
        return True
    return False


def _word_ref_anchors(doc) -> dict[str, dict]:
    """WPS/Word 点批注只有 commentReference、没有 commentRange 时，用所在单元格/段落当锚点。"""
    parent = {c: p for p in doc.iter() for c in list(p)}

    def ancestors(el):
        out = []
        cur = el
        while cur in parent:
            cur = parent[cur]
            out.append(cur)
        return out

    found: dict[str, dict] = {}
    for el in doc.iter():
        if _local(el.tag) != "commentReference":
            continue
        cid = _w_id(el)
        if not cid or cid in found:
            continue
        ancs = ancestors(el)
        pnode = next((a for a in ancs if _local(a.tag) == "p"), None)
        tc = next((a for a in ancs if _local(a.tag) == "tc"), None)
        para = re.sub(r"\s+", " ", _para_text(pnode)).strip() if pnode is not None else ""
        cell = re.sub(r"\s+", " ", _cell_text(tc)).strip() if tc is not None else ""
        header = is_column_header(para) or is_column_header(cell[:40])
        if len(para) >= 6:
            anchor = para
        elif cell:
            anchor = cell
        else:
            anchor = para
        found[cid] = {
            "anchor": anchor[:240],
            "column": header,
            "scope": "column" if header else "",
        }
    return found


def _word_comments(path: Path) -> list[dict]:
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if "word/comments.xml" not in names:
                return []
            comments_root = ET.fromstring(z.read("word/comments.xml"))
            doc = None
            if "word/document.xml" in names:
                doc = ET.fromstring(z.read("word/document.xml"))
    except Exception:
        return []

    items = []
    by_id = {}
    for c in comments_root:
        if _local(c.tag) != "comment":
            continue
        cid = _w_id(c)
        body = "\n".join(_para_text(p).strip() for p in c.iter(W + "p") if _para_text(p).strip())
        body = re.sub(r"[ \t]+\n", "\n", body).strip()
        if not body:
            continue
        rec = {
            "id": cid,
            "author": str(c.get(W + "author") or "").strip(),
            "text": body,
            "anchor": "",
        }
        by_id[cid] = rec
        items.append(rec)
    if not items or doc is None:
        return items

    active: dict[str, list[str]] = {}
    for el in doc.iter():
        name = _local(el.tag)
        if name == "commentRangeStart":
            cid = _w_id(el)
            if cid in by_id:
                active[cid] = active.get(cid) or []
        elif name == "commentRangeEnd":
            cid = _w_id(el)
            buf = active.pop(cid, None)
            if buf is not None and cid in by_id and not by_id[cid]["anchor"]:
                by_id[cid]["anchor"] = "".join(buf)
        elif name == "t" and el.text and active:
            for buf in active.values():
                buf.append(el.text)
        elif name in ("br", "cr") and active:
            for buf in active.values():
                buf.append("\n")
        elif name == "tab" and active:
            for buf in active.values():
                buf.append("\t")
    for cid, buf in active.items():
        if cid in by_id and not by_id[cid]["anchor"]:
            by_id[cid]["anchor"] = "".join(buf)
    refs = _word_ref_anchors(doc)
    for rec in items:
        rec["anchor"] = re.sub(r"\s+", " ", rec.get("anchor") or "").strip()
        extra = refs.get(str(rec.get("id") or "")) or {}
        para = str(extra.get("anchor") or "").strip()
        if para and (not rec["anchor"] or _anchor_too_short(rec["anchor"])):
            rec["anchor"] = para
        if extra.get("column"):
            rec["column"] = extra["column"]
            rec["scope"] = "column"
        elif is_column_header(rec.get("anchor") or ""):
            rec["column"] = is_column_header(rec.get("anchor") or "")
            rec["scope"] = "column"
    return items


def _excel_comments(path: Path) -> list[dict]:
    path = Path(path)
    try:
        from openpyxl import load_workbook
    except ImportError:
        return []
    try:
        wb = load_workbook(path, data_only=False, read_only=False, keep_vba=False)
    except Exception:
        return []
    items = []
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    cmt = getattr(cell, "comment", None)
                    if cmt is None:
                        continue
                    body = str(getattr(cmt, "text", "") or "").strip()
                    if not body:
                        continue
                    author = str(getattr(cmt, "author", "") or "").strip()
                    if author and body.startswith(author):
                        rest = body[len(author):].lstrip(":\n")
                        if rest:
                            body = rest
                    val = cell.value
                    if val is None:
                        anchor = ""
                    elif isinstance(val, float) and val == int(val):
                        anchor = str(int(val))
                    else:
                        anchor = str(val).strip()
                    items.append({
                        "id": ws.title + "!" + str(cell.coordinate),
                        "author": author,
                        "text": body,
                        "anchor": re.sub(r"\s+", " ", anchor)[:240],
                    })
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return items


def _pdf_comments(path: Path) -> list[dict]:
    """抽出 PDF 批注（高亮/便签）。转换 Word 后批注常丢失，需从原 PDF 读。"""
    path = Path(path)
    try:
        import pymupdf as fitz
    except ImportError:
        return []
    try:
        doc = fitz.open(path)
    except Exception:
        return []
    items = []
    try:
        for pi, page in enumerate(doc, 1):
            annots = page.annots() or []
            for i, annot in enumerate(annots):
                try:
                    info = annot.info or {}
                except Exception:
                    info = {}
                body = str(info.get("content") or info.get("subject") or "").strip()
                if not body:
                    continue
                author = str(info.get("title") or info.get("author") or "").strip()
                if author and body.startswith(author):
                    rest = body[len(author):].lstrip(":\n")
                    if rest:
                        body = rest
                anchor = ""
                try:
                    rect = annot.rect
                    clip = fitz.Rect(rect.x0 - 8, rect.y0 - 18, rect.x1 + 80, rect.y1 + 18)
                    nearby = page.get_text("text", clip=clip) or ""
                    anchor = re.sub(r"\s+", " ", nearby).strip()[:240]
                except Exception:
                    anchor = ""
                rec = {
                    "id": "p" + str(pi) + "-" + str(i),
                    "author": author,
                    "text": body,
                    "anchor": anchor,
                }
                header = is_column_header(anchor) or is_column_header(body)
                if header:
                    rec["column"] = header
                    rec["scope"] = "column"
                items.append(rec)
    finally:
        try:
            doc.close()
        except Exception:
            pass
    return items


_RED_EXACT = {
    "FF0000", "FF00", "C00000", "E00000", "FF3333", "F00000", "FF0101", "FF0001",
}
_RED_CUE = re.compile(
    r"合适吗|怎么会|不妥当|叙述混乱|不通顺|对口吗|语病|请将|改为|修改|"
    r"参考.{0,8}表述|参考一下|这样表述|表述参考|建议|缺少|不符|疑问|翻译|"
    r"不能用|不能强调|整段|不合适|有问题|空档|是啥|什么\？|啥\？"
)
_RED_Q = re.compile(r"[？?！!]")
_RED_DUTY = re.compile(r"^[①②③④⑤⑥⑦⑧⑨⑩]?(职务职责|贡献)[：:]")


def _color_val(run) -> str:
    rpr = run.find(W + "rPr")
    if rpr is None:
        return ""
    c = rpr.find(W + "color")
    if c is None:
        return ""
    return (c.get(W + "val") or c.get("val") or "").upper().strip()


def _is_red_run(run) -> bool:
    val = _color_val(run)
    if not val or val in ("AUTO", "000000", "000"):
        return False
    if val in _RED_EXACT:
        return True
    if len(val) == 6 and all(ch in "0123456789ABCDEF" for ch in val):
        rr, gg, bb = int(val[0:2], 16), int(val[2:4], 16), int(val[4:6], 16)
        return rr >= 0xC0 and gg <= 0x48 and bb <= 0x48
    return False


def _run_text(run) -> str:
    parts = []
    for node in run.iter():
        name = _local(node.tag)
        if name == "t":
            parts.append(node.text or "")
        elif name in ("br", "cr"):
            parts.append("\n")
        elif name == "tab":
            parts.append("\t")
    return "".join(parts)


def _parent_map(root) -> dict:
    return {c: p for p in root.iter() for c in list(p)}


def _cell_of(el, parents: dict):
    cur = el
    while cur in parents:
        cur = parents[cur]
        if _local(cur.tag) == "tc":
            return cur
    return None


def _trim_anchor(s: str) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    if len(s) <= 160:
        return s
    s = s[-160:]
    i = s.find(" ")
    if 0 < i < 40:
        s = s[i + 1:]
    return s.strip()


def classify_red_span(text: str) -> str:
    """opinion=夹注/改写/用词补丁；highlight=整段涂红的原文；skip=单词涂红。"""
    raw = str(text or "").strip()
    if not raw:
        return "skip"
    compact = re.sub(r"\s+", "", raw)
    inner = compact.strip("（）()")
    wrapped = (
        (raw.startswith("（") or raw.startswith("("))
        and (raw.endswith("）") or raw.endswith(")"))
    )
    if _RED_CUE.search(raw) or _RED_Q.search(raw):
        return "opinion"
    if wrapped and inner:
        return "opinion"
    if _RED_DUTY.match(compact):
        return "highlight"
    if len(inner) >= 80 and not wrapped:
        return "highlight"
    if len(inner) <= 8 and not wrapped:
        return "skip"
    if len(inner) >= 24:
        return "highlight"
    return "skip"


def _load_document_xml(path: Path):
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as z:
            if "word/document.xml" not in z.namelist():
                return None
            return ET.fromstring(z.read("word/document.xml"))
    except Exception:
        return None


def _iter_red_spans(root) -> list[dict]:
    parents = _parent_map(root)
    cell_black: dict[int, str] = {}
    last_black = ""
    out: list[dict] = []
    for p in root.iter(W + "p"):
        runs = [r for r in p.iter(W + "r") if _run_text(r)]
        if not runs:
            continue
        tc = _cell_of(p, parents)
        key = id(tc) if tc is not None else id(p)
        groups: list[tuple[bool, list]] = []
        for r in runs:
            red = _is_red_run(r)
            if groups and groups[-1][0] == red:
                groups[-1][1].append(r)
            else:
                groups.append((red, [r]))
        para_black = ""
        for red, rs in groups:
            chunk = "".join(_run_text(r) for r in rs)
            if not red:
                para_black += chunk
                cell_black[key] = (cell_black.get(key) or "") + chunk
                last_black = cell_black[key]
                continue
            kind = classify_red_span(chunk)
            if para_black.strip():
                anchor = para_black
            else:
                anchor = cell_black.get(key) or last_black
            rec = {
                "text": chunk.strip(),
                "anchor": _trim_anchor(anchor),
                "kind": kind,
                "runs": rs,
            }
            out.append(rec)
            if kind == "highlight":
                cell_black[key] = (cell_black.get(key) or "") + chunk
                last_black = cell_black[key]
                para_black += chunk
    return out


def extract_red_comment_items(path: Path) -> list[dict]:
    """从正文 FF0000 连续 run 抽出夹注/改写（不抽整段涂红的原文）。"""
    root = _load_document_xml(path)
    if root is None:
        return []
    items = []
    for i, span in enumerate(_iter_red_spans(root), 1):
        if span.get("kind") != "opinion":
            continue
        body = str(span.get("text") or "").strip()
        if not body:
            continue
        items.append({
            "id": "red-" + str(i),
            "author": "",
            "text": body,
            "anchor": str(span.get("anchor") or "").strip(),
            "source": "red",
        })
    return items


def maybe_rewrite_red_opinion_txt(src: Path, txt_path: Path) -> int:
    """意见 Word 若是申报书正文嵌红字夹注，改写成 <<<标注>>> 条款。无红字则不动。"""
    src = Path(src)
    txt_path = Path(txt_path)
    if src.suffix.lower() not in WORD_EXT:
        return 0
    if _word_comments(src):
        return 0
    items = extract_red_comment_items(src)
    if len(items) < 2:
        return 0
    raw = ""
    if txt_path.is_file():
        try:
            raw = txt_path.read_text(encoding="utf-8")
        except Exception:
            raw = ""
    try:
        from .matcher import is_app_content
        app_like = is_app_content(raw)
    except Exception:
        app_like = False
    if not app_like:
        return 0
    text = format_inline_opinions(items)
    if not text:
        return 0
    txt_path.write_text(text, encoding="utf-8")
    return len(items)


def _write_document_xml(path: Path, root) -> None:
    path = Path(path)
    data = ET.tostring(root, encoding="utf-8")
    if not data.startswith(b"<?xml"):
        data = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + data
    tmp = path.with_name(path.name + ".redstrip.tmp")
    with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(tmp, "w") as zout:
        for item in zin.infolist():
            payload = data if item.filename == "word/document.xml" else zin.read(item.filename)
            zout.writestr(item, payload)
    tmp.replace(path)


def word_text_skipping_red_opinions(path: Path) -> str:
    """申报书纯文本：跳过夹注红字，保留整段涂红的原文。"""
    root = _load_document_xml(path)
    if root is None:
        return ""
    lines = []
    for p in root.iter(W + "p"):
        runs = [r for r in p.iter(W + "r") if _run_text(r)]
        if not runs:
            continue
        groups: list[tuple[bool, list]] = []
        for r in runs:
            red = _is_red_run(r)
            if groups and groups[-1][0] == red:
                groups[-1][1].append(r)
            else:
                groups.append((red, [r]))
        parts = []
        for red, rs in groups:
            chunk = "".join(_run_text(x) for x in rs)
            if red and classify_red_span(chunk) == "opinion":
                continue
            parts.append(chunk)
        t = "".join(parts).strip()
        if t:
            lines.append(t)
    return "\n".join(lines)


def strip_red_opinion_runs(path: Path) -> int:
    """从工作稿去掉夹注红字，保留整段涂红的原文。失败返回 0。"""
    path = Path(path)
    root = _load_document_xml(path)
    if root is None:
        return 0
    parents = _parent_map(root)
    n = 0
    for span in _iter_red_spans(root):
        if span.get("kind") != "opinion":
            continue
        for r in span.get("runs") or []:
            parent = parents.get(r)
            if parent is None:
                continue
            try:
                parent.remove(r)
                n += 1
            except (ValueError, TypeError):
                continue
    if n <= 0:
        return 0
    try:
        _write_document_xml(path, root)
    except Exception:
        return 0
    return n


def extract_comment_items(path: Path) -> list[dict]:
    path = Path(path)
    ext = path.suffix.lower()
    if ext in WORD_EXT:
        return _word_comments(path)
    if ext in EXCEL_EXT:
        return _excel_comments(path)
    if ext in PDF_EXT:
        return _pdf_comments(path)
    return []


def merge_comment_items(*groups: list) -> list[dict]:
    """合并 PDF/Word 批注，按正文去重（保留锚点更完整的一条）。"""
    out: list[dict] = []
    seen: dict[str, int] = {}
    for group in groups:
        for rec in group or []:
            body = _compact(rec.get("text") or "")
            if not body:
                continue
            if body in seen:
                i = seen[body]
                if len(str(rec.get("anchor") or "")) > len(str(out[i].get("anchor") or "")):
                    out[i] = rec
                continue
            seen[body] = len(out)
            out.append(rec)
    return out


def format_inline_opinions(items: list[dict]) -> str:
    lines = []
    n = 0
    for rec in items or []:
        body = str(rec.get("text") or "").strip()
        if not body:
            continue
        n += 1
        lines.append("<<<标注 " + str(n) + ">>>")
        lines.append(str(n) + ". " + body)
        anchor = str(rec.get("anchor") or "").strip()
        if anchor:
            lines.append("标注原文：" + anchor)
        col = str(rec.get("column") or "") or is_column_header(anchor)
        if rec.get("scope") == "column" or col:
            lines.append("适用范围：本栏（" + (col or "该列") + "）全部条目，须逐项各改一条")
        lines.append("")
    return "\n".join(lines).strip()


def extract_inline_opinion_text(path: Path) -> tuple[str, int]:
    items = extract_comment_items(path)
    if not items:
        items = extract_red_comment_items(path)
    text = format_inline_opinions(items)
    n = len(re.findall(r"^<<<标注\s+\d+>>>", text, re.M)) if text else 0
    return text, n


def split_inline_units(text: str) -> list[str]:
    s = str(text or "").strip()
    if not s or not _MARK.search(s):
        return []
    parts = _MARK.split(s)
    out = []
    for p in parts:
        t = p.strip()
        if t:
            out.append(t)
    return out
