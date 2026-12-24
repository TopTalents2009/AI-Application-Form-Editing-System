# -*- coding: utf-8 -*-
"""冶金园：禁止生造本科；产品名称/应用推广必须改正文；疑问式 S5 仍剔除。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.edit_validate import (
    filter_heading_only_edits, filter_question_only_edits, is_question_only_opinion,
    has_master_record, sanitize_invented_edu_edits, validate_structured_edits,
    detect_work_plan_gaps,
)
from app.hj_form import qm_work_plan_span, split_qm_sections, slice_qm_section
from app.manual_fill import (
    promote_unknown_to_manual_edits, realize_product_promo_edits,
    clip_replace_to_located_span, expand_job_duty_contrib_edits,
    collapse_linked_duty_edits, align_related_peer_edits,
    split_fit_too_small_edits,
)


APP = (
    "教育经历（从本科填起，按时间顺序排列）\n"
    "时间\n国家\n院校\n专业\n学位\n"
    "2016-09-06 -\n2018-05-15\n美国加州大学伯克利分校\n工程科学\n硕士\n"
    "2018-06-07 -\n2022-05-14\n博士\n"
    "①重要履历\n申报人博士毕业于美国加州大学伯克利分校。\n"
    "②主要技术能力\n"
    "成功开发出一种兼具高耐久性与优异热稳定性的新型高强度结构胶粘剂，"
    "在铝制基材的搭接剪切测试中，相较传统胶粘剂，其剪切强度大幅提升了5倍以上，"
    "附着强度可稳定达到16MPa，成果直击我国高端制造领域核心胶粘材料长期依赖进口的痛点。\n"
    "成果转化情况\n"
    "该成果以产业化应用与技术服务形式落地，与材料制造及生物医疗器械生产单位合作，"
    "应用于航空航天结构胶粘剂、人体植入物润滑涂层及可持续塑料改性场景。\n"
)

POOL = (
    "主要学历\n"
    "校名称 美国加州大学伯克利分校 学位 硕士 开始时间 2013-09-06 结束时间 2018-05-15\n"
    "实践情况 在本硕连读阶段，申报人聚焦机械工程。\n"
    "校名称 美国加州大学伯克利分校 学位 博士 开始时间 2018-06-07 结束时间 2022-05-14\n"
)


def test_no_invented_bachelor():
    clauses = [{
        "cid": "S1", "sourceId": "S1", "section": "教育",
        "clause": "补充从本科起填的教育经历信息",
        "opinion": "1. 缺少本科信息\n标注原文：教育经历（从本科填起，按时间顺序排列）",
    }]
    edits = [{
        "find": "教育经历（从本科填起，按时间顺序排列）\n时间\n国家\n院校\n专业\n学位\n2016-09-06 -",
        "replace": (
            "教育经历（从本科填起，按时间顺序排列）\n时间\n国家\n院校\n专业\n学位\n"
            "2013-09-06 -\n2016-09-05\n美国加州大学伯克利分校\n工程科学\n学士\n2016-09-06 -"
        ),
        "clauseId": "S1",
        "clause": "1. 缺少本科信息",
        "opinion": clauses[0]["opinion"],
        "section": "教育",
    }]
    out, issues = sanitize_invented_edu_edits(edits, APP, POOL, clauses)
    assert out == [], out
    assert any("无依据学历" in x and "学士" in x for x in issues), issues
    print("no invented bachelor ok")


def test_keep_bachelor_when_pool_has_it():
    pool = POOL + "\n学位 学士 开始时间 2009-09-01 校名称 某大学\n"
    edits = [{
        "find": "2016-09-06 -\n2018-05-15\n美国加州大学伯克利分校\n工程科学\n硕士",
        "replace": (
            "2009-09-01 - 2013-06-30\n某大学\n工程科学\n学士\n"
            "2016-09-06 -\n2018-05-15\n美国加州大学伯克利分校\n工程科学\n硕士"
        ),
        "clauseId": "S1",
        "section": "教育",
        "opinion": "1. 缺少本科信息",
    }]
    out, issues = sanitize_invented_edu_edits(edits, APP, pool, [{"cid": "S1", "opinion": "缺少本科信息"}])
    assert len(out) == 1, (out, issues)
    assert "学士" in out[0]["replace"]
    print("keep bachelor when pool has it ok")


def test_product_heading_retargets_body():
    clauses = [{
        "cid": "S2", "sourceId": "S2", "section": "项目",
        "clause": "补充具体产品名称及应用推广情况",
        "opinion": "2. 建议给出具体产品名称和应用推广情况\n标注原文：剂，其剪切强度大幅提升了5倍以上，附着强度可稳定达到16MPa",
    }]
    heading = {
        "find": "一、申报人基本情况",
        "replace": "（一）申报人基本情况",
        "clauseId": "S2",
        "clause": clauses[0]["clause"],
        "opinion": clauses[0]["opinion"],
        "section": "项目",
    }
    kept, issues = filter_heading_only_edits([heading], clauses, APP)
    assert len(kept) == 1, (kept, issues)
    assert not any("已剔除" in x for x in issues)
    out, notes = realize_product_promo_edits(kept, clauses, APP)
    assert len(out) == 1, (out, notes)
    row = out[0]
    assert "16MPa" in row["find"], row["find"]
    assert "16MPa" in row["replace"]
    assert row["replace"] != row["find"]
    assert "应用" in row["replace"] or "结构胶" in row["replace"]
    print("product heading retargets body ok", row["find"][:40], "=>", row["replace"][-40:])


def test_product_missing_clause_filled():
    clauses = [{
        "cid": "S2", "section": "项目",
        "clause": "补充具体产品名称及应用推广情况",
        "opinion": "建议给出具体产品名称和应用推广情况\n标注原文：16MPa",
    }]
    out, notes = realize_product_promo_edits([], clauses, APP)
    assert out and "16MPa" in out[0]["find"]
    assert out[0]["replace"] != out[0]["find"]
    print("product missing clause filled ok")


def test_missing_bachelor_goes_manual_yellow():
    clauses = [{
        "cid": "S1", "sourceId": "S1", "section": "教育",
        "clause": "补充从本科起填的教育经历信息",
        "opinion": "1. 缺少本科信息\n标注原文：教育经历（从本科填起，按时间顺序排列）",
    }]
    fake = [{
        "find": "教育经历（从本科填起，按时间顺序排列）\n时间\n国家\n院校\n专业\n学位\n2016-09-06 -",
        "replace": (
            "教育经历（从本科填起，按时间顺序排列）\n时间\n国家\n院校\n专业\n学位\n"
            "2013-09-06 -\n2016-09-05\n美国加州大学伯克利分校\n工程科学\n学士\n2016-09-06 -"
        ),
        "clauseId": "S1",
        "clause": clauses[0]["clause"],
        "opinion": clauses[0]["opinion"],
        "section": "教育",
    }]
    dropped, issues = sanitize_invented_edu_edits(fake, APP, POOL, clauses)
    assert dropped == []
    leftovers = list(issues)
    edits, lo, n = promote_unknown_to_manual_edits(clauses, dropped, leftovers, APP)
    assert n == 1, (n, edits, lo)
    row = edits[0]
    assert row.get("manualFill") is True
    assert "教育经历" in row["find"]
    assert row["replace"] == row["find"]
    assert "需人工补充" in str(row.get("opinionGemini") or "")
    assert any("已转人工复核" in x for x in lo)
    print("missing bachelor goes manual yellow ok")


def test_question_s5_still_dropped():
    op = "5. 公司一般无法独立完成这个指标吧？\n标注原文：培养硕士/博士研究生5名"
    assert is_question_only_opinion(op)
    edits = [{
        "find": "培养硕士/博士研究生5名",
        "replace": "与高校联合培养硕士/博士研究生",
        "clauseId": "S5",
        "clause": "调整培养硕博指标",
        "opinion": op,
    }]
    kept, issues = filter_question_only_edits(edits, [{"cid": "S5", "opinion": op, "clause": "调整培养硕博指标"}])
    assert kept == []
    assert any("疑问式意见" in x for x in issues)
    print("question S5 still dropped ok")


def test_rewrite_keeps_biomed_off_frontier():
    from app.manual_fill import realize_rewrite_question_edits
    app = (
        "所属前沿领域\n脑科学\n"
        "申报人所属技术领域\n生物医药产业 - 生物医学工程\n"
        "①重要履历\n申报人是自身技术创业家与光成像专家。曾于新加坡国立大学深造。\n"
    )
    clauses = [
        {"cid": "S1", "opinion": "1. （依托企业是光学仪器方向，脑科学合适吗？）\n标注原文：脑科学"},
        {"cid": "S2", "opinion": "2. （填写生物医药显然不妥当）\n标注原文：生物医药产业 - 生物医学工程"},
        {"cid": "S3", "opinion": "3. （叙述混乱。技术创业家表述不符合习惯）\n标注原文：术创业家与光成像专家。"},
    ]
    edits = [
        {"find": "所属前沿领域\n脑科学", "replace": "所属前沿领域\n高端仪器",
         "clauseId": "S2", "opinion": clauses[1]["opinion"], "clause": clauses[1]["opinion"]},
        {"find": "所属前沿领域\n脑科学", "replace": "履历改写误挂前沿领域",
         "clauseId": "S3", "opinion": clauses[2]["opinion"], "clause": clauses[2]["opinion"]},
        {"find": "脑科学", "replace": "智能光电",
         "clauseId": "S1", "opinion": clauses[0]["opinion"]},
    ]
    out, issues = realize_rewrite_question_edits(edits, clauses, app)
    by = {}
    for e in out:
        by.setdefault(str(e.get("clauseId")), []).append(e)
    assert by["S1"][0]["find"].find("脑科学") >= 0 or "前沿" in by["S1"][0]["find"]
    for e in by["S2"]:
        assert "脑科学" not in e["find"], e
        assert "技术领域" in e["find"] or "生物医药" in e["find"]
    for e in by["S3"]:
        assert "所属前沿领域" not in e["find"], e
        assert "创业家" in e["find"] or "履历" in e["find"] or "光成像" in e["find"]
    print("rewrite keeps biomed off frontier ok")


def test_missing_master_goes_unknown():
    from app.edit_validate import sanitize_invented_edu_edits
    from app.manual_fill import promote_unknown_to_manual_edits
    app = (
        "教育经历（从本科填起，按时间顺序排列）\n"
        "时间\n国家\n院校\n专业\n学位\n本科、硕士、博士\n"
        "2010.09.01-2014.08.31\n新加坡国立大学\n光学生物成像\n博士（直博）\n"
    )
    pool = "校名称 新加坡国立大学 学位 博士 开始时间 2010-09-01\n"
    clauses = [{
        "cid": "S6", "section": "教育",
        "clause": "补充硕士",
        "opinion": "6. （缺少硕士经历，即使是直博，实践上有断层）\n标注原文：博士（直博）",
    }]
    fake = [{
        "find": "2010.09.01-2014.08.31\n新加坡国立大学\n光学生物成像\n博士（直博）",
        "replace": "本科毕业后全职工作后直博。2010.09.01-2014.08.31\n新加坡国立大学\n光学生物成像\n博士（直博）",
        "clauseId": "S6", "opinion": clauses[0]["opinion"], "section": "教育",
    }]
    dropped, issues = sanitize_invented_edu_edits(fake, app, pool, clauses)
    assert dropped == [], dropped
    assert any("硕士" in x for x in issues)
    edits, lo, n = promote_unknown_to_manual_edits(clauses, dropped, issues, app)
    assert n == 1
    assert edits[0].get("manualFill") is True
    kept_auto, lo2, n2 = promote_unknown_to_manual_edits(clauses, fake, issues, app)
    assert n2 == 1
    s6_rows = [e for e in kept_auto if str(e.get("clauseId")) == "S6"]
    assert s6_rows and all(e.get("manualFill") is True for e in s6_rows)
    assert all("全职工作后直博" not in str(e.get("replace") or "") for e in s6_rows)
    kept3, lo3, n3 = promote_unknown_to_manual_edits(clauses, fake, [], app)
    assert n3 == 1
    assert all(e.get("manualFill") is True for e in kept3 if str(e.get("clauseId")) == "S6")
    miss = dict(clauses[0], opinion="6. （缺失硕士经历，即使是直博）\n标注原文：博士（直博）")
    dropped2, issues2 = sanitize_invented_edu_edits(fake, app, pool, [miss])
    assert dropped2 == [], dropped2
    assert any("硕士" in x for x in issues2)
    print("missing master goes unknown ok")


def test_form_header_is_not_master_record():
    app = (
        "教育经历（从本科填起，按时间顺序排列）\n"
        "时间 国家 院校 专业 学位\n本科、硕士、博士\n"
        "2010.09.01-2014.08.31\n新加坡国立大学\n光学生物成像\n博士（直博）\n"
    )
    assert has_master_record(app) is False
    assert has_master_record(APP) is True
    print("form header is not master record ok")


def test_job_card_header_not_in_gemini():
    app = (
        "研究工程师 /Research Engineer\n"
        "研究工程师\n"
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "在保证信号高保真度的前提下，系统功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。\n"
    )
    find = (
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "在保证信号高保真度的前提下，系统功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。"
    )
    bloated = (
        "2009.03.15-2010.08.18\n"
        "下一代智能网络研究中心/Next Generation Intelligent Networks Research Center\n"
        "研究工程师 /Research Engineer\n"
        "研究工程师\n"
        "①职务职责：申报人担任研究工程师，负责面向产前监护机电仪器的微弱传感采集与硬件研发。\n"
        "②贡献：申报人攻克了多源生理参数检测中的光电机电集成难题，解决了微弱信号动态失真瓶颈。通过优化低功耗无"
    )
    clipped = clip_replace_to_located_span(find, bloated)
    assert clipped.startswith("①职务职责")
    assert "2009.03.15" not in clipped
    assert "下一代智能网络" not in clipped
    out, _ = expand_job_duty_contrib_edits([{
        "find": find, "replace": bloated, "opinionGemini": bloated,
        "clauseId": "S7",
        "opinion": "7. （这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？！！！）",
    }], app)
    row = out[0]
    for blob in (row["find"], row["replace"], row.get("opinionGemini") or ""):
        assert "2009.03.15" not in blob, blob[:80]
        assert "下一代智能网络" not in blob
        assert blob.strip().startswith("①职务职责")
    assert row["replace"].rstrip().endswith("。") or row["replace"].rstrip().endswith("%。")
    assert "通过优化低功耗无" not in row["replace"]
    assert "光电" in row["replace"] or "传感" in row["replace"] or "仪器" in row["replace"]
    print("job card header not in gemini ok")


def test_job_card_tail_not_in_replace():
    """①② 的修改后不得带上下一张工作卡的序号/日期/单位/职务。"""
    from app.manual_fill import clip_edits_to_located_span
    find_ceo = (
        "①职务职责：作为首席执行官兼董事，主导了全自动驾驶感知系统的规模化应用。\n"
        "②贡献：攻克了复杂工业场景下激光雷达 与多传感器的无靶标自动标定难题，将标定精度提升至0.1°与2cm以内。"
        "该算法显著增强了感知系统在港口扬尘、矿山振动等极端环境下的鲁棒性，使目标检测准确率提升了15%。"
        "通过推动感知系统在200余台全自动驾驶装备上的量产部署，实现了标定参数的在线实时补偿，系统失效频率降低了40%。"
    )
    bloated_ceo = (
        "①职务职责：作为首席执行官兼董事，负责工业级激光雷达等精密光学传感仪器的战略规划与核心研发攻关。\n"
        "②贡献：攻克了严苛工业场景下激光雷达与光学测量仪器的在线精密标定难题，将仪器光轴标定精度提升至0.1°以内。"
        "研制了高鲁棒性光学仪器校准与抗扰模组，增强了光学镜头在粉尘与振动环境下的探测稳定性，使仪器检测准确率提升15%。"
        "推动该精密标定技术在200余台工业光学测量设备上量产应用，实现了光学校准参数的在线动态补偿，光电仪器失效频率降低40%。\n"
        "7\n2026.02.26-至今\n某光学仪器公司\n联合创始人兼首席产品官 /Co-founder & CPO。"
    )
    clipped = clip_replace_to_located_span(find_ceo, bloated_ceo)
    assert clipped.startswith("①职务职责")
    assert "2026.02.26" not in clipped, clipped[-80:]
    assert "联合创始人兼首席产品官" not in clipped
    assert "某光学仪器公司" not in clipped
    assert "降低40%。" in clipped

    find_meter = (
        "①职务职责：作为仪表工程师，负责能源开采现场精密控制系统的架构维护与优化。\n"
        "②贡献：针对油气生产环境中最高150℃、70MPa的高温高压极端工况，成功攻克现场仪表信号传输稳定性难题，将信号丢包率降至0.1%以下。"
        "通过对200余个自动化控制回路的精密调控与传感器深度校准，实现生产数据毫秒级实时采集，数据准确率提升至99.9%。"
        "全面保障了工业自动化系统在复杂环境下的长周期稳定运行。"
    )
    bloated_meter = (
        "①职务职责：作为仪表工程师，负责能源开采现场精密控制系统的架构维护与优化。\n"
        "②贡献：申报人针对油气生产环境中最高150℃、70MPa的高温高压极端工况，成功攻克现场仪表信号传输稳定性难题，将信号丢包率降至0.1%以下。"
        "通过对200余个自动化控制回路的精密调控与传感器深度校准，实现生产数据毫秒级实时采集，数据准确率提升至99.9%。"
        "全面保障了工业自动化系统在复杂环境下的长周期稳定运行。\n"
        "2009.03.15-2010.08.18\n下一代智能网络研究中心/Next Generation Intelligent Networks Research Center\n"
        "研究工程师 /Research Engineer\n研究工程师。"
    )
    clipped2 = clip_replace_to_located_span(find_meter, bloated_meter)
    assert "2009.03.15" not in clipped2, clipped2[-80:]
    assert "下一代智能网络" not in clipped2
    assert "研究工程师" not in clipped2
    assert "99.9%" in clipped2
    assert clipped2.strip().endswith("。")

    app = (
        find_ceo + "\n7\n2026.02.26-至今\n某光学仪器公司\n"
        "联合创始人兼首席产品官 /Co-founder & CPO。\n" + find_meter + "\n"
        "2009.03.15-2010.08.18\n下一代智能网络研究中心\n研究工程师 /Research Engineer\n"
    )
    out, _ = expand_job_duty_contrib_edits([{
        "find": find_ceo, "replace": bloated_ceo, "opinionGemini": bloated_ceo,
        "clauseId": "S13",
        "opinion": "这段表述有疑问，申报人学的是光学仪器，怎么会去做自动驾驶感知系统？",
    }], app)
    row = out[0]
    for blob in (row["find"], row["replace"], row.get("opinionGemini") or ""):
        assert "2026.02.26" not in blob, blob[-90:]
        assert "某光学仪器公司" not in blob
        assert "仪表工程师" not in blob
        assert blob.strip().startswith("①职务职责")
    span_out, notes = clip_edits_to_located_span([{
        "find": find_meter, "replace": bloated_meter, "opinionGemini": bloated_meter,
        "clauseId": "S16",
    }])
    assert "2009.03.15" not in span_out[0]["replace"]
    assert "下一代智能网络" not in span_out[0]["opinionGemini"]
    assert any("定位范围" in x for x in notes)
    print("job card tail not in replace ok")


def test_expand_truncated_finds_to_sentence():
    from app.plan_link import expand_truncated_find_edits
    app = (
        "成功开发出一种新型高强度结构胶粘剂，其剪切强度大幅提升了5倍以上，"
        "附着强度可稳定达到16MPa，成果直击我国高端制造领域核心胶粘材料长期依赖进口的痛点。"
        "③标志性成果\n凭借核心技术荣获创新奖。\n"
        "核心原材料高度依赖进口，严重制约了我国战略性新兴产业的供应链安全与自主可控。\n"
        "耐高温\n封装技术的国产替代已成为解决“ 卡脖子 ”困境、保障战略性新兴产业供应链安全的\n迫切需求。"
    )
    e1 = {
        "find": "剂，其剪切强度大幅提升了5倍以上，附着强度可稳定达到16MPa，成果直击我国高端",
        "replace": "剂（JH-800），其剪切强度大幅提升了5倍以上，附着强度可稳定达到16MPa，成果直击我国高端",
    }
    e2 = {
        "find": "料高度依赖进 口，严重制约了我国战略性新兴产业的供应链安全与自主可控。",
        "replace": "料高度依赖进口，严重制约了我国航空航天、高端芯片等战略性新兴产业的供应链安全与自主可控。",
    }
    e3 = {
        "find": "耐高温\n封装技术的国产替代已成为解决“ 卡脖子 ”困境、保障战略性新兴产业供应链安全的\n迫切需求。",
        "replace": "耐高温\n封装技术的国产替代已成为解决“ 卡脖子 ”困境、保障集成电路供应链安全的\n迫切需求。",
    }
    out, n = expand_truncated_find_edits([e1, e2, e3], app)
    assert n >= 2, (n, [x.get("find") for x in out])
    assert out[0]["find"].startswith("成功开发"), out[0]["find"]
    assert "胶粘剂" in out[0]["find"]
    assert "痛点" in out[0]["find"]
    assert "标志性成果" not in out[0]["find"]
    assert "JH-800" in out[0]["replace"]
    assert "成功开发" in out[0]["replace"]
    assert "原材料" in out[1]["find"] or out[1]["find"].startswith("核心"), out[1]["find"]
    assert "自主可控" in out[1]["find"]
    assert "航空航天" in out[1]["replace"]
    assert "封装技术" in out[2]["find"] and "迫切需求" in out[2]["find"]
    print("expand truncated finds to sentence ok", n)


def test_structured_pipeline_yejin():
    clauses = [
        {
            "cid": "S1", "section": "教育",
            "clause": "补充本科",
            "opinion": "1. 缺少本科信息\n标注原文：教育经历（从本科填起，按时间顺序排列）",
        },
        {
            "cid": "S2", "section": "项目",
            "clause": "补充产品",
            "opinion": "2. 建议给出具体产品名称和应用推广情况\n标注原文：16MPa",
        },
        {
            "cid": "S5", "section": "工作计划",
            "clause": "培养硕博",
            "opinion": "5. 公司一般无法独立完成这个指标吧？\n标注原文：培养硕士/博士研究生5名",
        },
    ]
    edits = [
        {
            "find": "教育经历（从本科填起，按时间顺序排列）\n时间\n国家\n院校\n专业\n学位\n2016-09-06 -",
            "replace": "教育经历（从本科填起，按时间顺序排列）\n时间\n国家\n院校\n专业\n学位\n2013-09-06 -\n2016-09-05\n美国加州大学伯克利分校\n工程科学\n学士\n2016-09-06 -",
            "clauseId": "S1", "opinion": clauses[0]["opinion"], "section": "教育",
        },
        {
            "find": "一、申报人基本情况",
            "replace": "（一）申报人基本情况",
            "clauseId": "S2", "opinion": clauses[1]["opinion"], "section": "项目",
        },
        {
            "find": "培养硕士/博士研究生5名",
            "replace": "与高校联合培养",
            "clauseId": "S5", "opinion": clauses[2]["opinion"], "section": "工作计划",
        },
    ]
    out, issues = validate_structured_edits(edits, clauses, APP)
    cids = {str(e.get("clauseId")) for e in out}
    assert "S5" not in cids
    assert "S2" in cids
    s2 = next(e for e in out if e.get("clauseId") == "S2")
    assert "16MPa" in s2["find"]
    assert s2["replace"] != s2["find"]
    # invented bachelor still in out until sanitize_invented_edu (called after validate)
    out2, edu_issues = sanitize_invented_edu_edits(out, APP, POOL, clauses)
    assert not any(e.get("clauseId") == "S1" and "学士" in str(e.get("replace") or "") for e in out2)
    assert any("无依据学历" in x for x in edu_issues)
    print("structured pipeline yejin ok", [e.get("clauseId") for e in out2])


def test_expand_does_not_swallow_neighbor_fields():
    from app.plan_link import expand_truncated_find_edits
    app = (
        "所属前沿领域\n脑科学\n"
        "申报人所属技术领域\n生物医药产业 - 生物医学工程\n"
        "申报人技术专长\n光学成像系统、图像处理技术、多传感器校准\n"
        "申报人基本情况 (300字以内)\n"
        "①重要履历\n申报人是自身技术创业家与光成像专家。曾于新加坡国立大学（QS8）深造。\n"
        "②主要技术能力\n具备光学成像能力。\n"
    )
    e = {
        "find": "①重要履历\n申报人是自身技术创业家与光成像专家。曾于新加坡国立大学（QS8）深造。",
        "replace": "①重要履历\n申报人博士毕业于新加坡国立大学（QS8）光学生物成像专业。",
        "clauseId": "S3",
        "opinion": "叙述混乱。技术创业家表述不符合习惯",
    }
    out, n = expand_truncated_find_edits([e], app)
    row = out[0]
    assert "申报人所属技术领域" not in row["find"], row["find"]
    assert "申报人技术专长" not in row["find"], row["find"]
    assert "申报人基本情况" not in row["replace"], row["replace"]
    assert "生物医药" not in row["replace"], row["replace"]
    assert "博士毕业于新加坡国立大学" in row["replace"]
    print("expand does not swallow neighbor fields ok", n)


def test_resume_bloated_replace_not_kept():
    from app.manual_fill import realize_rewrite_question_edits
    app = (
        "所属前沿领域\n脑科学\n"
        "申报人所属技术领域\n生物医药产业 - 生物医学工程\n"
        "申报人技术专长\n光学成像系统\n"
        "申报人基本情况 (300字以内)\n"
        "①重要履历\n申报人是自身技术创业家与光成像专家。曾于新加坡国立大学（QS8）深造。\n"
    )
    bloated = (
        "①重要履历\n申报人所属技术领域\n生物医药产业 - 生物医学工程\n"
        "申报人技术专长\n光学成像系统\n申报人基本情况 (300字以内)\n"
        "①重要履历\n申报人博士毕业于新加坡国立大学（QS8）光学生物成像专业。\n"
    )
    out, _ = realize_rewrite_question_edits(
        [{
            "find": "①重要履历\n申报人是自身技术创业家与光成像专家。曾于新加坡国立大学（QS8）深造。",
            "replace": bloated,
            "clauseId": "S3",
            "opinion": "叙述混乱。技术创业家表述不符合中文习惯",
        }],
        [{"cid": "S3", "opinion": "3. （叙述混乱。技术创业家表述不符合中文习惯）"}],
        app,
    )
    row = out[0]
    assert "申报人所属技术领域" not in row["replace"], row["replace"]
    assert "申报人基本情况" not in row["replace"], row["replace"]
    assert "技术创业家" not in row["replace"]
    print("resume bloated replace not kept ok")


def test_duty_mismatch_no_profession_table():
    from app.manual_fill import realize_rewrite_question_edits
    app = (
        "研究工程师 RPMS\n"
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "在保证信号高保真度的前提下，系统功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。\n"
    )
    op7 = "7. （这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？！！！）"
    empty, _ = realize_rewrite_question_edits(
        [{"find": "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。",
          "replace": "", "clauseId": "S7", "opinion": op7}],
        [{"cid": "S7", "opinion": op7, "clause": "系统研发"}],
        app,
    )
    blob = " ".join(str((e or {}).get("replace") or "") for e in empty)
    assert "光电传感采集模块" not in blob
    assert not ("传感模块" in blob and "在线率" in blob)
    gem = (
        "①职务职责：申报人担任研究工程师，负责产前生理监护机电设备的硬件架构开发与传感器集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗光电传感采集模块，解决了多源生理参数在信号采集中的失真问题。"
        "在保证信号高保真度的前提下，仪器功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
        "该传感模块成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。"
    )
    out, _ = realize_rewrite_question_edits(
        [{"find": app[app.find("①职务职责"):].strip(), "replace": gem,
          "clauseId": "S7", "opinion": op7}],
        [{"cid": "S7", "opinion": op7, "clause": "系统研发"}],
        app,
    )
    assert out, out
    rep = out[0]["replace"]
    assert "光电传感采集模块" in rep
    assert "仪器功耗" in rep
    assert "延迟抖动" not in rep
    assert "复杂网络" not in rep
    assert "在线率" not in rep
    assert "该传感模块成功解决了远程诊断" not in rep
    print("duty mismatch no profession table ok")


def test_stuck_claim_agnostic_to_field():
    from app.manual_fill import is_stuck_claim_sentence, scrub_stuck_claim_sentences
    assert is_stuck_claim_sentence(
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达99.9%。",
        "该传感模块成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达99.9%。",
    )
    old = "该平台将集群调度时延降至12ms，复杂网络环境下在线率达99.9%。"
    new = "该催化剂将集群调度时延降至12ms，复杂网络环境下在线率达99.9%。"
    assert is_stuck_claim_sentence(old, new)
    cleaned, dropped = scrub_stuck_claim_sentences(old, new)
    assert dropped
    assert "在线率" not in cleaned
    print("stuck claim agnostic to field ok")


def test_expand_does_not_swallow_achievement_table():
    from app.plan_link import expand_truncated_find_edits, clip_edits_to_section_span
    from app.manual_fill import expand_profile_block_edits, locate_profile_block

    para = (
        "③标志性成果\n"
        "申报人在《Nature Materials》（IF: 38.5）等发表论文39篇，总引7822次，"
        "获8项美国专利，开发出充电舱介质CYTOP，实现新一代核电材料领域可视化转化。"
    )
    table = (
        "工作成果及业绩（至多7条/不超过10条）\n"
        "序号\n起止时间\n资助和来源\n经费总额\n完成人排序\n申报人角色和任务\n"
        "1\n2009-06-26-2018-07-15\n应用型研究\n"
        "美国能源部基地能源科学办公室\n"
    )
    app = (
        "①重要履历\n申报人博士毕业于海外高校。\n"
        "②主要技术能力\n申报人具备高分子材料研发能力。\n"
        + para + "\n" + table
        + "引进企业基本情况\n某公司\n"
    )
    e1 = {
        "find": "申报人在《Nature Materials》（IF: 38.5）等发表论文39篇",
        "replace": "申报人在《Nature Materials》（IF: 38.5）等发表论文39篇，并形成可转化IP",
        "opinionGemini": "在标志性成果中补充产业化IP。",
        "opinion": "1. 体现产业化成果相关的技术、产品、工艺等，或省外获得的IP/专利",
    }
    out, n = expand_truncated_find_edits([e1], app)
    row = out[0]
    assert "可视化转化" in row["find"], row["find"]
    assert row["find"].rstrip().endswith("。"), row["find"][-8:]
    assert "工作成果及业绩" not in row["find"], row["find"]
    assert "起止时间" not in row["find"]
    assert "工作成果及业绩" not in row["replace"]
    bloated = para + "\n" + table
    e2 = {
        "find": bloated,
        "replace": bloated.replace("可视化转化。", "可视化转化，形成可转化IP。"),
        "opinionGemini": bloated,
        "opinion": "1. 体现产业化成果相关的技术、产品、工艺等",
    }
    out2, _ = expand_truncated_find_edits([e2], app)
    for blob in (out2[0]["find"], out2[0]["replace"], out2[0]["opinionGemini"]):
        assert "工作成果及业绩" not in blob, blob[:80]
        assert "起止时间" not in blob
        assert "可视化转化" in blob
    clipped, n_clip = clip_edits_to_section_span([e2])
    assert n_clip == 1
    assert "工作成果及业绩" not in clipped[0]["find"]
    block, _ = locate_profile_block(app, "Nature Materials")
    assert "③标志性成果" in block
    assert "工作成果及业绩" not in block
    expanded, _ = expand_profile_block_edits([{
        "find": "申报人博士毕业于海外高校。",
        "replace": "申报人博士毕业于海外高校高分子专业。",
        "opinion": "5. 【申报人基本情况】\n修改前：申报人博士毕业于海外高校。\n修改后：申报人博士毕业于海外高校高分子专业。",
    }], app)
    assert "工作成果及业绩" not in expanded[0]["find"]
    keep = {
        "find": table,
        "replace": table.replace("应用型研究", "应用型研究（产业化）"),
        "opinion": "补充项目成果",
    }
    kept, _ = expand_truncated_find_edits([keep], app)
    assert kept[0]["find"].startswith("工作成果及业绩"), kept[0]["find"][:20]
    assert "应用型研究" in kept[0]["find"]
    long_mid = "充电舱介质CYTOP，实现新一代核电材料领域可视化转化"
    long_head = (
        "③标志性成果\n申报人长期从事核电材料表面防护与可视化检测，"
        + "在国际期刊发表论文并推动工艺落地，" * 18
        + "开发出充电舱介质CYTOP，实现新一代核电材料领域可视化转化。"
    )
    long_app = long_head + "\n" + table
    e3 = {
        "find": long_mid,
        "replace": long_mid + "并形成可转化IP",
        "opinion": "体现产业化成果",
    }
    out3, _ = expand_truncated_find_edits([e3], long_app)
    assert out3[0]["find"].rstrip().endswith("。"), out3[0]["find"][-12:]
    assert "可视化转化" in out3[0]["find"]
    assert "工作成果及业绩" not in out3[0]["find"]
    assert len(out3[0]["find"]) > 320
    print("expand does not swallow achievement table ok", n)


OP_FIT_3337 = (
    "1. 人才技术经历与企业主业 (功率 vs 射频) 过渡不充分、前后数据冲突、"
    "支撑条件针对性偏弱等明显 / 瑕疵，需进行针对性修改以提升竞争力。"
)
OP_FIT_RESUME = (
    "2.申报人基本情况偏向 “电力电子功率GaN/HBT” ，与企业主业 “GaN射频芯片” 存在脱节"
)


def test_fit_cosmetic_insert_dropped():
    from app.manual_fill import is_cosmetic_fit_edit, scrub_fit_too_small_edits, is_fit_transition_opinion

    assert is_fit_transition_opinion(OP_FIT_3337)
    find = (
        "制定目标依据\n"
        "背景国际氮化镓功率IC电热可靠性设计已趋成熟，建立了完整的“设计-仿真-测试”流程与高精度模型库。"
        "而国内在该领域的设计方法论、仿真模型与测试验证体系仍存明显短板。"
    )
    repl = find.replace("氮化镓功率IC", "氮化镓射频与功率IC")
    assert is_cosmetic_fit_edit(OP_FIT_3337, find, repl)
    plan_find = (
        "工作计划（1500字以内）\n"
        "基于多物理场仿真的氮化镓功率IC电热可靠性协同设计与测试验证一、未来三年工作目标\n"
        "（一）研发目标\n"
        "第一年，针对公司现有0.25μm及0.15μm GaN工艺平台，完成关键电热测试结构的掩模版设计与流片验证，"
        "建立从GDS版图到COMSOL/Flotherm的多物理场仿真自动化流程。"
    )
    plan_repl = plan_find.replace("氮化镓功率IC", "氮化镓射频与功率IC")
    assert is_cosmetic_fit_edit(OP_FIT_3337, plan_find, plan_repl)
    bio_find = "本项目针对高分子材料表面改性建立完整工艺包。"
    bio_repl = bio_find.replace("高分子材料", "生物与高分子材料")
    assert is_cosmetic_fit_edit("与企业生物医药主业脱节，过渡不充分", bio_find, bio_repl)
    real = (
        "制定目标依据\n"
        "背景国际氮化镓射频功放电热可靠性设计已趋成熟。申报人将功率器件电热建模经验迁移至"
        "申报企业5G基站GaN射频功放的结温预测与可靠性验证，补齐国内射频方向模型库与测试短板。"
    )
    assert not is_cosmetic_fit_edit(OP_FIT_3337, find, real)
    assert not is_cosmetic_fit_edit(
        "5. 【申报人基本情况】修改前：研究助理 修改后：首席研究员",
        "现任马尔凯理工大学研究助理。",
        "现任马尔凯理工大学首席研究员。",
    )
    out, notes = scrub_fit_too_small_edits(
        [
            {"find": find, "replace": repl, "opinion": OP_FIT_3337, "clauseId": "S1"},
            {"find": plan_find, "replace": plan_repl, "opinion": OP_FIT_3337, "clauseId": "S1"},
            {"find": find, "replace": real, "opinion": OP_FIT_3337, "clauseId": "S1"},
        ],
        [{"cid": "S1", "opinion": OP_FIT_3337, "clause": "过渡不充分"}],
        "",
    )
    assert len(out) == 1, out
    assert "射频功放" in out[0]["replace"]
    assert any("切合度改幅" in x and "过小" in x for x in notes)
    print("fit cosmetic insert dropped ok")


def test_fit_profile_freeze_shrinks_and_skips_glue():
    from app.manual_fill import (
        expand_profile_block_edits, scrub_fit_too_small_edits, is_partial_profile_freeze,
    )

    p1 = "①重要履历申报人2015年博士毕业，深耕氮化镓功率器件与电热可靠性表征与建模领域超过8年。"
    p2 = "②主要技术能力\n申报人具备全面的GaN器件与集成电路研发的专业技能，精通测试芯片掩模版图设计。"
    p3 = (
        "③标志性成果\n申报人累计发表论文52篇，被引用次数超1100次。"
        "参与了200V GaN-IC技术平台开发，主导关键芯片设计并参与构建完整的工艺设计套件，"
        "其研究成果助力了650V GaN功率IC在200mm工程衬底上的成功集成。"
    )
    p3n = (
        "③标志性成果\n申报人累计发表高水平论文52篇，总引用逾1100次。"
        "主导搭建集成电路电热仿真与紧凑模型库，攻克寄生电感与瞬态热阻瓶颈，"
        "回国后将全面赋能申报企业GaN射频芯片与基站功放全流程自主开发。"
    )
    block = p1 + "\n" + p2 + "\n" + p3
    glued = p1 + "\n" + p2 + "\n" + p3n
    app = "申报人基本情况（500字以内）\n" + block + "\n引进企业基本情况\n某公司\n"
    assert is_partial_profile_freeze(block, glued)
    out, notes = scrub_fit_too_small_edits(
        [{"find": block, "replace": glued, "opinion": OP_FIT_RESUME, "clauseId": "S2"}],
        [{"cid": "S2", "opinion": OP_FIT_RESUME, "clause": "基本情况脱节"}],
        app,
    )
    assert len(out) == 1, out
    assert out[0]["find"].startswith("③"), out[0]["find"][:8]
    assert "①重要履历" not in out[0]["find"]
    assert "射频芯片" in out[0]["replace"]
    assert any("收回未改" in x for x in notes)
    assert any("①重要履历" in x and "②主要技术能力" in x for x in notes)
    expanded, _ = expand_profile_block_edits([{
        "find": p3,
        "replace": p3n,
        "opinion": OP_FIT_RESUME,
        "clauseId": "S2",
    }], app)
    assert expanded[0]["find"] == p3, expanded[0]["find"][:20]
    assert "①重要履历" not in expanded[0]["find"]
    print("fit profile freeze shrinks and skips glue ok")


def test_fit_rewrite_absorb_replaces_cosmetic():
    from app.manual_fill import (
        split_fit_too_small_edits, absorb_fit_rewrite_edits, build_fit_rewrite_messages,
        unfixed_fit_job_notes,
    )

    find = (
        "制定目标依据\n"
        "背景国际氮化镓功率IC电热可靠性设计已趋成熟，建立了完整的“设计-仿真-测试”流程与高精度模型库。"
        "而国内在该领域的设计方法论、仿真模型与测试验证体系仍存明显短板。"
    )
    cosmetic = find.replace("氮化镓功率IC", "氮化镓射频与功率IC")
    real = (
        "制定目标依据\n"
        "背景国际氮化镓射频功放电热可靠性设计已趋成熟。申报人将功率器件电热建模经验迁移至"
        "申报企业5G基站GaN射频功放的结温预测与可靠性验证，补齐国内射频方向模型库与测试短板。"
    )
    app = find + "\n工作计划\n"
    kept, notes, jobs = split_fit_too_small_edits(
        [{"find": find, "replace": cosmetic, "opinion": OP_FIT_3337, "clauseId": "S1", "clause": "过渡不充分"}],
        [{"cid": "S1", "opinion": OP_FIT_3337, "clause": "过渡不充分"}],
        app,
    )
    assert kept == [], kept
    assert jobs and jobs[0]["find"] == find
    assert "射频与" in jobs[0]["badReplace"]
    msgs = build_fit_rewrite_messages(jobs, app)
    body = msgs[0]["content"]
    assert "待改原文" in body
    assert "不合格改写" in body
    assert "禁止最小改动" not in body or "目标口径" in body
    still_bad, n0 = absorb_fit_rewrite_edits(
        kept, {"edits": [{"find": find, "replace": cosmetic, "clauseId": "S1"}]}, jobs, app,
    )
    assert n0 == 0, n0
    assert still_bad == []
    out, n = absorb_fit_rewrite_edits(
        kept, {"edits": [{"find": find, "replace": real, "clauseId": "S1", "opinion": "按射频主业改写依据"}]}, jobs, app,
    )
    assert n == 1, n
    assert "射频功放" in out[0]["replace"]
    assert not unfixed_fit_job_notes(jobs, out)
    assert unfixed_fit_job_notes(jobs, kept)
    print("fit rewrite absorb replaces cosmetic ok")


def test_fit_profile_gap_queued_for_rewrite():
    from app.manual_fill import split_fit_too_small_edits

    p1 = "①重要履历申报人2015年博士毕业，深耕氮化镓功率器件与电热可靠性表征与建模领域超过8年。"
    p2 = "②主要技术能力\n申报人具备全面的GaN器件与集成电路研发的专业技能，精通测试芯片掩模版图设计。"
    p3 = "③标志性成果\n申报人累计发表论文52篇，被引用次数超1100次。"
    p3n = (
        "③标志性成果\n申报人累计发表高水平论文52篇，总引用逾1100次。"
        "主导搭建集成电路电热仿真与紧凑模型库，回国后赋能申报企业GaN射频芯片与基站功放开发。"
    )
    block = p1 + "\n" + p2 + "\n" + p3
    glued = p1 + "\n" + p2 + "\n" + p3n
    app = "申报人基本情况（500字以内）\n" + block + "\n引进企业基本情况\n某公司\n"
    kept, notes, jobs = split_fit_too_small_edits(
        [{"find": block, "replace": glued, "opinion": OP_FIT_RESUME, "clauseId": "S2", "clause": "基本情况脱节"}],
        [{"cid": "S2", "opinion": OP_FIT_RESUME, "clause": "基本情况脱节"}],
        app,
    )
    finds = "\n".join(j["find"] for j in jobs)
    assert "①重要履历" in finds
    assert "②主要技术能力" in finds
    assert kept and kept[0]["find"].startswith("③")
    print("fit profile gap queued for rewrite ok")


def test_fit_head_swap_and_quantity_rebound():
    from app.manual_fill import (
        is_cosmetic_fit_edit, is_fit_head_swap_tail_kept, is_fit_quantity_rebound,
        is_bad_fit_replace, split_fit_too_small_edits, absorb_fit_rewrite_edits,
    )

    find7 = (
        "③标志性成果\n申报人累计发表论文52篇，被引用次数超1100次。"
        "参与了200V GaN-IC技术平台开发，主导关键芯片设计并参与构建完整的工艺设计套件，"
        "其研究成果助力了650V GaN功率IC在200mm工程衬底上的成功集成，"
        "实现了导通电阻降低约15%、功率密度提升超过20% 的性能突破。"
    )
    repl7 = (
        "③标志性成果\n申报人累计发表论文52篇，被引用次数超1100次。"
        "主导参与200V GaN射频芯片与基站功放全流程开发，搭建完整工艺设计套件；"
        "主导开发基于模型阶数降阶的紧凑热模型算法，实现复杂电热仿真提速80%以上，"
        "有效突破高频大功率芯片电热瓶颈，为第三代半导体GaN射频芯片的可靠性提升与规模量产提供了核心技术支撑。"
    )
    find8 = (
        "其主导参与200VGaN-IC技术平台开发，完成关键芯片设计与全流程工艺设计套件搭建，"
        "核心成果助力650VGaN功率IC在200mm工程衬底上成功集成，实现导通电阻降低15%、"
        "功率密度提升20%的关键突破，同时达成90%以上的工艺良率，"
        "为第三代半导体功率芯片的规模化量产提供了核心技术支撑。"
    )
    repl8 = (
        "其主导参与200VGaN射频芯片与基站功放全流程自主开发，完成关键芯片设计与全流程工艺设计套件搭建，"
        "核心成果助力650VGaN功率IC在200mm工程衬底上成功集成，实现导通电阻降低15%、"
        "功率密度提升20%的关键突破，同时达成90%以上的工艺良率，"
        "为第三代半导体功率芯片的规模化量产提供了核心技术支撑。"
    )
    assert not is_cosmetic_fit_edit(OP_FIT_RESUME, find7, repl7)
    assert not is_cosmetic_fit_edit(OP_FIT_RESUME, find8, repl8)
    assert is_fit_quantity_rebound(OP_FIT_RESUME, find7, repl7)
    assert is_fit_head_swap_tail_kept(OP_FIT_RESUME, find8, repl8)
    assert is_bad_fit_replace(OP_FIT_RESUME, find7, repl7)
    assert is_bad_fit_replace(OP_FIT_RESUME, find8, repl8)
    ok7 = (
        "③标志性成果\n申报人累计发表论文52篇，被引用次数超1100次。"
        "将200V功率GaN-IC平台上的电热建模与测试结构开发能力迁移至申报企业射频功放可靠性设计，"
        "不以650V开关导通电阻为交付口径，改为服务基站功放结温预测与流片验证。"
    )
    assert not is_fit_quantity_rebound(OP_FIT_RESUME, find7, ok7)
    assert not is_fit_head_swap_tail_kept(OP_FIT_RESUME, find7, ok7)
    bio_f = "在800℃下完成高分子材料表面改性，剥离强度提升30%。"
    bio_r = "在800℃下完成生物制剂表面改性，剥离强度提升30%。"
    bio_op = "与企业生物医药主业脱节，过渡不充分"
    assert is_fit_quantity_rebound(bio_op, bio_f, bio_r) or is_fit_head_swap_tail_kept(bio_op, bio_f, bio_r)
    app = find7 + "\n" + find8 + "\n"
    kept, notes, jobs = split_fit_too_small_edits(
        [
            {"find": find7, "replace": repl7, "opinion": OP_FIT_RESUME, "clauseId": "S2"},
            {"find": find8, "replace": repl8, "opinion": OP_FIT_RESUME, "clauseId": "S2"},
        ],
        [{"cid": "S2", "opinion": OP_FIT_RESUME, "clause": "基本情况脱节"}],
        app,
    )
    assert kept == [], kept
    assert any(j["reason"] == "rebound" for j in jobs), jobs
    assert any(j["reason"] == "head_swap" for j in jobs), jobs
    n0 = absorb_fit_rewrite_edits(
        kept, {"edits": [{"find": find7, "replace": repl7, "clauseId": "S2"}]}, jobs, app,
    )[1]
    assert n0 == 0
    n1 = absorb_fit_rewrite_edits(
        kept, {"edits": [{"find": find7, "replace": ok7, "clauseId": "S2"}]}, jobs, app,
    )[1]
    assert n1 == 1
    print("fit head-swap and quantity rebound ok")


def test_clip_find_stops_at_next_cell():
    from app.plan_link import clip_edits_to_section_span
    find = (
        "GaN器件设计与仿真，电气与热特性表征，紧凑模型开发与电热仿\n"
        "是否属于以下领域\n"
        "集成电路\n"
        "主要研究类型\n"
        "□基础研究；"
    )
    repl = (
        "射频GaN器件设计与仿真，电气与热特性表征\n"
        "是否属于以下领域\n"
        "集成电路\n"
        "主要研究类型\n"
        "□基础研究；"
    )
    out, n = clip_edits_to_section_span([{
        "find": find, "replace": repl, "clauseId": "S1",
        "opinion": "专长表述与主业过渡不充分",
    }])
    assert n == 1
    assert "是否属于以下领域" not in out[0]["find"]
    assert "主要研究类型" not in out[0]["find"]
    assert "□基础研究" not in out[0]["find"]
    assert "电热仿" in out[0]["find"]
    assert "是否属于以下领域" not in out[0]["replace"]
    keep = {
        "find": "是否属于以下领域\n集成电路",
        "replace": "是否属于以下领域\n新一代信息技术",
        "clauseId": "S2",
    }
    kept, n2 = clip_edits_to_section_span([keep])
    assert n2 == 0
    assert kept[0]["find"].startswith("是否属于以下领域")
    print("clip find stops at next cell ok")


def test_fit_truncated_heading_dropped():
    from app.manual_fill import (
        is_fit_truncated_replace, is_bad_fit_replace, split_fit_too_small_edits,
    )
    find = (
        "工作计划（1500字以内）\n"
        "第一年：完成射频功放电热模型搭建与关键器件仿真验证，形成可交付设计包。\n"
        "第二年：完成流片验证与可靠性摸底，输出工艺设计套件。\n"
        "第三年：完成小批量导入与客户验证。"
    )
    repl = "工作计划（射频方向）"
    assert is_fit_truncated_replace(OP_FIT_3337, find, repl)
    assert is_bad_fit_replace(OP_FIT_3337, find, repl)
    kept, notes, jobs = split_fit_too_small_edits(
        [{"find": find, "replace": repl, "opinion": OP_FIT_3337, "clauseId": "S1"}],
        [{"cid": "S1", "opinion": OP_FIT_3337, "clause": "过渡不充分"}],
        find,
    )
    assert kept == [], kept
    assert any(j["reason"] == "truncated" for j in jobs), jobs
    ok = (
        "工作计划（1500字以内）\n"
        "第一年：将功率平台上的电热建模能力迁移至射频功放结温预测，完成可交付设计包。\n"
        "第二年：完成射频流片验证与可靠性摸底，输出工艺设计套件。\n"
        "第三年：完成小批量导入与客户验证。"
    )
    assert not is_fit_truncated_replace(OP_FIT_3337, find, ok)
    print("fit truncated heading dropped ok")


def test_collapse_same_job_keeps_good_duty():
    app = (
        "研究工程师 /Research Engineer\n"
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。\n"
    )
    op = "7. （这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？！！！）"
    good = {
        "find": "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。",
        "replace": "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护探头的设计与传感集成。",
        "clauseId": "S7",
        "opinion": op,
        "clause": "7. 怎么会去做系统研发",
    }
    bad = {
        "find": (
            "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
            "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
            "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。"
        ),
        "replace": (
            "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护硬件模块的研发。\n"
            "②贡献：研发了一套面向医疗监护的低功耗无线传输硬件模块，解决了多源生理参数在远程传输中的失真问题。"
            "该硬件模块成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。"
        ),
        "clauseId": "S7",
        "opinion": op,
        "clause": "7. 怎么会去做系统研发",
    }
    mid, _ = expand_job_duty_contrib_edits([good, bad], app)
    out, notes = collapse_linked_duty_edits(mid, app)
    assert len(out) == 1, [e.get("find")[:20] for e in out]
    duty = out[0]["replace"].split("②贡献")[0]
    assert "探头" in duty
    assert "硬件模块" not in duty
    assert "②贡献" in out[0]["find"] and "②贡献" in out[0]["replace"]
    assert "在线率" not in out[0]["replace"]
    assert "按已改方向同步" not in out[0]["replace"]
    contrib = out[0]["replace"].split("②贡献", 1)[-1]
    assert len("".join(contrib.split())) >= 12, contrib
    assert any("收成一条" in x for x in notes)
    print("collapse same job keeps good duty ok")


def test_single_duty_change_aligns_contrib():
    app = (
        "研究工程师 /Research Engineer\n"
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。\n"
    )
    op = "7. （这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？！！！）"
    out, notes = expand_job_duty_contrib_edits([{
        "find": "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。",
        "replace": "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护探头的设计与传感集成。",
        "clauseId": "S7",
        "opinion": op,
    }], app)
    assert len(out) == 1
    row = out[0]
    assert "②贡献" in row["find"] and "②贡献" in row["replace"]
    assert "探头" in row["replace"]
    assert "在线率" not in row["replace"]
    assert "无线传输系统" not in row["replace"]
    assert "按已改方向同步" not in row["replace"]
    contrib = row["replace"].split("②贡献", 1)[-1]
    assert len("".join(contrib.split())) >= 12, contrib
    assert "研发了" in contrib or "开发了" in contrib or "申报人完成" in contrib
    print("single duty change aligns contrib ok")


def test_contrib_retarget_not_sync_stub():
    """54460 第9–10行：①已改方向，②须成段，禁止占位同步句和改头不改尾。"""
    app7 = (
        "研究工程师 /Research Engineer\n"
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。\n"
    )
    out7, _ = expand_job_duty_contrib_edits([{
        "find": "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。",
        "replace": "①职务职责：作为研究工程师，负责面向医疗监护的机电传感结构与生理信号检测模块研发。",
        "clauseId": "S7",
        "opinion": "7. （这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？！！！）",
    }], app7)
    r7 = out7[0]["replace"]
    c7 = r7.split("②贡献", 1)[-1]
    assert "机电传感" in r7 and "检测模块" in r7
    assert "按已改方向同步" not in r7
    assert "无线传输系统" not in r7
    assert "在线率" not in r7
    assert "远程传输" not in c7
    assert "研发了" in c7
    assert "模块研发" not in c7
    app8 = (
        "博士后研究员/Postdoctoral Research Fellow\n"
        "①职务职责：担任博士后研究员，主导了弥散光学成像系统的性能表征与系统优化攻关。\n"
        "②贡献：针对硬件模块的精密调控需求，开发了基于自适应滤波与微弱信号提取的高精度光学探测算法，"
        "将系统在复杂生物样本探测中的信噪比提升了25dB以上。"
        "在功能性脑部探测系统的实验验证中，该算法使血氧动力学信号的提取精度提升了40%。\n"
    )
    out8, _ = expand_job_duty_contrib_edits([{
        "find": "①职务职责：担任博士后研究员，主导了弥散光学成像系统的性能表征与系统优化攻关。",
        "replace": "①职务职责：担任博士后研究员，主导弥散光学成像探头研发与光电探测硬件的性能表征攻关。",
        "clauseId": "S8",
        "opinion": "8. （这段经历这是，出现了系统优化、算法这样的表述，跟申报人专业方向不符）",
    }], app8)
    r8 = out8[0]["replace"]
    c8 = r8.split("②贡献", 1)[-1]
    assert "探头" in r8 and "光电探测" in r8
    assert "按已改方向同步" not in r8
    assert "探测算法" not in r8
    assert "该算法" not in r8
    assert "开发了" in c8 or "研发了" in c8 or "申报人完成" in c8
    assert "该硬件。" not in c8
    print("contrib retarget not sync stub ok")


def test_related_peer_follows_changed_direction():
    app = (
        "核心成果\n申报人面向功率器件电热建模，完成关键测试结构开发。\n"
        "创新成果\n成果1：功率器件导通电阻降低15%，服务功率芯片量产。\n"
        "引进企业基本情况\n某公司\n"
    )
    src = {
        "find": "核心成果\n申报人面向功率器件电热建模，完成关键测试结构开发。",
        "replace": "核心成果\n申报人面向射频功放电热建模，完成关键测试结构开发。",
        "clauseId": "S1",
        "opinion": "核心成果与创新成果口径需与主业一致",
    }
    out, notes = align_related_peer_edits([src], app)
    peers = [e for e in out if "创新成果" in str(e.get("find") or "")]
    assert peers, [e.get("find")[:40] for e in out]
    assert "射频" in peers[0]["replace"]
    assert "功率器件导通电阻" not in peers[0]["replace"] or "射频" in peers[0]["replace"]
    assert any("关联同向" in x for x in notes)
    print("related peer follows changed direction ok")


def test_work_plan_span_fallback_without_chapter_title():
    """OCR 丢掉「六、工作计划」时，仍按制定目标依据/可行性切章并触发漏改与切合补写。"""
    app = (
        "①重要履历申报人深耕源领域器件表征。\n"
        "②主要技术能力精通测试结构与建模。\n"
        "③标志性成果参与平台开发。\n"
        "制定目标依据\n"
        "背景国际源领域电热设计已趋成熟。国内仍存短板。5G基站等市场对高性能器件需求激增。\n"
        "意义引进该人才将助力企业构建闭环能力。\n"
        "拟解决的关键技术问题①流程自动化\n"
        "可行性论证\n"
        "申报人基础具备从设计到流片验证的全流程经验。企业支撑研发投入强度大。\n"
        "拟提供申报人支持条件\n"
        "②设备保障：配备矢量网络分析仪。\n"
    )
    span = qm_work_plan_span(app)
    assert "制定目标依据" in span
    assert "可行性论证" in span
    assert "①重要履历" not in span
    assert "②设备保障" not in span
    parts = split_qm_sections(app)
    assert "工作计划" in parts
    assert "①重要履历" not in parts["工作计划"]
    sliced = slice_qm_section(app, "工作计划")
    assert "制定目标依据" in sliced
    assert sliced.count("①重要履历") == 0
    clauses = [
        {
            "cid": "S1", "section": "基本信息",
            "clause": "基本情况与企业主业过渡不充分",
            "opinion": "人才技术经历与企业主业存在脱节，过渡不充分",
        },
        {
            "cid": "S1LB", "section": "工作计划",
            "clause": "基本情况与企业主业过渡不充分",
            "opinion": "人才技术经历与企业主业存在脱节，过渡不充分",
        },
        {
            "cid": "S2LB", "section": "工作计划",
            "clause": "申报人基本情况偏向源口径，与企业主业脱节",
            "opinion": "申报人基本情况偏向源口径，与企业主业脱节",
        },
    ]
    edits = [{
        "clauseId": "S1",
        "find": "①重要履历申报人深耕源领域器件表征。\n②主要技术能力精通测试结构与建模。\n③标志性成果参与平台开发。",
        "replace": "①重要履历申报人深耕目标主业器件表征与迁移。\n②主要技术能力精通测试结构与目标主业建模。\n③标志性成果参与目标主业平台开发。",
        "opinion": "人才技术经历与企业主业存在脱节，过渡不充分",
        "clause": "基本情况与企业主业过渡不充分",
    }]
    gaps = detect_work_plan_gaps(clauses, edits, app)
    assert any(str(g).startswith("【工作计划漏改】") for g in gaps), gaps
    assert "S1LB" in str(gaps) or "S2LB" in str(gaps)
    kept, issues, pending = split_fit_too_small_edits(edits, clauses, app)
    finds = "\n".join(str(j.get("find") or "") for j in pending)
    assert "制定目标依据" in finds, finds
    assert "可行性论证" in finds, finds
    print("work plan span fallback without chapter title ok")


def test_work_plan_clip_stops_before_declaration():
    """可行性论证不得把申报情况/用人单位/支持条件整段吞进 find。"""
    from app.plan_link import clip_edits_to_section_span
    from app.edit_validate import collapse_duplicate_find_edits
    good = (
        "五、可行性论证\n申报人基础\n申报人具备从设计到流片验证的全流程经验。"
        "企业支撑研发投入强度大，年研发投入超1亿元。\n"
    )
    bloated = (
        good
        + "申报情况\n☑首次申报\n□非首次申报\n"
        "本人郑重承诺：以上信息均真实有效。\n"
        "用人单位情况\n企业名称某某公司\n"
        "支持条件（包括工作和生活等方面）（300字以内）\n①工作环境:拥有独立办公场所。\n"
    )
    span = qm_work_plan_span(
        "制定目标依据\n背景国际源领域已趋成熟。\n"
        + good
        + "申报情况\n☑首次申报\n用人单位情况\n某公司\n"
        "拟提供申报人支持条件\n②设备保障：配备分析仪。\n"
    )
    assert "制定目标依据" in span
    assert "可行性论证" in span
    assert "申报情况" not in span
    assert "用人单位情况" not in span
    assert "拟提供申报人支持条件" not in span
    out, n = clip_edits_to_section_span([{
        "find": bloated, "replace": bloated.replace("全流程经验", "全链条经验"),
        "clauseId": "S1LB",
        "opinion": "人才技术经历与企业主业过渡不充分",
    }])
    assert n == 1
    assert "申报情况" not in out[0]["find"]
    assert "用人单位情况" not in out[0]["find"]
    assert "支持条件（包括工作和生活" not in out[0]["find"]
    assert "☑首次申报" not in out[0]["find"]
    assert "申报人基础" in out[0]["find"]
    assert "申报情况" not in out[0]["replace"]
    clipped = out[0]
    other = {
        "find": good, "replace": good.replace("全流程经验", "全链条经验"),
        "clauseId": "S1LB",
        "opinion": "人才技术经历与企业主业过渡不充分",
    }
    merged, notes = collapse_duplicate_find_edits([other, clipped])
    assert len(merged) == 1, [e.get("find")[:40] for e in merged]
    assert any("重复锚点" in x for x in notes)
    print("work plan clip stops before declaration ok")


if __name__ == "__main__":
    test_no_invented_bachelor()
    test_keep_bachelor_when_pool_has_it()
    test_product_heading_retargets_body()
    test_product_missing_clause_filled()
    test_missing_bachelor_goes_manual_yellow()
    test_question_s5_still_dropped()
    test_rewrite_keeps_biomed_off_frontier()
    test_missing_master_goes_unknown()
    test_form_header_is_not_master_record()
    test_job_card_header_not_in_gemini()
    test_job_card_tail_not_in_replace()
    test_expand_truncated_finds_to_sentence()
    test_structured_pipeline_yejin()
    test_expand_does_not_swallow_neighbor_fields()
    test_resume_bloated_replace_not_kept()
    test_duty_mismatch_no_profession_table()
    test_stuck_claim_agnostic_to_field()
    test_expand_does_not_swallow_achievement_table()
    test_fit_cosmetic_insert_dropped()
    test_fit_profile_freeze_shrinks_and_skips_glue()
    test_fit_rewrite_absorb_replaces_cosmetic()
    test_fit_profile_gap_queued_for_rewrite()
    test_fit_head_swap_and_quantity_rebound()
    test_clip_find_stops_at_next_cell()
    test_fit_truncated_heading_dropped()
    test_collapse_same_job_keeps_good_duty()
    test_single_duty_change_aligns_contrib()
    test_contrib_retarget_not_sync_stub()
    test_related_peer_follows_changed_direction()
    test_work_plan_span_fallback_without_chapter_title()
    test_work_plan_clip_stops_before_declaration()
    print("ALL OK")
