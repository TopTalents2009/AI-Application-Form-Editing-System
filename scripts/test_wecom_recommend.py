# -*- coding: utf-8 -*-
"""推荐人才：拼窗口、抽字段、引用绑定、多卡态度、温度 0.1。不打真实 Gemini。"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import wecom_recommend as R
from app import wecom_recommend_llm as L
from app import wecom_recommend_store as S


def party_fn(sender, platform="wecom", data=None):
    if sender in ("顾问", "小王", "申报组-李"):
        return "乙方"
    return "甲方"


def _accept_all(cards, text):
    return [
        {"card_id": str(c.get("id") or ""), "stance": "accept", "evidence": str(text or "")}
        for c in (cards or [])
    ]


class FakeLLM:
    def __init__(self, offers=None, stances=None, id_verdicts=None):
        self.offers = list(offers or [])
        self.stances = list(stances or [])
        self.id_verdicts = id_verdicts
        self.offer_i = 0
        self.stance_i = 0
        self.last_stance_cards = []
        self.last_id_items = []

    async def judge_offer(self, window_text, window_msgs):
        i = min(self.offer_i, len(self.offers) - 1) if self.offers else -1
        self.offer_i += 1
        if i < 0:
            return {"is_offer": False}
        return dict(self.offers[i])

    async def judge_stances(self, cards, teacher_text, teacher_msg=None, window_text=""):
        self.last_stance_cards = list(cards or [])
        self.last_window = window_text or ""
        i = min(self.stance_i, len(self.stances) - 1) if self.stances else -1
        self.stance_i += 1
        if i < 0:
            return [{"card_id": str(c.get("id") or ""), "stance": "unclear", "evidence": teacher_text} for c in cards]
        rows = self.stances[i]
        if callable(rows):
            return rows(cards, teacher_text)
        return rows

    async def judge_talent_ids(self, items):
        self.last_id_items = list(items or [])
        out = {}
        for it in items or []:
            tid = str((it or {}).get("talent_id") or "")
            if not tid:
                continue
            if self.id_verdicts is None:
                out[tid] = True
            else:
                out[tid] = bool(self.id_verdicts.get(tid, False))
        return out


def test_blob_includes_filename():
    blob = R.message_blob({
        "text": "老师看看这个",
        "attachment_name": "25605-广东弘擎电子材料科技有限公司-省级.docx",
    })
    assert "老师看看这个" in blob
    assert "25605" in blob
    assert "弘擎" in blob
    print("blob filename ok")


def test_coarse_and_extract():
    blob = "老师，25605-广东弘擎电子材料科技有限公司 广东 省级，可以报吗？"
    assert R.coarse_offer(blob)
    f = R.extract_fields(blob)
    assert f["talent_id"] == "25605", f
    assert "弘擎" in f["company"], f
    assert f["region"] in ("广东", "广东省"), f
    assert f["plan"] == "省级", f
    fname = "25605-广东弘擎电子材料科技有限公司-省级.docx"
    f2 = R.extract_fields(R.message_blob({"text": "老师挑挑看", "attachment_name": fname}))
    assert f2["talent_id"] == "25605", f2
    assert "弘擎" in f2["company"], f2
    assert R.coarse_offer("25605这个你看下")
    assert R.coarse_offer("弘擎科技有限公司这个行不行")
    assert R.coarse_offer("这个你看下", window="25605-弘擎科技有限公司")
    assert not R.coarse_offer("申报书已经改完了，请查收")
    assert not R.coarse_offer("嗯")
    assert not R.coarse_offer("A25097推荐报告+浙江天乙环保科技股份有限公司.docx")
    assert not R.coarse_offer(
        R.message_blob({"text": "", "attachment_name": "821954推荐报告+浙江超浪新材料有限公司.docx"})
    )
    assert not R.rule_offer_people("821954推荐报告+浙江超浪新材料有限公司.docx")
    assert R.rule_offer_people("老师，请问43338您这边需要锁定么？")
    assert not R.is_talent_id("2026")
    assert not R.is_talent_id("2000")
    assert not R.is_talent_id("2018")
    assert not R.is_talent_id("2019")
    assert not R.is_talent_id("260303")
    assert not R.is_talent_id("124811")
    assert R.is_talent_id("25605")
    assert R.is_talent_id("43338")
    assert R.is_talent_id("7413")
    assert "2000" not in R.talent_ids_in("成立于2000年，是一家生产研发企业")
    assert "356526" not in R.talent_ids_in("改动了哪些地方？\n3565266490609")
    assert "649060" not in R.talent_ids_in("改动了哪些地方？\n3565266490609")
    assert "452544" not in R.talent_ids_in("等一下我回去再仔细看一下\n452544681")
    assert "28981" in R.talent_ids_in("28981要了")
    assert R.drop_junk_company("肝细胞癌") == ""
    assert R.drop_junk_company("人工智能建模") == ""
    assert R.drop_junk_company("热管理系统") == ""
    assert R.drop_junk_company("电子冷却技术") == ""
    assert R.drop_junk_company("论文清单") == ""
    assert R.drop_junk_company("先进制造") == ""
    assert "博淳" in R.drop_junk_company("配的企业是金华市博淳网络科技有限公司")
    assert "金利华" in R.drop_junk_company("金利华")
    topic = R.extract_fields(R.message_blob({
        "text": "老师可以看一下",
        "attachment_name": "b49547_热管理系统__电子冷却技术__两相流换热.doc",
    }))
    assert topic["talent_id"] == "49547", topic
    assert "热管理" not in (topic.get("company") or ""), topic
    assert "冷却" not in (topic.get("company") or ""), topic
    assert not R.is_talent_id("181981", "申报一组组长-小唐(小唐18198156910)")
    assert "181981" not in R.talent_ids_in("小唐18198156910 这些查下库存")
    miit = "https://www.miitec.cn/home/index/detail?id=2711，工信部个人申报客户端已经可以下载，系统填起来吧"
    assert not R.is_talent_id("2711", miit)
    assert "2711" not in R.talent_ids_in(miit)
    assert R._people_from_blob(miit) == []
    both = "ID：2711 https://www.miitec.cn/home/index/detail?id=2711"
    assert R.is_talent_id("2711", both)
    assert "2711" in R.talent_ids_in(both)
    amp = "打开链接 https://xx.com/a?foo=1&id=43338 看下"
    assert "43338" not in R.talent_ids_in(amp)
    assert "43338" in R.talent_ids_in("老师 43338 锁定一下 " + amp)
    cdn = (
        "https://imunion.weixin.qq.com/cgi-bin/tpdownloadmedia"
        "?param=v1_abc8898def28563ghi694382jkl"
    )
    assert R.talent_ids_in(cdn) == []
    assert "8898" not in R.talent_ids_in(cdn)
    assert "28563" not in R.talent_ids_in(cdn)
    assert "694382" not in R.talent_ids_in(cdn)
    assert R._people_from_blob(cdn) == []
    assert "13093" in R.talent_ids_in("W13093 可以同步报送 " + cdn)
    http_plain = "http://xx.example/file?x=7413"
    assert "7413" not in R.talent_ids_in(http_plain)
    assert "7413" in R.talent_ids_in("7413这个你看下，链接 " + http_plain)
    cv = "50796 | 申请人是一位资深研究者。申请人已发表50篇学术论文，总引用次数超过1200次，H指数为19"
    assert "50796" in R.talent_ids_in(cv), R.talent_ids_in(cv)
    assert "1200" not in R.talent_ids_in(cv), R.talent_ids_in(cv)
    assert R._id_named_in("50796", cv)
    assert R._id_only_in_measure("1200", cv)
    cv2 = "29373 申请人拥有深厚背景，总引用次数超过1400次，h指数达14"
    assert "29373" in R.talent_ids_in(cv2)
    assert "1400" not in R.talent_ids_in(cv2)
    mixed = "8064和22395，那就敲定了放七星这边了"
    assert "8064" in R.talent_ids_in(mixed), R.talent_ids_in(mixed)
    assert "22395" in R.talent_ids_in(mixed), R.talent_ids_in(mixed)
    mixed_corpus = mixed + "\n88064和22395 他们算冲量的"
    assert "8064" in R.talent_ids_in(mixed_corpus)
    assert "88064" in R.talent_ids_in(mixed_corpus)
    assert "177736" not in R.talent_ids_in("企业微信截图_17773671632174(1).png")
    assert not R.coarse_offer(
        "基本都是世界500强的",
        window="[图片/文件] 6简历质量评分_WUHAN第一批_20260303_124811.xlsx",
    )
    assert R.coarse_offer("老师，请问43338您这边需要锁定么？")
    bad = R.extract_fields("基本都是世界500强的 2026-03-04 简历质量评分_WUHAN第一批_20260303_124811.xlsx")
    assert bad["talent_id"] != "2026", bad
    assert bad["company"] != "03", bad
    print("coarse/extract ok")


def test_msgid_not_talent_id():
    msgs = [
        {"message_id": "673698", "sender": "顾问", "time": "2026-05-28 16:58", "text": "👌\n9"},
        {"message_id": "471617", "sender": "顾问", "time": "2026-05-28 17:02", "text": "老师，请查收 日期写的今天",
         "attachment_name": "S金东区-浙中实验室科技控股（金华）有限公司-K M TAUFIQUL ARIF.pdf"},
        {"message_id": "477778", "sender": "顾问", "time": "2026-06-05 14:40",
         "text": "这个标准化的 近期可以全职回国 可以看看 3D金属打印相关的",
         "attachment_name": "13. 秦博-发送版.pdf"},
    ]
    win, chunk = R.assemble_window(msgs, 2, party_fn=party_fn)
    assert "msgid=" not in win, win
    assert not R.id_in_chat("673698", chunk)
    assert not R.id_in_chat("471617", chunk)
    assert "673698" not in R.chat_corpus(chunk)
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(offers=[{
                "is_offer": True, "talent_id": "673698", "company": "浙中实验室", "source": "gemini",
            }])
            got = asyncio.run(R.scan_messages("S:wild", msgs, llm=llm, party_fn=party_fn, full=True))
            ids = [c.get("talentId") for c in (got.get("cards") or [])]
            assert "673698" not in ids, got
            assert "471617" not in ids, got
    print("msgid not talent id ok")


def test_quote_from_xml_and_keys():
    assert R.quote_message_id({"refer_id": "888"}) == "888"
    xml = "<refermsg><svrid>111222</svrid></refermsg>"
    assert R.quote_message_id({"extra_content": xml}) == "111222"
    assert R.quote_message_id({"text": "可以"}) == ""
    print("quote bind hook ok")


def test_parse_offer_and_stance():
    offer = L.parse_offer_json('{"isOffer":true,"talentId":"25605","company":"弘擎","region":"广东","plan":"省级","reason":"问老师"}')
    assert offer["is_offer"] and offer["talent_id"] == "25605"
    cards = [{"id": "a", "talent_id": "25605"}, {"id": "b", "talent_id": "25606"}]
    rows = L.parse_stance_json(
        '{"items":[{"cardId":"a","stance":"accept","evidence":"第一个可以"},'
        '{"cardId":"b","stance":"reject","evidence":"第二个换"}]}',
        cards,
    )
    assert rows[0]["stance"] == "accept" and rows[1]["stance"] == "reject"
    polite = L.parse_stance_json('{"items":[{"cardId":"a","stance":"unclear","evidence":"好的"}]}', cards[:1])
    assert polite[0]["stance"] == "unclear"
    ids = L.parse_talent_id_json(
        '{"items":[{"id":"1200","isTalentId":false},{"id":"50796","isTalentId":true}]}',
        [{"talent_id": "1200"}, {"talent_id": "50796"}],
    )
    assert ids["1200"] is False and ids["50796"] is True
    print("parse json ok")


def test_temperature_forced_01():
    fake = {
        "id": "gemini-3.7-flash",
        "baseUrl": "https://example.invalid",
        "apiKey": "x",
        "model": "gemini-3.7-flash",
        "temperature": 0.7,
        "timeoutSec": 60,
        "reasoningEffort": "medium",
        "enableThinking": False,
        "stream": False,
    }
    with patch.object(L, "resolve_gemini", return_value=fake):
        prof = L.resolve_recommend_llm()
    assert prof["temperature"] == 0.1, prof
    assert prof["stream"] is True, prof
    assert prof["enableThinking"] is True
    assert prof["reasoningEffort"] == "low"
    assert int(prof["timeoutSec"]) == 60
    assert R.MAX_OFFER_CALLS == 25
    assert R.MAX_STANCE_CALLS == 80
    assert L.RECOMMEND_TEMPERATURE == 0.1
    assert L.RECOMMEND_THINKING == "low"
    assert L.RECOMMEND_RETRIES >= 2
    print("temperature 0.1 stream thinking=low timeout retry ok")


def _scan(sid, messages, llm):
    return asyncio.run(R.scan_messages(sid, messages, llm=llm, party_fn=party_fn))


def test_ack_after_lock_confirm_is_success():
    ask = (
        "这边跟你锁定确认一下25605-广东弘擎电\n"
        "子材料科技有限公司。报的是广东省省级项目及明年的国家级\n"
        "QM是吗?"
    )
    assert R.ask_seeks_confirm(ask)
    assert R.reply_is_ack("好的")
    assert R.reply_is_ack("收到")
    assert not R.reply_is_ack("好的，换一家")
    assert not R.ask_seeks_confirm("老师，25605材料发你了请查收")
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "25605", "company": "广东弘擎电子材料科技有限公司",
                         "region": "广东", "plan": "省级"}],
                stances=[lambda cards, text: [
                    {"card_id": str(c.get("id") or ""), "stance": "accept", "evidence": text}
                    for c in cards
                ]],
            )
            msgs = [
                {"message_id": 1, "time_text": "2026-11-25 10:00", "sender": "顾问", "text": ask},
                {"message_id": 2, "time_text": "2026-11-25 10:01", "sender": "老师", "text": "好的"},
            ]
            got = _scan("S:lock", msgs, llm)
            assert got["count"] == 1, got
            assert got["cards"][0]["status"] == "accepted", got["cards"]
            assert got["stanceCalls"] == 1, got
            assert got["offerCalls"] == 1, got
            llm2 = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "25605", "company": "弘擎科技有限公司",
                         "region": "广东", "plan": "省级"}],
                stances=[[{"card_id": "", "stance": "unclear", "evidence": "收到"}]],
            )
            msgs2 = [
                {"message_id": 1, "time_text": "2026-11-25 10:00", "sender": "顾问",
                 "text": "老师，25605-弘擎科技有限公司 材料发你了请查收"},
                {"message_id": 2, "time_text": "2026-11-25 10:01", "sender": "老师", "text": "收到"},
            ]
            got2 = _scan("S:recv", msgs2, llm2)
            assert not got2.get("cards"), got2
    print("lock confirm + 好的 = success; 请查收不成卡")


def test_quote_binds_one_of_two_cards():
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            def stances(cards, text):
                return [{"card_id": str(cards[0].get("id") or ""), "stance": "accept", "evidence": "就这个"}]

            llm = FakeLLM(
                offers=[
                    {"is_offer": True, "talent_id": "25605", "company": "弘擎", "region": "广东", "plan": "省级"},
                    {"is_offer": True, "talent_id": "25606", "company": "另一家科技有限公司", "region": "江苏", "plan": "国家级"},
                ],
                stances=[stances],
            )
            msgs = [
                {"message_id": 11, "time_text": "2026-11-25 11:00", "sender": "顾问",
                 "text": "老师 25605-弘擎科技有限公司 可以报吗？"},
                {"message_id": 12, "time_text": "2026-11-25 11:01", "sender": "顾问",
                 "text": "老师 25606-另一家科技有限公司 也看看？"},
                {"message_id": 13, "time_text": "2026-11-25 11:02", "sender": "老师",
                 "text": "就这个", "extra_content": "<refermsg><svrid>11</svrid></refermsg>"},
            ]
            got = _scan("S:quote", msgs, llm)
            by_id = {c["talentId"]: c for c in got["cards"]}
            assert by_id["25605"]["status"] == "accepted", by_id
            assert by_id["25606"]["status"] == "pending", by_id
            assert by_id["25605"]["quoteBound"] is True
    print("quote binds one card ok")


def test_same_id_new_company_after_reject():
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            def first_reject(cards, text):
                return [{"card_id": str(cards[0].get("id") or ""), "stance": "reject", "evidence": "换一家"}]

            def second_accept(cards, text):
                return [{"card_id": str(cards[0].get("id") or ""), "stance": "accept", "evidence": "这家可以"}]

            llm = FakeLLM(
                offers=[
                    {"is_offer": True, "talent_id": "25605", "company": "甲公司有限公司", "region": "广东", "plan": "省级"},
                    {"is_offer": True, "talent_id": "25605", "company": "乙公司有限公司", "region": "江苏", "plan": "省级"},
                ],
                stances=[first_reject, second_accept],
            )
            msgs = [
                {"message_id": 21, "time_text": "2026-11-25 12:00", "sender": "顾问",
                 "text": "老师 25605-甲公司有限公司 合适吗？"},
                {"message_id": 22, "time_text": "2026-11-25 12:01", "sender": "老师", "text": "换一家"},
                {"message_id": 23, "time_text": "2026-11-25 12:02", "sender": "顾问",
                 "text": "老师 25605-乙公司有限公司 再看看？"},
                {"message_id": 24, "time_text": "2026-11-25 12:03", "sender": "老师", "text": "这家可以"},
            ]
            got = _scan("S:swap", msgs, llm)
            assert got["count"] == 1, got
            card = got["cards"][0]
            assert card["talentId"] == "25605", card
            assert card["status"] == "accepted", card
            assert "乙" in (card.get("company") or ""), card
    print("same id new company ok")


def test_multi_card_array():
    cards = [
        {"id": "c1", "talent_id": "1"},
        {"id": "c2", "talent_id": "2"},
        {"id": "c3", "talent_id": "3"},
    ]
    rows = L.parse_stance_json(
        '{"items":['
        '{"cardId":"c1","stance":"accept","evidence":"第一个行"},'
        '{"cardId":"c2","stance":"hold","evidence":"第二个再看看"},'
        '{"cardId":"c3","stance":"unclear","evidence":"没点这个"}'
        ']}',
        cards,
    )
    assert [r["stance"] for r in rows] == ["accept", "hold", "unclear"]
    print("multi-card array ok")


def test_routes_wired():
    from app.routes import wecom_board
    paths = [getattr(r, "path", "") for r in wecom_board.router.routes]
    assert "/api/wecom/recommend-scan" in paths
    assert "/api/wecom/recommend-scan/progress" in paths
    assert "/api/wecom/recommend" in paths
    assert "/api/wecom/recommend/export" in paths
    print("routes wired ok")


def test_incremental_cursor_and_drop_year_card():
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "43338", "company": "金秋", "source": "gemini"}],
                stances=[[{"card_id": "x", "stance": "accept", "evidence": "好"}]],
            )
            first = [
                {"message_id": "1", "sender": "顾问", "time": "2026-03-01 10:00", "text": "先改申报书请查收"},
                {"message_id": "2", "sender": "顾问", "time": "2026-03-01 10:01", "text": "老师，请问43338您这边需要锁定么？"},
            ]
            got = asyncio.run(R.scan_messages("S:inc", first, llm=llm, party_fn=party_fn))
            assert got["created"] == 1, got
            assert got["cards"][0]["talentId"] == "43338"
            assert got["scanCursor"] == "2", got
            assert llm.offer_i == 1, got
            more = first + [
                {"message_id": "3", "sender": "老师", "time": "2026-03-01 10:02", "text": "好的"},
            ]
            llm2 = FakeLLM(offers=[], stances=[[{"card_id": got["cards"][0]["id"], "stance": "accept", "evidence": "好的"}]])
            got2 = asyncio.run(R.scan_messages("S:inc", more, llm=llm2, party_fn=party_fn))
            assert got2["incremental"] is True
            assert llm2.offer_i == 0
            assert got2["cards"][0]["status"] == "accepted"
            pack = S.empty_pack("S:year")
            pack["cards"] = [{
                "id": "bad", "talent_id": "2026", "company": "03", "status": "accepted",
                "ask_text": "基本都是世界500强的",
            }]
            S.save_session(pack)
            got3 = asyncio.run(R.scan_messages(
                "S:year",
                [{"message_id": "9", "sender": "顾问", "time": "t", "text": "嗯"}],
                llm=FakeLLM(),
                party_fn=party_fn,
                full=True,
            ))
            assert got3["count"] == 0, got3
    print("incremental/year-card ok")


def test_four_digit_kept_when_five_digit_in_chat():
    """整群有 5–6 位时，4 位真号仍抽、扫新消息不丢卡。"""
    msgs = [
        {"message_id": "1", "sender": "顾问", "time": "2026-03-01 10:00",
         "text": "老师，请问8064您这边需要锁定么？"},
        {"message_id": "2", "sender": "老师", "time": "2026-03-01 10:01",
         "text": "88064和22395 他们算冲量的 先不用留给这里了"},
        {"message_id": "3", "sender": "老师", "time": "2026-03-01 10:02",
         "text": "8064，我们企业已经说好了，要留着的"},
    ]
    assert R.id_in_chat("8064", msgs)
    assert R.id_in_chat("22395", msgs)
    assert R.id_in_chat("88064", msgs)
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(offers=[{
                "is_offer": True, "talent_id": "8064", "company": "日发", "source": "gemini",
            }])
            first = msgs[:1]
            got = asyncio.run(R.scan_messages("S:4d", first, llm=llm, party_fn=party_fn))
            assert any(c.get("talentId") == "8064" for c in got["cards"]), got
            got2 = asyncio.run(R.scan_messages("S:4d", msgs, llm=FakeLLM(), party_fn=party_fn))
            ids = [c.get("talentId") for c in got2["cards"]]
            assert "8064" in ids, got2
    print("4-digit kept with 5-digit in chat ok")


def test_measure_id_not_carded_named_kept():
    """简介里超过1200次不成卡；句首 50796 成卡。"""
    cv = "50796 | 申请人是一位资深研究者。已发表50篇论文，总引用次数超过1200次，H指数为19"
    msgs = [
        {"message_id": "1", "sender": "顾问", "time": "2026-01-23 18:32", "text": cv},
        {"message_id": "2", "sender": "顾问", "time": "2026-01-23 18:34",
         "text": "老师，可以看一下这几个博士，生物方向的"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(offers=[{
                "is_offer": True, "talent_id": "50796", "company": "天姥", "source": "gemini",
            }])
            got = asyncio.run(R.scan_messages("S:cite", msgs, llm=llm, party_fn=party_fn, full=True))
            ids = [c.get("talentId") for c in got["cards"]]
            assert "50796" in ids, got
            assert "1200" not in ids, got
            assert llm.last_id_items == [] or all(
                str(x.get("talent_id")) != "1200" for x in llm.last_id_items
            )
    print("measure 1200 not carded, 50796 named ok")


def test_bare_id_then_ask_uses_gemini_sentence():
    """光一个 1200，下一句老师这个人才确定吗：带上两句问 Gemini。否决不建，是则建。"""
    msgs = [
        {"message_id": "1", "sender": "顾问", "time": "2026-03-01 10:00", "text": "1200"},
        {"message_id": "2", "sender": "顾问", "time": "2026-03-01 10:01",
         "text": "老师这个人才确定吗"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm_no = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "1200", "company": "", "source": "gemini"}],
                id_verdicts={"1200": False},
            )
            got = asyncio.run(R.scan_messages("S:bare0", msgs, llm=llm_no, party_fn=party_fn, full=True))
            assert "1200" not in [c.get("talentId") for c in got["cards"]], got
            assert llm_no.last_id_items, llm_no.last_id_items
            it = llm_no.last_id_items[0]
            assert "1200" in str(it.get("src_blob") or "")
            assert "这个人才确定吗" in str(it.get("ask_blob") or "")
            llm_yes = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "1200", "company": "", "source": "gemini"}],
                id_verdicts={"1200": True},
            )
            got2 = asyncio.run(R.scan_messages("S:bare1", msgs, llm=llm_yes, party_fn=party_fn, full=True))
            assert "1200" in [c.get("talentId") for c in got2["cards"]], got2
    print("bare 1200 + 这个人才确定吗 gemini ok")


def test_teacher_names_ids_not_spray():
    """金华金东：推不推只看老师点名。发推荐报告不成卡；速发不能摊。"""
    reports = [
        ("821954", "浙江超浪新材料有限公司"),
        ("25097", "浙江天乙环保科技股份有限公司"),
        ("30157", "浙江天乙环保科技股份有限公司"),
        ("537142", "浙江森宇药业有限公司"),
        ("23845", "浙江天宁合金材料有限公司"),
        ("26489", "浙江金利华电气股份有限公司"),
        ("526568", "浙江森宇药业有限公司"),
        ("30159", "浙江稻花香食品有限公司"),
        ("42647", "浙江金利华电气股份有限公司"),
        ("27709", "浙江三才智能信息科技有限公司"),
        ("530088", "浙江森宇药业有限公司"),
        ("537303", "浙江森宇药业有限公司"),
        ("41906", "浙江三才智能信息科技有限公司"),
    ]
    msgs = [
        {"message_id": "p0", "time_text": "2024-12-31 14:03", "sender": "顾问",
         "text": "老师 您看看这一批 小唐18198156910"},
    ]
    for i, (tid, co) in enumerate(reports, 1):
        msgs.append({
            "message_id": str(10 + i),
            "time_text": "2025-01-10 17:06",
            "sender": "顾问",
            "text": "",
            "attachment_name": tid + "推荐报告+" + co + ".docx",
        })
    msgs.append({
        "message_id": "t1", "time_text": "2025-01-13 09:33", "sender": "老师",
        "text": "25097 30157放在浙江启元环境科技有限公司 / 37142放在金华聚强源生物科技有限公司 / 26489金利华不变 / 42647金华航大北斗应用技术有限公司",
    })
    msgs.append({
        "message_id": "t2", "time_text": "2025-01-13 09:33", "sender": "老师",
        "text": "小胡 本周先要这五个人的材料哈",
    })
    msgs.append({
        "message_id": "t3", "time_text": "2025-02-28 16:11", "sender": "老师",
        "text": "速发",
    })
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(offers=[{"is_offer": True, "talent_id": "181981"}], stances=[_accept_all])
            got = asyncio.run(R.scan_messages("S:jh", msgs, llm=llm, party_fn=party_fn, full=True))
            by_id = {c["talentId"]: c for c in got["cards"]}
            assert "181981" not in by_id, by_id.keys()
            for tid in ("821954", "537142", "23845", "526568", "30159", "27709", "530088", "537303", "41906"):
                assert tid not in by_id, (tid, by_id.get(tid))
            for tid, st in (
                ("25097", "accepted"),
                ("30157", "accepted"),
                ("37142", "accepted"),
                ("26489", "accepted"),
                ("42647", "accepted"),
            ):
                assert tid in by_id, (tid, list(by_id))
                assert by_id[tid]["status"] == st, (tid, by_id[tid])
            assert "启元" in (by_id["25097"]["company"] or ""), by_id["25097"]
            assert "航大" in (by_id["42647"]["company"] or ""), by_id["42647"]
            assert got["offerCalls"] == 0, got
            assert got["stanceCalls"] >= 1, got
            accepted = [c["talentId"] for c in got["cards"] if c["status"] == "accepted"]
            assert set(accepted) == {"25097", "30157", "37142", "26489", "42647"}, accepted
    print("teacher named five ok")


def test_split_match_then_ask_then_ok():
    """编号在上文、中间可以夹话：配公司 → 合适吗 → 可以。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-01-10 10:00", "sender": "顾问",
         "text": "25605配广东弘擎电子材料科技有限公司"},
        {"message_id": "2", "time_text": "2026-01-10 10:05", "sender": "老师", "text": "嗯"},
        {"message_id": "3", "time_text": "2026-01-10 11:00", "sender": "顾问", "text": "老师合适吗"},
        {"message_id": "4", "time_text": "2026-01-10 11:02", "sender": "老师", "text": "可以"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "25605", "company": "广东弘擎电子材料科技有限公司"}],
                stances=[_accept_all],
            )
            got = asyncio.run(R.scan_messages("S:split", msgs, llm=llm, party_fn=party_fn, full=True))
            assert got["count"] == 1, got
            card = got["cards"][0]
            assert card["talentId"] == "25605", card
            assert card["status"] == "accepted", card
            assert got["stanceCalls"] == 1, got
    print("split 配公司 / 合适吗 / 可以 ok")


def test_batch_five_files_then_want_these():
    """连发 5 个编号问句，老师说要这五个人 → 名单送给态度判定。"""
    ids = ["25097", "30157", "26489", "42647", "37142"]
    msgs = []
    for i, tid in enumerate(ids):
        msgs.append({
            "message_id": str(i + 1),
            "time_text": "2026-01-10 17:0" + str(i),
            "sender": "顾问",
            "text": "老师，" + tid + " 合适吗？",
        })
    msgs.append({
        "message_id": "t", "time_text": "2026-01-10 17:20", "sender": "老师",
        "text": "要这五个人",
    })
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            got = asyncio.run(R.scan_messages(
                "S:five", msgs,
                llm=FakeLLM(offers=[{"is_offer": True}], stances=[_accept_all]),
                party_fn=party_fn, full=True,
            ))
            by_id = {c["talentId"]: c for c in got["cards"]}
            assert set(by_id) == set(ids), by_id.keys()
            assert all(c["status"] == "accepted" for c in got["cards"]), got["cards"]
    print("five files + 要这五个人 ok")


def test_batch_count_or_time_mismatch():
    ids = ["25097", "30157", "26489", "42647", "37142"]
    late = []
    for i, tid in enumerate(ids):
        late.append({
            "message_id": str(i + 1),
            "time_text": "2026-01-10 17:0" + str(i),
            "sender": "顾问",
            "attachment_name": tid + "推荐报告+某某科技有限公司.docx",
        })
    late.append({
        "message_id": "t", "time_text": "2026-01-13 09:33", "sender": "老师",
        "text": "要这五个人",
    })
    many = []
    for i in range(8):
        many.append({
            "message_id": str(100 + i),
            "time_text": "2026-01-10 17:06",
            "sender": "顾问",
            "attachment_name": str(25000 + i) + "推荐报告+某某科技有限公司.docx",
        })
    many.append({
        "message_id": "t2", "time_text": "2026-01-10 17:10", "sender": "老师",
        "text": "要这五个人",
    })
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            got_late = asyncio.run(R.scan_messages("S:late", late, llm=FakeLLM(), party_fn=party_fn, full=True))
            assert not got_late.get("cards"), got_late
            got_n = asyncio.run(R.scan_messages("S:n", many, llm=FakeLLM(), party_fn=party_fn, full=True))
            assert not got_n.get("cards"), got_n
    print("batch mismatch time/count ok")


def test_teacher_plain_shi_is_gemini_accept():
    """确认问句后老师回「是」：不靠采纳词表，走 Gemini 肯定语气。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-01-27 08:51", "sender": "顾问",
         "text": "老师，是想确认4740么？"},
        {"message_id": "2", "time_text": "2026-01-27 08:51", "sender": "老师", "text": "是"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "4740"}],
                stances=[_accept_all],
            )
            got = asyncio.run(R.scan_messages("S:shi", msgs, llm=llm, party_fn=party_fn, full=True))
            assert got["count"] == 1, got
            assert got["cards"][0]["talentId"] == "4740", got["cards"]
            assert got["cards"][0]["status"] == "accepted", got["cards"]
            assert got["stanceCalls"] == 1, got
            assert got["offerCalls"] == 1, got
    print("老师回「是」= gemini accept")


def test_teacher_typo_yaole_from_filename():
    """老师引用推荐报告说「这个药了」：编号在文件名，错别字由 Gemini 判入选。"""
    msgs = [
        {"message_id": "1", "time_text": "2025-03-10 19:45", "sender": "顾问",
         "text": "", "attachment_name": "37788推荐报告.docx"},
        {"message_id": "2", "time_text": "2025-03-10 19:47", "sender": "老师",
         "text": "这个药了", "attachment_name": "37788推荐报告.docx"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(stances=[lambda cards, text: [
                {"card_id": str(c.get("id") or ""), "stance": "accept", "evidence": text}
                for c in cards
            ]])
            got = asyncio.run(R.scan_messages("S:yao", msgs, llm=llm, party_fn=party_fn, full=True))
            by_id = {c["talentId"]: c for c in got["cards"]}
            assert "37788" in by_id, by_id
            assert by_id["37788"]["status"] == "accepted", by_id["37788"]
            assert got["stanceCalls"] == 1, got
            assert "药了" in (L._STANCE_PROMPT or "")
    print("这个药了 + 文件名编号 = gemini accept")


def test_teacher_take_without_staff_ask():
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            msgs = [
                {"message_id": "1", "time_text": "2026-01-16 17:09", "sender": "老师",
                 "text": "7413——金华市博淳网络科技有限公司\n2783——金华市博淳网络科技有限公司或浙江衍生信息技术有限公司 @范候源 这两个金东区要了，帮我们出库吧"},
            ]
            got = asyncio.run(R.scan_messages(
                "S:take", msgs, llm=FakeLLM(stances=[_accept_all]), party_fn=party_fn, full=True,
            ))
            by_id = {c["talentId"]: c for c in got["cards"]}
            assert by_id["7413"]["status"] == "accepted", by_id
            assert by_id["2783"]["status"] == "accepted", by_id
    print("teacher take without staff ask ok")


class _AffirmLLM(FakeLLM):
    def __init__(self, *a, about=True, **kw):
        super().__init__(*a, **kw)
        self.about = about
        self.affirm_i = 0

    async def judge_affirm_target(self, cards, teacher_text, window_text=""):
        self.affirm_i += 1
        return [
            {"card_id": str(c.get("id") or ""), "aboutRecommend": self.about, "evidence": teacher_text}
            for c in (cards or [])
        ]


def test_hao_not_about_recommend():
    """好的是肯定语气，但第二步认定不是在要这个人。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-01-16 13:13", "sender": "顾问",
         "text": "老师，25605-弘擎科技有限公司 合适吗？"},
        {"message_id": "2", "time_text": "2026-01-16 13:13", "sender": "老师", "text": "好的"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = _AffirmLLM(
                offers=[{"is_offer": True, "talent_id": "25605", "company": "弘擎科技有限公司"}],
                stances=[_accept_all],
                about=False,
            )
            got = asyncio.run(R.scan_messages("S:hao", msgs, llm=llm, party_fn=party_fn, full=True))
            cards = got.get("cards") or []
            accepted = [c for c in cards if c.get("status") == "accepted"]
            assert not accepted, cards
            assert llm.affirm_i == 1
            assert got["stanceCalls"] == 2, got
    print("好的但不是在要人 ok")


def test_list_ids_unclear_no_card():
    """只打一串号、Gemini 未拍板 → 幽灵卡不落下。"""
    msgs = [
        {"message_id": "1", "time_text": "2025-03-10 19:33", "sender": "老师",
         "text": "38258 37788"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            got = asyncio.run(R.scan_messages(
                "S:list", msgs, llm=FakeLLM(), party_fn=party_fn, full=True,
            ))
            assert not got.get("cards"), got
    print("只打号不成卡 ok")


def test_yancheng_judge_gates():
    """盐城文达这轮：拍板走 Gemini；流程/履历不成卡；现任大学不当企业。"""
    win = (
        "现任宾夕法尼亚州立大学 (Pennsylvania State University) 副教授。"
        "申请人本科毕业于加州大学伯克利分校。"
    )
    f = R.extract_fields("老师，53578这位博士可以在这边申报 那我直接在平台上确认就可以了是吗\n" + win)
    assert f["talent_id"] == "53578", f
    assert "宾夕法尼亚" not in (f.get("company") or ""), f
    assert "加州大学" not in (f.get("company") or ""), f
    assert "流程中只有某人、在等平台反馈" in (L._STANCE_PROMPT or "")
    assert "编号是 XXXX" in (L._STANCE_PROMPT or "")

    def _yc_stance(cards, text):
        t = str(text or "")
        if any(k in t for k in ("企业可以承接", "项目已经启动", "编号是", "推进后续流程")):
            st = "accept"
        else:
            st = "unclear"
        return [{"card_id": str(c.get("id") or ""), "stance": st, "evidence": t} for c in cards]

    msgs = [
        {"message_id": "1", "time_text": "2025-08-20 14:19", "sender": "老师",
         "text": "那我们现在流程中的就只有BCH23581这个了，在等平台反馈"},
        {"message_id": "2", "time_text": "2026-01-27 11:45", "sender": "老师",
         "text": "再发动中，BCH49006-苏州新锐合金工具股份有限公司 企业可以承接，麻烦把人才简历上传平台，我们这边推进后续流程~人才编号BCH49006-26A"},
        {"message_id": "3", "time_text": "2026-02-03 10:47", "sender": "顾问",
         "text": "老师，53578这位博士可以在这边申报 那我直接在平台上确认就可以了是吗"},
        {"message_id": "4", "time_text": "2026-02-03 15:47", "sender": "老师",
         "text": "老师 这位博士编号是54230 简历我已经传到平台上了的\n收到，这个项目已经启动"},
        {"message_id": "5", "time_text": "2026-03-02 11:20", "sender": "老师",
         "text": "52176 申请人是干细胞生物学与再生医学领域的国际顶尖专家，拥有超过30年的学术与工业界跨界经验。申请人于爱丁堡大学获得博士学位。"},
        {"message_id": "6", "time_text": "2026-03-02 11:20", "sender": "老师",
         "text": "这边安排人把我发的上传到平台"},
        {"message_id": "7", "time_text": "2026-03-02 11:21", "sender": "老师",
         "text": "暂时不需要"},
        {"message_id": "8", "time_text": "2026-02-10 15:45", "sender": "老师",
         "text": "这位我们确认了，稍后和平台复核下启动申报"},
        {"message_id": "9", "time_text": "2026-02-12 13:50", "sender": "老师",
         "text": "编号是BCH 54332"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "53578", "company": "现任宾夕法尼亚州立大学"}],
                stances=[_yc_stance],
            )
            got = asyncio.run(R.scan_messages("S:yc", msgs, llm=llm, party_fn=party_fn, full=True))
            by_id = {c["talentId"]: c for c in (got.get("cards") or [])}
            assert got["stanceCalls"] >= 1, got
            assert "23581" not in by_id, by_id
            assert "52176" not in by_id, by_id
            assert by_id["49006"]["status"] == "accepted", by_id["49006"]
            assert "新锐合金" in (by_id["49006"].get("company") or ""), by_id["49006"]
            assert by_id["54230"]["status"] == "accepted", by_id["54230"]
            assert by_id["54332"]["status"] == "accepted", by_id.get("54332")
            assert by_id["53578"]["status"] == "pending", by_id["53578"]
            assert "宾夕法尼亚" not in (by_id["53578"].get("company") or ""), by_id["53578"]
    print("yancheng judge gates ok")


def test_no_second_card_after_accept():
    """已成功的编号再出现（发个人信息）不再建第二张卡。"""
    msgs = [
        {"message_id": "1", "time_text": "2025-03-10 19:47", "sender": "老师",
         "text": "这个药了", "attachment_name": "37788推荐报告.docx"},
        {"message_id": "2", "time_text": "2025-03-11 09:02", "sender": "老师",
         "text": "那这两个人的个人信息都发一下", "attachment_name": "37788推荐报告.docx"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            got = asyncio.run(R.scan_messages(
                "S:dup", msgs, llm=FakeLLM(stances=[_accept_all]), party_fn=party_fn, full=True,
            ))
            hits = [c for c in (got.get("cards") or []) if c.get("talentId") == "37788"]
            assert len(hits) == 1, got
            assert hits[0]["status"] == "accepted"
    print("已成功不重复建卡 ok")


def test_store_override_and_export():
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            pack = S.empty_pack("S:exp")
            pack["cards"] = [{
                "id": "x1", "talent_id": "25605", "company": "弘擎", "region": "广东",
                "plan": "省级", "status": "unclear", "ask_time": "2026/11/25 10:00",
                "ask_sender": "顾问", "reply_text": "好的", "evidence": "好的",
            }]
            S.save_session(pack)
            got = S.override_status("S:exp", "x1", "accepted", note="人工")
            assert got["cards"][0]["status"] == "accepted"
            got = S.override_status("S:exp", "x1", "rejected", note="人工改失败")
            assert got["cards"][0]["status"] == "rejected"
            got = S.override_status("S:exp", "x1", "accepted", note="人工改成功")
            assert got["cards"][0]["status"] == "accepted"
            data = S.export_xlsx_bytes(S.load_session("S:exp"))
            assert data[:2] == b"PK"
            never = S.public_pack(S.load_session("S:never"))
            assert never.get("ran") is False, never
            S.save_session(S.empty_pack("S:didrun"))
            did = S.public_pack(S.load_session("S:didrun"))
            assert did.get("ran") is True, did
    js = (ROOT / "static" / "wecom-board.js").read_text(encoding="utf-8")
    toggle = js.split("function wecomRecToggle")[1].split("function wecomRecRender")[0]
    assert "wecomRecScan();" not in toggle, toggle
    assert "wecomRecFollowOrLoad()" in toggle
    assert "function wecomRecOnSessionChange" in js
    assert "function wecomRecWatch" in js
    print("store/export ok")


def test_one_id_one_card_later_reject():
    """同一编号只一张卡：先成功，再问一遍不新建，后面换人覆盖为失败。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-03-01 10:00", "sender": "顾问",
         "text": "老师，40302 合适吗？"},
        {"message_id": "2", "time_text": "2026-03-01 10:01", "sender": "老师",
         "text": "40302麻烦先准备好申报材料个人部分"},
        {"message_id": "3", "time_text": "2026-03-01 11:00", "sender": "顾问",
         "text": "老师先确定40302吗"},
        {"message_id": "4", "time_text": "2026-03-01 11:01", "sender": "老师", "text": "好的"},
        {"message_id": "5", "time_text": "2026-03-01 12:00", "sender": "老师", "text": "换人"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "40302", "company": "吉邦精密"}],
                stances=[
                    lambda cards, text: [
                        {"card_id": str(c.get("id") or ""), "stance": "accept", "evidence": text}
                        for c in cards
                    ],
                    lambda cards, text: [
                        {"card_id": str(c.get("id") or ""), "stance": "reject", "evidence": text}
                        for c in cards
                    ],
                ],
            )
            got = asyncio.run(R.scan_messages("S:one", msgs, llm=llm, party_fn=party_fn, full=True))
            hits = [c for c in (got.get("cards") or []) if c.get("talentId") == "40302"]
            assert len(hits) == 1, got
            assert hits[0]["status"] == "rejected", hits[0]
    print("one id overwrite reject ok")


def test_no_id_two_suitable_sends_burst():
    """没写号的「两个合适」：不挡掉，把刚推的名单送给态度判定。"""
    ids = ["53952", "53508", "22519", "30745", "22717", "23921"]
    msgs = []
    for i, tid in enumerate(ids):
        msgs.append({
            "message_id": str(i + 1),
            "time_text": "2026-03-01 14:%02d" % (10 + i),
            "sender": "顾问",
            "text": tid + "（吉邦-材料研发）: 申请人拥有材料科学博士学位",
        })
    msgs.append({
        "message_id": "t", "time_text": "2026-03-02 09:30", "sender": "老师",
        "text": "目前有两个是比较合适的",
    })
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": False}],
                stances=[lambda cards, text: [
                    {
                        "card_id": str(c.get("id") or ""),
                        "stance": "accept" if i < 2 else "unclear",
                        "evidence": text,
                    }
                    for i, c in enumerate(cards)
                ]],
            )
            got = asyncio.run(R.scan_messages("S:two", msgs, llm=llm, party_fn=party_fn, full=True))
            sent = [str(c.get("talent_id") or "") for c in llm.last_stance_cards]
            assert sent == ids, sent
            by_id = {c["talentId"]: c for c in (got.get("cards") or [])}
            assert set(by_id) == {ids[0], ids[1]}, by_id
            assert by_id[ids[0]]["status"] == "accepted"
            assert by_id[ids[1]]["status"] == "accepted"
    print("两个合适送刚推名单 ok")


def test_org_name_rejects_all_pending():
    """「吉邦的还是不行」绑该企业所有未结案卡，过了 48 小时也要送到态度判定。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-02-11 18:49", "sender": "顾问",
         "text": "老师，17066、42651、24844都是为吉邦精密匹配的人才，麻烦您看看是否合适了"},
        {"message_id": "2", "time_text": "2026-03-05 10:00", "sender": "老师",
         "text": "吉邦的还是不行"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "company": "吉邦精密"}],
                stances=[lambda cards, text: [
                    {"card_id": str(c.get("id") or ""), "stance": "reject", "evidence": text}
                    for c in cards
                ]],
            )
            got = asyncio.run(R.scan_messages("S:jb", msgs, llm=llm, party_fn=party_fn, full=True))
            sent = [str(c.get("talent_id") or "") for c in llm.last_stance_cards]
            assert set(sent) == {"17066", "42651", "24844"}, sent
            by_id = {c["talentId"]: c for c in (got.get("cards") or [])}
            assert set(by_id) == {"17066", "42651", "24844"}, by_id
            assert all(c["status"] == "rejected" for c in got["cards"]), got["cards"]
    print("吉邦不行绑未结案 ok")


def test_org_reject_does_not_spray_other_ids():
    """「吉邦的还是不行」只送吉邦人，不把近窗精密制造的号一并否掉。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-02-11 18:49", "sender": "顾问",
         "text": "老师，17066、42651、24844都是为吉邦精密匹配的人才，麻烦您看看是否合适了"},
        {"message_id": "2", "time_text": "2026-03-04 11:00", "sender": "顾问",
         "text": "老师，25876 合适吗？", "attachment_name": "精密制造+25876_离散元模拟.doc"},
        {"message_id": "3", "time_text": "2026-03-04 11:02", "sender": "顾问",
         "text": "老师，41904 合适吗？", "attachment_name": "精密加工+41904_微流控.doc"},
        {"message_id": "4", "time_text": "2026-03-05 09:17", "sender": "老师",
         "text": "吉邦的还是不行"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[
                    {"is_offer": True, "company": "吉邦精密"},
                    {"is_offer": True, "company": ""},
                    {"is_offer": True, "company": ""},
                ],
                stances=[lambda cards, text: [
                    {"card_id": str(c.get("id") or ""), "stance": "reject", "evidence": text}
                    for c in cards
                ]],
            )
            got = asyncio.run(R.scan_messages("S:spray", msgs, llm=llm, party_fn=party_fn, full=True))
            sent = [str(c.get("talent_id") or "") for c in llm.last_stance_cards]
            assert "25876" not in sent, sent
            assert "41904" not in sent, sent
            assert set(sent) == {"17066", "42651", "24844"}, sent
            by_id = {c["talentId"]: c for c in (got.get("cards") or [])}
            assert by_id["25876"]["status"] == "pending", by_id["25876"]
            assert by_id["41904"]["status"] == "pending", by_id["41904"]
            for tid in ("17066", "42651", "24844"):
                assert by_id[tid]["status"] == "rejected", (tid, by_id[tid])
    print("吉邦不行不摊到旁人 ok")


def test_jibang_dump_tied_without_open_card():
    """刚推写明吉邦、还没成卡：「吉邦不行」仍只送这批吉邦号。"""
    msgs = [
        {"message_id": "1", "time_text": "2026-03-04 14:10", "sender": "顾问",
         "text": "53952（吉邦-材料研发）: 申请人拥有材料科学博士学位"},
        {"message_id": "2", "time_text": "2026-03-04 14:12", "sender": "顾问",
         "text": "老师，25876 合适吗？", "attachment_name": "精密制造+25876_离散元模拟.doc"},
        {"message_id": "3", "time_text": "2026-03-05 09:17", "sender": "老师",
         "text": "吉邦的还是不行"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True}],
                stances=[lambda cards, text: [
                    {"card_id": str(c.get("id") or ""), "stance": "reject", "evidence": text}
                    for c in cards
                ]],
            )
            got = asyncio.run(R.scan_messages("S:dump", msgs, llm=llm, party_fn=party_fn, full=True))
            sent = [str(c.get("talent_id") or "") for c in llm.last_stance_cards]
            assert sent == ["53952"], sent
            by_id = {c["talentId"]: c for c in (got.get("cards") or [])}
            assert by_id["53952"]["status"] == "rejected", by_id
            assert by_id["25876"]["status"] == "pending", by_id["25876"]
    print("吉邦刚推名单不摊旁人 ok")


def test_scan_progress():
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            llm = FakeLLM(
                offers=[{"is_offer": True, "talent_id": "43338", "company": "金秋", "source": "gemini"}],
                stances=[[{"card_id": "x", "stance": "accept", "evidence": "好"}]],
            )
            rows = [
                {"message_id": "1", "sender": "顾问", "time": "2026-03-01 10:00", "text": "先改申报书请查收"},
                {"message_id": "2", "sender": "顾问", "time": "2026-03-01 10:01", "text": "老师，请问43338您这边需要锁定么？"},
                {"message_id": "3", "sender": "老师", "time": "2026-03-01 10:02", "text": "好的，43338要了"},
            ]
            got = asyncio.run(R.scan_messages("S:prog", rows, llm=llm, party_fn=party_fn))
            p = R.get_scan_progress("S:prog")
            assert p.get("done") is True, p
            assert p.get("running") is False, p
            assert p.get("phase") == "done", p
            assert p.get("batch") == 3, p
            assert p.get("scanned") == 3, p
            assert p.get("total") == 3, p
            assert p.get("created") == 1, p
            assert got["created"] == 1, got
            js = (ROOT / "static" / "wecom-board.js").read_text(encoding="utf-8")
            assert "wecomRecPaintProgress" in js
            assert "wecomRecWatch" in js
            assert "wecomRecFollowOrLoad" in js
            assert "本群已在扫描" in js
            assert "wecom-rec-prog-fill" in (ROOT / "static" / "style.css").read_text(encoding="utf-8")
            idx = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
            assert "wecom-board.js?v=py117" in idx
            assert "mergeReplicaDone" in js
            assert "去重合并" in js
            assert "正在合并停点后的新消息" in js
            assert "mergeWaitKind" in js
            assert "lastP" in js.split("function wecomRecWatch")[1].split("function wecomRecFinish")[0]
            watch = js.split("function wecomRecWatch")[1].split("function wecomRecFinish")[0]
            assert "10000" in watch
            assert "wecomRecWatch(sid, tip, x.j)" in js
            assert "st !== 'accepted'" in js
            assert "st !== 'rejected'" in js
            assert "style.css?v=py142" in idx
            assert "p.phase === 'cancelled'" in js
            assert "p.error" in js
            assert "wecomRecBusy" in js
            assert "wecomRecTimedJson" in js
            assert "wecomRecBody" in js
            assert "wecomRecHideProgress" in js
            assert "AbortController" in js
            assert "wecomRecLoad(true)" in js.split("function wecomRecWatch")[1].split("function wecomRecFinish")[0]
            follow = js.split("function wecomRecFollowOrLoad")[1].split("function wecomRecToggle")[0]
            assert "仍可能在合并或扫描" in follow
            assert "wecomRecWatch(sid" in follow
            watch = js.split("function wecomRecWatch")[1].split("function wecomRecFinish")[0]
            assert "function idle()" in watch
            assert "sawRunning" in watch
            assert "function wecomRecWatch(sid, tip, seed)" in js
    print("scan progress ok")


def main():
    test_blob_includes_filename()
    test_coarse_and_extract()
    test_quote_from_xml_and_keys()
    test_parse_offer_and_stance()
    test_temperature_forced_01()
    test_ack_after_lock_confirm_is_success()
    test_quote_binds_one_of_two_cards()
    test_same_id_new_company_after_reject()
    test_multi_card_array()
    test_store_override_and_export()
    test_routes_wired()
    test_incremental_cursor_and_drop_year_card()
    test_four_digit_kept_when_five_digit_in_chat()
    test_measure_id_not_carded_named_kept()
    test_bare_id_then_ask_uses_gemini_sentence()
    test_msgid_not_talent_id()
    test_teacher_names_ids_not_spray()
    test_split_match_then_ask_then_ok()
    test_batch_five_files_then_want_these()
    test_batch_count_or_time_mismatch()
    test_teacher_take_without_staff_ask()
    test_teacher_plain_shi_is_gemini_accept()
    test_teacher_typo_yaole_from_filename()
    test_hao_not_about_recommend()
    test_list_ids_unclear_no_card()
    test_yancheng_judge_gates()
    test_no_second_card_after_accept()
    test_one_id_one_card_later_reject()
    test_no_id_two_suitable_sends_burst()
    test_org_name_rejects_all_pending()
    test_org_reject_does_not_spray_other_ids()
    test_jibang_dump_tied_without_open_card()
    test_scan_progress()
    test_scan_jobs_mutex_and_parallel()
    test_full_scan_keeps_disk_until_done()
    test_override_blocked_while_scanning()
    test_scan_http_accepts_immediately()
    test_exclusive_full_merge_serial_chat_free()
    test_merge_messages_yields_gil()
    test_merge_messages_progress_callback()
    test_exclusive_full_merge_sync_heartbeats()
    test_full_merge_subprocess_loop_free()
    test_after_cursor_keeps_cursor_and_newer()
    test_page_merge_tail()
    test_search_local_sync()
    test_no_local_no_fallback()
    test_lookup_filename_local_sync()
    test_scan_merge_cancel_sets_cancelled()
    test_after_cursor_not_blocked_by_other_full()
    test_same_session_merge_serial()
    test_merge_elapsed_from_started_at()
    test_full_waiting_session_does_not_pin_global()
    test_search_filename_not_blocked_by_other_full()
    print("all wecom_recommend tests ok")


def test_merge_messages_yields_gil():
    """大群合并仍按原键去重，并定期 time.sleep 让出 GIL。"""
    from app import wecom_client as C

    src = {"id": "pc1", "operator_name": "A"}
    msgs = [
        {
            "message_id": str(i + 1),
            "sender": "顾问",
            "time_text": "2026-03-01 10:00:00",
            "text": "hello %d" % i,
        }
        for i in range(C._MERGE_YIELD_EVERY + 20)
    ]
    sleeps = []
    real_sleep = time.sleep

    def fake_sleep(sec):
        sleeps.append(sec)
        return real_sleep(0)

    with patch.object(C.time, "sleep", fake_sleep):
        got = C.merge_messages([(msgs, src)], "R:yield")
    assert len(got) == len(msgs), len(got)
    assert sleeps, "merge_messages must yield GIL"
    assert all(s == C._MERGE_YIELD_SEC for s in sleeps), sleeps
    print("merge_messages yields GIL ok")


def test_merge_messages_progress_callback():
    from app import wecom_client as C

    src = {"id": "pc1", "operator_name": "A"}
    msgs = [
        {
            "message_id": str(i + 1),
            "sender": "顾问",
            "time_text": "2026-03-01 10:00:00",
            "text": "hello %d" % i,
        }
        for i in range(C._MERGE_YIELD_EVERY + 20)
    ]
    hits = []
    got = C.merge_messages([(msgs, src)], "R:prog", on_progress=lambda p: hits.append(dict(p)))
    assert len(got) == len(msgs), len(got)
    assert hits, "merge_messages must report fuse progress"
    assert hits[-1].get("fused") == len(msgs)
    print("merge_messages progress callback ok")


def _fake_synced_root(sid="R:tmerge"):
    tmp = Path(tempfile.mkdtemp(prefix="wecom_fm_test_"))
    safe = "R_" + str(sid).split(":", 1)[-1]
    for pc, who in (("pcA", "Jia"), ("pcB", "Yi")):
        (tmp / pc / "messages").mkdir(parents=True)
        (tmp / pc / "meta.json").write_text(
            json.dumps({"operator_name": who, "computer_name": pc}),
            encoding="utf-8",
        )
        rows = [
            {
                "message_id": i + 1,
                "sender": "顾问",
                "time_text": "2026-03-01 10:00:0%d" % i,
                "text": "hi %d" % i,
                "session_name": "ce-qun",
            }
            for i in range(3)
        ]
        (tmp / pc / "messages" / (safe + ".json")).write_text(
            json.dumps(rows, ensure_ascii=True), encoding="utf-8",
        )
    return tmp, sid


def test_exclusive_full_merge_sync_heartbeats():
    from app.wecom_full_merge import exclusive_full_merge_sync

    tmp, sid = _fake_synced_root()
    hits = []
    got = exclusive_full_merge_sync(sid, on_progress=lambda p: hits.append(dict(p)), data_root=str(tmp))
    assert got.get("count") == 3, got.get("count")
    assert len(got.get("items") or []) == 3
    steps = [h.get("step") for h in hits]
    assert "pull" in steps, steps
    assert "fuse" in steps or "done" in steps, steps
    print("exclusive full merge sync heartbeats ok")


def test_full_merge_subprocess_loop_free():
    from app.wecom_full_merge import run_exclusive_full_merge_async

    tmp, sid = _fake_synced_root("R:tsub")
    hits = []

    async def body():
        async def merge():
            return await run_exclusive_full_merge_async(
                sid,
                on_progress=lambda p: hits.append(dict(p)),
                data_root=str(tmp),
            )

        async def ping():
            delays = []
            for _ in range(8):
                t0 = time.time()
                await asyncio.sleep(0.02)
                delays.append(time.time() - t0)
            return delays

        return await asyncio.gather(merge(), ping())

    data, delays = asyncio.run(body())
    assert data.get("count") == 3, data
    assert all(d < 0.2 for d in delays), delays
    assert any((h.get("step") in ("pull", "fuse", "done", "sources")) for h in hits), hits[:3]
    print("full merge subprocess loop free ok")


def test_after_cursor_keeps_cursor_and_newer():
    from app.wecom_full_merge import merge_local_sync

    tmp, sid = _fake_synced_root("R:tcur")
    got = merge_local_sync(sid, mode="after_cursor", after_cursor="2", data_root=str(tmp))
    ids = [str(m.get("message_id")) for m in (got.get("items") or [])]
    assert ids[0] == "2", ids
    assert "1" not in ids, ids
    assert "3" in ids, ids
    print("after cursor keeps cursor and newer ok")


def test_page_merge_tail():
    from app.wecom_full_merge import merge_local_sync

    tmp, sid = _fake_synced_root("R:tpage")
    got = merge_local_sync(sid, mode="page", tail=True, limit=2, data_root=str(tmp))
    ids = [str(m.get("message_id")) for m in (got.get("items") or [])]
    assert ids == ["2", "3"], ids
    assert got.get("hasEarlier") is True, got
    print("page merge tail ok")


def test_search_local_sync():
    from app.wecom_full_merge import merge_local_sync

    tmp, sid = _fake_synced_root("R:tsearch")
    got = merge_local_sync(sid, mode="search", q="hi 1", limit=10, data_root=str(tmp))
    assert got.get("count") >= 1, got
    assert got.get("readMode") == "local", got
    print("search local sync ok")


def test_no_local_no_fallback():
    from unittest.mock import patch
    from app import wecom_client as W
    from app import wecom_local as L

    async def body():
        with patch.object(L, "available", return_value=False):
            try:
                await W.list_merged_messages("R:none", full=True)
            except W.WecomError as e:
                return e.code
            return "ok"

    assert asyncio.run(body()) == "NO_LOCAL"
    print("no local no fallback ok")


def test_exclusive_full_merge_serial_chat_free():
    """两路推荐全量合并不能叠跑；默认 to_thread（聊天）不被那一路堵住。"""
    from app.wecom_client import exclusive_full_merge

    live = {"n": 0, "max": 0}

    def work(tag):
        live["n"] += 1
        live["max"] = max(live["max"], live["n"])
        time.sleep(0.08)
        live["n"] -= 1
        return tag

    async def body():
        a, b = await asyncio.gather(
            exclusive_full_merge(work, "a"),
            exclusive_full_merge(work, "b"),
        )
        assert live["max"] == 1, live

        async def occupy():
            return await exclusive_full_merge(work, "c")

        async def chat():
            await asyncio.sleep(0.01)
            t0 = time.time()
            await asyncio.to_thread(time.sleep, 0.02)
            return time.time() - t0

        c, dt = await asyncio.gather(occupy(), chat())
        return a, b, c, dt

    a, b, c, dt = asyncio.run(body())
    assert sorted([a, b]) == ["a", "b"], (a, b)
    assert c == "c"
    assert dt < 0.07, dt
    print("exclusive full merge serial, chat free ok")


def test_scan_jobs_mutex_and_parallel():
    async def body():
        for sid in ("S:a", "S:b", "S:ja", "S:jb"):
            R.release_scan_job(sid)
        assert R.claim_scan_job("S:a") is True
        assert R.claim_scan_job("S:a") is False
        assert R.scan_job_running("S:a") is True
        R.release_scan_job("S:a")
        assert R.scan_job_running("S:a") is False
        assert R.claim_scan_job("S:a") is True
        assert R.claim_scan_job("S:b") is True
        R.release_scan_job("S:a")
        R.release_scan_job("S:b")

        live = []

        async def slow(sid):
            live.append(sid)
            await asyncio.sleep(0.08)
            live.append(sid + "-done")
            return sid

        async def launch(sid):
            assert R.claim_scan_job(sid) is True
            t = asyncio.create_task(slow(sid))
            R.bind_scan_job(sid, t)
            return await t

        a, b = await asyncio.gather(launch("S:ja"), launch("S:jb"))
        assert a == "S:ja" and b == "S:jb"
        assert live[0] in ("S:ja", "S:jb") and live[1] in ("S:ja", "S:jb")
        assert "S:ja-done" in live and "S:jb-done" in live
        assert R.scan_job_running("S:ja") is False
        assert R.scan_job_running("S:jb") is False

        with tempfile.TemporaryDirectory() as td:
            with patch.object(S, "_STORE_DIR", Path(td)):
                class SlowLLM(FakeLLM):
                    async def judge_offer(self, window_text, window_msgs):
                        await asyncio.sleep(0.05)
                        return await super().judge_offer(window_text, window_msgs)

                rows = [
                    {"message_id": "1", "sender": "顾问", "time": "2026-03-01 10:00",
                     "text": "老师，请问43338您这边需要锁定么？"},
                ]
                async def run_one(sid):
                    return await R.scan_messages(
                        sid, rows,
                        llm=SlowLLM(offers=[{"is_offer": True, "talent_id": "43338"}]),
                        party_fn=party_fn, full=True,
                    )
                g1, g2 = await asyncio.gather(run_one("S:p1"), run_one("S:p2"))
                assert g1["created"] == 1 and g2["created"] == 1

    asyncio.run(body())
    print("scan jobs mutex and parallel ok")


def test_full_scan_keeps_disk_until_done():
    """全量扫中途和失败都不写活文件；成功结束才整份替换。"""
    sid = "S:full-keep"
    old = {
        "id": "old1", "talent_id": "11111", "company": "旧企", "status": "accepted",
        "ask_time": "2026/03/01 09:00", "ask_sender": "顾问",
    }
    rows = [
        {"message_id": "1", "sender": "顾问", "time": "2026-03-01 10:00",
         "text": "老师，请问43338您这边需要锁定么？"},
        {"message_id": "2", "sender": "老师", "time": "2026-03-01 10:01", "text": "好的，43338要了"},
    ]
    with tempfile.TemporaryDirectory() as td:
        with patch.object(S, "_STORE_DIR", Path(td)):
            pack = S.empty_pack(sid)
            pack["cards"] = [dict(old)]
            pack["scan_cursor"] = "9"
            S.save_session(pack)
            gate = asyncio.Event()

            class HoldLLM(FakeLLM):
                async def judge_offer(self, window_text, window_msgs):
                    await gate.wait()
                    return await super().judge_offer(window_text, window_msgs)

            async def body():
                task = asyncio.create_task(R.scan_messages(
                    sid, rows,
                    llm=HoldLLM(
                        offers=[{"is_offer": True, "talent_id": "43338", "company": "金秋"}],
                        stances=[_accept_all],
                    ),
                    party_fn=party_fn, full=True,
                ))
                for _ in range(50):
                    if R.get_scan_progress(sid).get("phase") in ("offer", "scanning"):
                        await asyncio.sleep(0.02)
                        break
                    await asyncio.sleep(0.01)
                mid = S.load_session(sid)
                assert [c.get("talent_id") for c in (mid.get("cards") or [])] == ["11111"], mid
                assert mid.get("scan_cursor") == "9", mid
                gate.set()
                got = await task
                ids = [c.get("talentId") for c in (got.get("cards") or [])]
                assert "11111" not in ids, got
                assert "43338" in ids, got
                disk = S.load_session(sid)
                assert [c.get("talent_id") for c in (disk.get("cards") or [])] == ["43338"], disk

            asyncio.run(body())

            pack2 = S.empty_pack(sid)
            pack2["cards"] = [dict(old)]
            S.save_session(pack2)

            def boom_party(sender, platform="wecom", data=None):
                raise RuntimeError("boom-party")

            raised = False
            try:
                asyncio.run(R.scan_messages(
                    sid, rows, llm=FakeLLM(), party_fn=boom_party, full=True,
                ))
            except RuntimeError as e:
                raised = "boom-party" in str(e)
            assert raised
            failed = S.load_session(sid)
            assert [c.get("talent_id") for c in (failed.get("cards") or [])] == ["11111"], failed
            p = R.get_scan_progress(sid)
            assert p.get("phase") == "error", p
            assert "boom-party" in str(p.get("error") or "")
    print("full scan keeps disk until done ok")


def test_override_blocked_while_scanning():
    sid = "S:ov-busy"
    R.release_scan_job(sid)
    assert R.claim_scan_job(sid) is True
    try:
        try:
            R.ensure_scan_idle(sid)
            raise AssertionError("should block")
        except PermissionError as e:
            assert "结束后再改判" in str(e)
    finally:
        R.release_scan_job(sid)
    R.ensure_scan_idle(sid)
    print("override blocked while scanning ok")


def test_scan_http_accepts_immediately():
    from fastapi.testclient import TestClient
    from app.main import app
    from app import auth
    from app import wecom_client as W

    sid = "R:http-scan-now"
    sid_busy = "R:http-scan-busy"
    R.release_scan_job(sid)
    R.release_scan_job(sid_busy)

    def fake_user(token):
        if token == "t-user":
            return {"id": 2, "role": "user", "username": "bob", "status": "active"}
        return None

    async def hold_merge(session_id, **kwargs):
        assert kwargs.get("full") is True, kwargs
        assert kwargs.get("exclusive") is True, kwargs
        await asyncio.sleep(0.35)
        return {"items": []}

    with patch.object(auth, "user_by_token", side_effect=fake_user), \
            patch.object(W, "list_merged_messages", side_effect=hold_merge):
        c = TestClient(app, raise_server_exceptions=False)
        headers = {"Authorization": "Bearer t-user"}
        t0 = time.time()
        r = c.post(
            "/api/wecom/recommend-scan",
            json={"session_id": sid, "full": False},
            headers=headers,
        )
        elapsed = time.time() - t0
        assert r.status_code == 200, r.text
        body = r.json()
        assert body.get("accepted") is True, body
        assert body.get("running") is True, body
        assert elapsed < 0.3, elapsed
    assert R.claim_scan_job(sid_busy) is True
    try:
        with patch.object(auth, "user_by_token", side_effect=fake_user):
            c = TestClient(app, raise_server_exceptions=False)
            headers = {"Authorization": "Bearer t-user"}
            r2 = c.post(
                "/api/wecom/recommend-scan",
                json={"session_id": sid_busy},
                headers=headers,
            )
            assert r2.status_code == 200, r2.text
            assert r2.json().get("busy") is True, r2.text
            r3 = c.post(
                "/api/wecom/recommend/override",
                json={"session_id": sid_busy, "card_id": "x1", "status": "accepted"},
                headers=headers,
            )
            assert r3.status_code == 409, r3.text
            assert "扫描" in str(r3.json().get("detail") or "")
    finally:
        R.release_scan_job(sid_busy)
    print("scan http accepts immediately ok")


def test_lookup_filename_local_sync():
    from app.wecom_full_merge import merge_local_sync

    tmp, sid = _fake_synced_root("R:tfname")
    safe = "R_" + str(sid).split(":", 1)[-1]
    pc = tmp / "pcA" / "messages" / (safe + ".json")
    rows = json.loads(pc.read_text(encoding="utf-8"))
    rows[1]["attachment_name"] = "shot-43338.png"
    pc.write_text(json.dumps(rows, ensure_ascii=True), encoding="utf-8")
    got = merge_local_sync(sid, mode="filename", message_id=2, data_root=str(tmp))
    assert got.get("filename") == "shot-43338.png", got
    print("lookup filename local sync ok")


def test_after_cursor_not_blocked_by_other_full():
    """扫新只占本群锁，不跟别的群全量挤一把。"""
    from app import wecom_client as C

    async def body():
        C._bind_merge_locks()
        full = C._exclusive_lock()
        await full.acquire()
        hits = []

        async def spawn():
            hits.append("ran")
            return {"ok": True}

        try:
            t0 = time.time()
            got = await C._run_with_merge_locks(
                "after_cursor", "R:scan-new", lambda p: hits.append(p), spawn,
            )
            dt = time.time() - t0
            return dt, hits, got
        finally:
            full.release()

    dt, hits, got = asyncio.run(body())
    assert got == {"ok": True}, got
    assert "ran" in hits, hits
    assert dt < 0.3, dt
    print("after cursor not blocked by other full ok")


def test_same_session_merge_serial():
    """同一群合并串行。"""
    from app import wecom_client as C

    live = {"n": 0, "max": 0}

    async def spawn():
        live["n"] += 1
        live["max"] = max(live["max"], live["n"])
        await asyncio.sleep(0.05)
        live["n"] -= 1
        return 1

    async def body():
        C._bind_merge_locks()
        await asyncio.gather(
            C._run_with_merge_locks("after_cursor", "R:same", None, spawn),
            C._run_with_merge_locks("page", "R:same", None, spawn),
        )
        return live["max"]

    assert asyncio.run(body()) == 1
    print("same session merge serial ok")


def test_full_waiting_session_does_not_pin_global():
    """本群扫新占着本群锁时，冲进来的全量在本群门口等，不空占全机锁。"""
    from app import wecom_client as C

    async def body():
        C._bind_merge_locks()
        sess = C._session_lock("R:suz")
        await sess.acquire()
        ran = []

        async def spawn_suz():
            ran.append("suz")
            return "suz"

        async def spawn_wj():
            ran.append("wj")
            return "wj"

        t_suz = asyncio.create_task(
            C._run_with_merge_locks("full", "R:suz", None, spawn_suz)
        )
        await asyncio.sleep(0.05)
        got = await asyncio.wait_for(
            C._run_with_merge_locks("full", "R:wj", None, spawn_wj),
            timeout=1.0,
        )
        assert got == "wj"
        assert "wj" in ran
        assert "suz" not in ran
        assert t_suz.done() is False
        sess.release()
        assert await asyncio.wait_for(t_suz, timeout=1.0) == "suz"
        assert "suz" in ran

    asyncio.run(body())
    print("full waiting session does not pin global ok")


def test_search_filename_not_blocked_by_other_full():
    """搜索和查附件名只占本群锁，不跟别的群全量挤一把。"""
    from app import wecom_client as C

    src = (ROOT / "app" / "wecom_client.py").read_text(encoding="utf-8")
    search_fn = src.split("async def search(")[1].split("async def lookup_message_filename")[0]
    lookup_fn = src.split("async def lookup_message_filename")[1].split("def _filename_from_cd")[0]
    assert "_run_with_merge_locks" in search_fn
    assert "_exclusive_lock" not in search_fn
    assert "_run_with_merge_locks" in lookup_fn
    assert "_exclusive_lock" not in lookup_fn

    async def body():
        C._bind_merge_locks()
        full = C._exclusive_lock()
        await full.acquire()
        hits = []

        async def spawn():
            hits.append("ran")
            return {"ok": True}

        try:
            t0 = time.time()
            a = await C._run_with_merge_locks("search", "R:q", None, spawn)
            b = await C._run_with_merge_locks("filename", "R:q", None, spawn)
            dt = time.time() - t0
            return dt, hits, a, b
        finally:
            full.release()

    dt, hits, a, b = asyncio.run(body())
    assert a == {"ok": True} and b == {"ok": True}, (a, b)
    assert hits == ["ran", "ran"], hits
    assert dt < 0.3, dt
    print("search filename not blocked by other full ok")


def test_merge_elapsed_from_started_at():
    """点按钮后的用时按 mergeStartedAt 往前走。"""
    sid = "S:elapsed"
    R.set_scan_progress(
        sid, running=True, phase="merging",
        mergeStartedAt=time.time() - 12, mergeElapsedSec=0,
    )
    p = R.get_scan_progress(sid)
    assert p.get("mergeElapsedSec") >= 11, p
    print("merge elapsed from started at ok")


def test_scan_merge_cancel_sets_cancelled():
    from fastapi.testclient import TestClient
    from app.main import app
    from app import auth
    from app import wecom_client as W

    sid = "R:http-scan-cancel"
    R.release_scan_job(sid)

    def fake_user(token):
        if token == "t-user":
            return {"id": 2, "role": "user", "username": "bob", "status": "active"}
        return None

    async def boom_merge(session_id, **kwargs):
        raise asyncio.CancelledError()

    with patch.object(auth, "user_by_token", side_effect=fake_user), \
            patch.object(W, "list_merged_messages", side_effect=boom_merge):
        c = TestClient(app, raise_server_exceptions=False)
        r = c.post(
            "/api/wecom/recommend-scan",
            json={"session_id": sid, "full": False},
            headers={"Authorization": "Bearer t-user"},
        )
        assert r.status_code == 200, r.text
        time.sleep(0.2)
        p = R.get_scan_progress(sid)
        assert p.get("phase") == "cancelled", p
        assert p.get("running") is False, p
        assert p.get("done") is True, p
    R.release_scan_job(sid)
    print("scan merge cancel sets cancelled ok")


if __name__ == "__main__":
    main()
