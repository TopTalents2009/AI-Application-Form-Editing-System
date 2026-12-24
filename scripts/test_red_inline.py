# -*- coding: utf-8 -*-
"""正文红字夹注抽取：附加功能，不替代 Word 批注栏。"""
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.inline_opinions import (
    classify_red_span,
    extract_comment_items,
    extract_inline_opinion_text,
    extract_red_comment_items,
    maybe_rewrite_red_opinion_txt,
    split_inline_units,
    strip_red_opinion_runs,
    word_text_skipping_red_opinions,
)


def test_classify_red_span():
    assert classify_red_span("（依托企业是光学仪器方向，脑科学合适吗？）") == "opinion"
    assert classify_red_span("（申报人）") == "opinion"
    assert classify_red_span("（使）") == "opinion"
    assert classify_red_span("鲁棒性") == "skip"
    assert classify_red_span(
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。"
    ) == "highlight"
    print("classify_red_span ok")


def test_word_comments_unchanged():
    p = ROOT / "tasks" / "1a0bd6ec56f-d75c3a" / "input" / "冶金园-BAL MUKUND DHAR-修订.docx"
    if not p.exists():
        print("skip word comments: file missing")
        return
    items = extract_comment_items(p)
    assert len(items) >= 9, len(items)
    text, n = extract_inline_opinion_text(p)
    assert n >= 9, n
    assert "标志性成果含相关的技术" in text
    assert "<<<标注" in text
    print("word comments unchanged ok", n)


def test_yuying_red_extract():
    p = ROOT / "tasks" / "1a18538f046-7e4207" / "input"
    files = list(p.glob("*260402*.docx"))
    if not files:
        print("skip yuying red: file missing")
        return
    src = files[0]
    comments = extract_comment_items(src)
    assert comments == [], comments
    items = extract_red_comment_items(src)
    blob = "\n".join(it["text"] for it in items)
    expect = [
        "脑科学合适吗",
        "生物医药显然不妥当",
        "叙述混乱",
        "不能用",
        "参考以下表述适当修改",
        "缺少硕士",
        "怎么会去做系统研发",
        "专业方向不符",
        "创业先行者",
        "鲁棒性是啥",
        "没有提到是什么产业方向",
        "柯里姆",
        "不能强调和突出系统",
        "英科人工智能",
        "这样表述参考一下",
    ]
    missing = [s for s in expect if s not in blob]
    assert not missing, (missing, blob[:500], len(items))
    assert "远程病人监护系统" not in blob
    assert any(it["anchor"] and "脑科学" in it["anchor"] for it in items)
    units = split_inline_units(extract_inline_opinion_text(src)[0])
    assert len(units) == len(items)
    print("yuying red extract ok", len(items))


def test_rewrite_and_strip():
    p = ROOT / "tasks" / "1a18538f046-7e4207" / "input"
    files = list(p.glob("*260402*.docx"))
    if not files:
        print("skip rewrite/strip: file missing")
        return
    src = files[0]
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        copy = td / src.name
        shutil.copyfile(src, copy)
        fake_txt = td / "op.txt"
        real_txt = list((ROOT / "tasks" / "1a18538f046-7e4207" / "work" / "txt").glob("*260402*.txt"))
        if real_txt:
            shutil.copyfile(real_txt[0], fake_txt)
        else:
            fake_txt.write_text(
                "申报书\n(青年人才)\n一、基本信息\n二、主要学历\n三、工作经历\n"
                + ("申报人基本情况 工作成果及业绩 用人单位情况及承诺\n" * 120),
                encoding="utf-8",
            )
        n = maybe_rewrite_red_opinion_txt(copy, fake_txt)
        assert n >= 10, n
        raw = fake_txt.read_text(encoding="utf-8")
        assert "<<<标注 1>>>" in raw
        assert "脑科学合适吗" in raw
        cleaned = word_text_skipping_red_opinions(copy)
        assert "脑科学" in cleaned
        assert "合适吗" not in cleaned
        assert "生物医药显然不妥当" not in cleaned
        n_strip = strip_red_opinion_runs(copy)
        assert n_strip > 0, n_strip
        after = word_text_skipping_red_opinions(copy)
        assert "合适吗" not in after
        assert "脑科学" in after
    print("rewrite and strip ok", n, n_strip)


def test_normal_opinion_file_not_rewritten():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        txt = td / "op.txt"
        body = "1. 请补充论文\n2. 请修改工作计划\n"
        txt.write_text(body, encoding="utf-8")
        n = maybe_rewrite_red_opinion_txt(td / "missing.docx", txt)
        assert n == 0
        assert txt.read_text(encoding="utf-8") == body
    print("normal opinion file not rewritten ok")


if __name__ == "__main__":
    test_classify_red_span()
    test_word_comments_unchanged()
    test_yuying_red_extract()
    test_rewrite_and_strip()
    test_normal_opinion_file_not_rewritten()
    print("all red-inline tests ok")
