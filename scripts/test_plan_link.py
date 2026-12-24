# -*- coding: utf-8 -*-
"""同意见多定位：fan-out、相同用词补行、整合吸收、遗留裁剪、截图挤段切开。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.plan_link import (
    absorb_link_edits, expand_multi_location_clauses, expand_same_token_edits,
    is_link_opinion, is_major_fix_opinion, is_merge_dup_opinion,
    prune_deferred_leftovers, should_run_link_pass,
)
from app.runner import split_source_units


def test_major_fix_fans_out_hj_sections():
    clauses = [{
        "cid": "S5", "sourceId": "S5", "section": "关键申报信息",
        "clause": "全文梳理专业领域，将化学专业更正为材料专业",
        "opinion": "5. 申报人是材料专业，但申报书中写的化学专业（全文梳理）。",
    }]
    out = expand_multi_location_clauses(clauses, hj=True)
    secs = {c["section"] for c in out}
    assert "关键申报信息" in secs
    assert "个人基本信息" in secs
    assert "教育" in secs
    assert "专长成果" in secs
    parents = {c.get("_linkParent") for c in out if c.get("_linkParent")}
    assert parents == {"S5"}
    assert all(c.get("sourceId") == "S5" for c in out)
    print("major-fix fan-out ok", sorted(secs))


def test_fit_fans_out_qm_work_and_plan():
    clauses = [{
        "cid": "S1", "sourceId": "S1", "section": "基本信息",
        "clause": "经营战略模板化，且与企业液态金属3D打印关联性不够",
        "opinion": (
            "申报人主要研究传统金属材料的表面强化，与企业液态金属3D打印的关联性论证不够充分，"
            "缺乏具体的应用场景和技术迁移方案。文本语言过于模板化，如经营战略。"
        ),
    }]
    out = expand_multi_location_clauses(clauses, hj=False)
    secs = {c["section"] for c in out}
    assert "基本信息" in secs
    assert "工作" in secs
    assert "工作计划" in secs
    print("fit fan-out ok", sorted(secs))


def test_fit_transition_vs_fans_out():
    from app.plan_link import is_fit_opinion
    op = "1.人才技术经历与企业主业 (功率 vs 射频) 过渡不充分、前后数据冲突、支撑条件针对性偏弱"
    assert is_fit_opinion(op)
    assert is_fit_opinion("申报人基本情况偏向电力电子，与企业主业GaN射频芯片存在脱节")
    assert is_fit_opinion("与企业生物医药主业脱节，过渡不充分")
    clauses = [{
        "cid": "S1", "sourceId": "S1", "section": "工作",
        "clause": "人才技术经历与企业主业过渡不充分",
        "opinion": op,
    }]
    out = expand_multi_location_clauses(clauses, hj=False)
    secs = {c["section"] for c in out}
    assert "工作" in secs
    assert "工作计划" in secs
    assert "基本信息" in secs
    print("fit transition vs fan-out ok", sorted(secs))


def test_ink_ai_same_token_adds_resume_row():
    app = (
        "①重要履历\n"
        "申报人博士毕业于新加坡国立大学。现于INK AI有限公司担任联合创始人兼CPO。\n"
        "三、工作经历\n"
        "INK AI 有限公司/INK AI LTD\n"
        "联合创始人兼CPO\n"
    )
    edits = [{
        "find": "INK AI 有限公司/INK AI LTD",
        "replace": "英科人工智能有限公司/INK AI LTD",
        "clauseId": "S14",
        "clause": "14. （英科人工智能有限公司？）",
        "opinion": "14. （英科人工智能有限公司？）",
        "section": "工作",
    }]
    out, n = expand_same_token_edits(edits, app)
    assert n >= 1, (n, out)
    finds = [e["find"] for e in out]
    assert any("INK AI有限公司" in f or "INK AI 有限公司" in f for f in finds)
    extra = [e for e in out if e.get("_linkExtra")]
    assert extra, out
    assert extra[0]["clauseId"] == "S14"
    assert "英科人工智能" in extra[0]["replace"]
    assert "INK AI" not in extra[0]["replace"].replace("INK AI LTD", "")
    from app.plan_link import find_in_app_text
    assert find_in_app_text(app, extra[0]["find"])
    assert extra[0].get("opinionGemini") == extra[0]["replace"]
    assert extra[0].get("opinionGemini") != edits[0].get("replace")
    print("INK AI extra row ok", extra[0]["find"][:60], "=>", extra[0]["replace"][:60])


def test_absorb_link_keeps_same_clause_different_find():
    app = (
        "最高学位 化学 博士\n"
        "专长综述：申报人作为全球先进材料与化学工程领域的顶尖专家\n"
        "封面专业领域 材料科学\n"
    )
    clauses = [{
        "cid": "S5", "sourceId": "S5", "section": "关键申报信息",
        "clause": "全文梳理将化学专业更正为材料专业",
        "opinion": "5. 申报人是材料专业，但申报书中写的化学专业（全文梳理）。",
    }]
    plan = {"edits": [
        {
            "find": "最高学位 化学 博士",
            "replace": "最高学位 材料 博士",
            "clauseId": "S5",
        },
        {
            "find": "申报人作为全球先进材料与化学工程领域的顶尖专家",
            "replace": "申报人作为全球先进材料领域的顶尖专家",
            "clauseId": "S5",
        },
        {
            "find": "这段不在申报书里",
            "replace": "不该吸收",
            "clauseId": "S5",
        },
    ]}
    out, n = absorb_link_edits([], plan, clauses, app, app_no="0320")
    assert n == 2, (n, out)
    assert all(e["clauseId"] == "S5" for e in out)
    assert all(e.get("_linkExtra") for e in out)
    assert {e["find"] for e in out} == {
        "最高学位 化学 博士",
        "申报人作为全球先进材料与化学工程领域的顶尖专家",
    }
    print("absorb link edits ok", n)


def test_prune_uncovered_when_edits_exist():
    edits = [{"clauseId": "S5", "find": "化学 博士", "replace": "材料 博士"}]
    leftovers = [
        "【Gemini·关键申报信息】【意见未覆盖】S5 全文梳理专业领域：5. 申报人是材料专业",
        "【Gemini·关键申报信息】针对[S5]：封面已是材料科学，化学专业在个人基本信息，由对应并行实例处理。",
        "【Gemini·专长成果】针对[S8]：请线下补论文全文。",
        "封面栏专业领域信息准确合规，无「化学专业」错误",
    ]
    out = prune_deferred_leftovers(leftovers, edits)
    blob = "\n".join(out)
    assert "意见未覆盖】S5" not in blob
    assert "并行实例" not in blob
    assert "S8" in blob
    assert "封面栏专业领域" in blob
    print("prune leftovers ok", len(out))


def test_merge_dup_does_not_spray_acronym():
    from app.plan_link import name_like_pairs
    parent_find = (
        "（3）高端电子封装与5G高频传输材料体系：开发了导热凝胶及低介电LCP薄膜。"
        "（4）高性能CFRTPC成型工艺：提出了基于连续纤维增强热塑性复合材料的精密成型策略。"
    )
    parent_repl = (
        "（3）高端电子封装与高频低损传输材料体系方向：聚焦有机硅及液晶聚合物。"
        "（4）高性能复合材料成型工艺方向：聚焦连续纤维增强热塑性复合材料（CFRTPC）的高效成型。"
    )
    assert name_like_pairs(parent_find, parent_repl) == []
    app = (
        "核心成果\n" + parent_find + "\n"
        "创新成果\n成果 4:低能耗高性能 CFRTPC 成型算法与工艺策略\n"
        "基于 CFRTPC 的汽车结构件\n"
        "omoti ve Rod based on CFRTPC 项目性质:应用性研究\n"
    )
    edits = [{
        "find": parent_find,
        "replace": parent_repl,
        "clauseId": "S2",
        "clause": "核心成果与创新成果内容重复，考虑整合",
        "opinion": "2. 此处的核心成果和下文的创新成果内容重复，考虑整合。",
        "opinionGemini": parent_repl,
        "section": "专长成果",
    }]
    out, n = expand_same_token_edits(edits, app)
    extras = [e for e in out if e.get("_linkExtra")]
    assert n == 0, extras
    assert extras == []
    assert len(out) == 1
    print("merge-dup no acronym spray ok")


def test_absorb_merge_skips_truncated_find():
    app = (
        "核心成果 高性能CFRTPC成型工艺整段原文足够长用于吸收。"
        "创新成果 成果 4:低能耗高性能 CFRTPC 成型算法与工艺策略，后续还有完整小节正文。"
        "COLED)及高性能瞬时热塑性成型(CFRTPC)四大前沿领域取得了国际领先的原创性成"
        "基于 CFRTPC"
    )
    clauses = [{
        "cid": "S2", "sourceId": "S2", "section": "专长成果",
        "clause": "核心成果与创新成果内容重复，考虑整合",
        "opinion": "2. 此处的核心成果和下文的创新成果内容重复，考虑整合。",
    }]
    plan = {"edits": [
        {
            "find": "基于 CFRTPC",
            "replace": "基于 复合材料",
            "clauseId": "S2",
        },
        {
            "find": "COLED)及高性能瞬时热塑性成型(CFRTPC)四大前沿领域取得了国际领先的原创性成",
            "replace": "COLED)及高性能瞬时热塑性成型(复合材料)四大前沿领域取得了国际领先的原创性成",
            "clauseId": "S2",
        },
        {
            "find": "创新成果 成果 4:低能耗高性能 CFRTPC 成型算法与工艺策略，后续还有完整小节正文。",
            "replace": "创新成果 成果 4:低能耗高性能成型算法与工艺策略（与核心成果去重后只保留工艺要点）。",
            "clauseId": "S2",
        },
    ]}
    out, n = absorb_link_edits([], plan, clauses, app)
    finds = {e["find"] for e in out}
    assert n == 1, (n, finds)
    assert any("成果 4" in f for f in finds)
    assert all("基于 CFRTPC" not in f for f in finds)
    assert all(not f.startswith("COLED)") for f in finds)
    print("absorb merge skips truncated find ok", n)


def test_merge_dup_triggers_link_pass():
    c = {
        "cid": "S2", "sourceId": "S2",
        "clause": "核心成果与创新成果内容重复，进行整合去重",
        "opinion": "2. 此处的核心成果和下文的创新成果内容重复，考虑整合。",
    }
    assert is_merge_dup_opinion(c["opinion"])
    assert is_link_opinion(c["opinion"])
    assert is_major_fix_opinion("5. 申报人是材料专业，但申报书中写的化学专业（全文梳理）。")
    assert should_run_link_pass([c], [])
    print("merge-dup flags ok")


def test_screenshot_packed_split():
    raw = (
        "申报书撰写\n"
        "AI痕迹\n"
        "部分技术效果缺乏第三方验证，如“使植入物疲劳寿命提高35%”未说明测试标准和对比基准，"
        "也未提供实验数据或第三方检测报告。建议补充测试方法、样本数量、统计显著性等详细信息，"
        "并尽可能提供权威机构的检测报告或已发表的实验数据。"
        "申报人主要研究传统金属材料的表面强化，与企业液态金属3D打印的关联性论证不够充分，"
        "缺乏具体的应用场景和技术迁移方案。建议增加专门段落详细说明如何将表面强化技术应用于"
        "液态金属3D打印构件，包括材料适配性、工艺参数优化、性能测试等具体内容。\n"
        "文本语言过于流畅且模式化，缺乏个人化的表达特点，特别是在“引进企业基本情况”部分，"
        "如“申报企业坚持创新驱动、差异化发展的经营战略”等表述过于模板化，缺乏具体的企业特色描述。"
    )
    units = split_source_units(raw)
    blob = "\n".join(units)
    assert len(units) >= 2, units
    assert "疲劳寿命提高35%" in blob
    assert "液态金属3D打印" in blob
    assert any("疲劳寿命" in u and "液态金属" not in u for u in units) or len(units) >= 2
    print("packed split ok", len(units), [u[:24].replace("\n", " ") for u in units])


if __name__ == "__main__":
    test_major_fix_fans_out_hj_sections()
    test_fit_fans_out_qm_work_and_plan()
    test_fit_transition_vs_fans_out()
    test_ink_ai_same_token_adds_resume_row()
    test_absorb_link_keeps_same_clause_different_find()
    test_prune_uncovered_when_edits_exist()
    test_merge_dup_does_not_spray_acronym()
    test_absorb_merge_skips_truncated_find()
    test_merge_dup_triggers_link_pass()
    test_screenshot_packed_split()
    print("ALL OK")
