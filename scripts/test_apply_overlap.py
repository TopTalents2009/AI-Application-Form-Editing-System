# -*- coding: utf-8 -*-
"""重叠「回国前职务」中文/英文条写入时不得因先改中文而打掉英文锚点。"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from apply_edits import apply_file
from docx import Document
from docx.oxml.ns import qn


def _cell_texts(path):
    doc = Document(path)
    paras = list(doc.element.body.iter(qn("w:p")))
    return ["".join(t.text or "" for t in p.iter(qn("w:t"))) for p in paras]


def test_pre_return_title_zh_en_both_land():
    fd, src = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    out = src + ".out.docx"
    bak = src + ".bak.docx"
    try:
        doc = Document()
        table = doc.add_table(rows=1, cols=4)
        table.cell(0, 0).text = "回国(来华)前职务"
        table.cell(0, 1).text = "功率芯片应用工程师"
        table.cell(0, 2).text = "Power Die Applications Engineer"
        table.cell(0, 3).text = "用人单位名称"
        doc.save(src)
        edits = [
            {
                "find": "回国(来华)前职务\n功率芯片应用工程师",
                "replace": "回国(来华)前职务\n首席功率芯片应用工程师",
            },
            {
                "find": "回国(来华)前职务\n功率芯片应用工程师\nPower Die Applications Engineer",
                "replace": "回国(来华)前职务\n功率芯片应用工程师\nChief Power Die Applications Engineer",
            },
            {
                "find": "回国(来华)前职务\n功率芯片应用工程师\nPower Die Applications Engineer",
                "replace": "回国(来华)前职务\n首席功率芯片应用工程师\nPower Die Applications Engineer",
            },
        ]
        results = apply_file(src, out, bak, edits)
        assert all(str(r.get("status") or "").startswith("hit") for r in results), results
        joined = "\n".join(_cell_texts(out))
        assert "首席功率芯片应用工程师" in joined, joined
        assert "Chief Power Die Applications Engineer" in joined, joined
        assert "功率芯片应用工程师" not in joined.replace("首席功率芯片应用工程师", ""), joined
        print("overlap zh+en both land ok", [r["status"] for r in results])
    finally:
        for p in (src, out, bak):
            try:
                os.remove(p)
            except OSError:
                pass


def test_23921_does_not_copy_english_into_zh_cell():
    """副高条把中文换成英文后，不得 twin 把 Chief Engineer 拷进中文格。"""
    fd, src = tempfile.mkstemp(suffix=".docx")
    os.close(fd)
    out = src + ".out.docx"
    bak = src + ".bak.docx"
    try:
        doc = Document()
        table = doc.add_table(rows=1, cols=3)
        table.cell(0, 0).text = "回国（来华）前职务"
        table.cell(0, 1).text = "高级专家"
        table.cell(0, 2).text = "Senior Specialist"
        doc.save(src)
        edits = [
            {
                "find": "回国（来华）前职务\n高级专家",
                "replace": "回国（来华）前职务\n首席工程师",
            },
            {
                "find": "回国（来华）前职务\n高级专家\nSenior Specialist",
                "replace": "回国（来华）前职务\n高级专家\nChief Engineer",
            },
            {
                "find": "回国（来华）前职务\n高级专家\nSenior Specialist",
                "replace": "回国（来华）前职务\n首席工程师\nSenior Specialist",
            },
            {
                "find": "回国（来华）前职务\n高级专家\nSenior Specialist",
                "replace": "回国（来华）前职务\nSenior Specialist\nSenior Specialist",
            },
        ]
        results = apply_file(src, out, bak, edits)
        assert all(str(r.get("status") or "").startswith("hit") for r in results), results
        texts = _cell_texts(out)
        joined = "\n".join(texts)
        assert "首席工程师" in joined, joined
        assert "Chief Engineer" in joined, joined
        zh = next(t for t in texts if "首席" in t or t in ("高级专家", "Senior Specialist", "Chief Engineer"))
        assert "首席工程师" in zh, texts
        assert zh.strip() != "Chief Engineer", texts
        print("23921 script-preserve ok", texts)
    finally:
        for p in (src, out, bak):
            try:
                os.remove(p)
            except OSError:
                pass


if __name__ == "__main__":
    test_pre_return_title_zh_en_both_land()
    test_23921_does_not_copy_english_into_zh_cell()
    print("ALL OK")
