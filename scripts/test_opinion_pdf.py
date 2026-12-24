# -*- coding: utf-8 -*-
"""意见 PDF：有文本层抽文本层，图片型走 OCR。"""
from __future__ import annotations
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pymupdf

from app.opinion_extract import ALLOWED_OPINION_EXT, ensure_txt, is_opinion_ext
from app.pdf_app import extract_opinion_pdf_to_text, pdf_kind, pdf_text_layer_usable
from app.wecom_cases import classify_file

OPINION_BODY = "1. 请补充护照有效期并改单位名称。"


def _digital_pdf(path: Path, text: str) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontname="china-s", fontsize=12)
    doc.save(path)
    doc.close()


def _image_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), 0)
    page.insert_image(page.rect, pixmap=pix)
    doc.save(path)
    doc.close()


def test_pdf_is_opinion_ext():
    assert ".pdf" in ALLOWED_OPINION_EXT
    assert is_opinion_ext("修改意见.pdf")
    assert classify_file("张三修改意见.pdf") == "opinion"
    print("pdf allowed ok")


def test_text_layer_short_opinion_not_app_scanned():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "op.pdf"
        _digital_pdf(p, OPINION_BODY)
        usable, full = pdf_text_layer_usable(p)
        assert usable, (usable, full)
        assert "护照有效期" in full
        # 意见字数远低于申报书 MIN_CJK=800，申报书口径会当成扫描件
        assert pdf_kind(p) == "scanned"
        print("text layer usable ok")


def test_extract_text_layer_skips_ocr():
    called = {"n": 0}

    async def fake_ocr(*_a, **_k):
        called["n"] += 1
        raise AssertionError("text-layer PDF must not OCR")

    import app.pdf_app as pdf_app
    old = pdf_app.ocr_scanned_pdf_to_text
    pdf_app.ocr_scanned_pdf_to_text = fake_ocr
    try:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "意见.pdf"
            dst = Path(td) / "意见.txt"
            _digital_pdf(src, "1. 论文需补充影响因子，并核对英文名。")
            engine = asyncio.run(extract_opinion_pdf_to_text(src, dst))
            assert engine == "text-layer"
            assert called["n"] == 0
            text = dst.read_text(encoding="utf-8")
            assert "影响因子" in text
            assert "英文名" in text
            print("extract text-layer ok")
    finally:
        pdf_app.ocr_scanned_pdf_to_text = old


def test_image_pdf_uses_ocr():
    async def fake_ocr(src, dst, log_fn=None, should_continue=None, **_k):
        Path(dst).write_text("1. OCR抽出的修改意见", encoding="utf-8")
        if log_fn:
            log_fn("fake ocr")
        return "ocr-gemini"

    import app.pdf_app as pdf_app
    old = pdf_app.ocr_scanned_pdf_to_text
    pdf_app.ocr_scanned_pdf_to_text = fake_ocr
    try:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "扫描意见.pdf"
            dst = Path(td) / "扫描意见.txt"
            _image_pdf(src)
            usable, full = pdf_text_layer_usable(src)
            assert not usable, full
            engine = asyncio.run(extract_opinion_pdf_to_text(src, dst))
            assert engine == "ocr-gemini"
            assert "OCR抽出" in dst.read_text(encoding="utf-8")
            print("image pdf ocr ok")
    finally:
        pdf_app.ocr_scanned_pdf_to_text = old


def test_ensure_txt_pdf():
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "op.pdf"
        dst = Path(td) / "op.txt"
        _digital_pdf(src, "1. 请把出生日期改成 1990-01-01。")
        asyncio.run(ensure_txt(src, dst))
        assert "出生日期" in dst.read_text(encoding="utf-8")
        print("ensure_txt pdf ok")


if __name__ == "__main__":
    test_pdf_is_opinion_ext()
    test_text_layer_short_opinion_not_app_scanned()
    test_extract_text_layer_skips_ocr()
    test_image_pdf_uses_ocr()
    test_ensure_txt_pdf()
    print("all ok")
