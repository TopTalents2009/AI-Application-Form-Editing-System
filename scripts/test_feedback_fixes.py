# -*- coding: utf-8 -*-
"""未读反馈修复的回归：批注锚点、编号切分、企业名脱敏、整列覆盖。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.inline_opinions import extract_comment_items, is_column_wide_opinion, count_project_rows
from app.runner import (
    split_source_units, _split_inline_numbered, clause_display,
    sort_edits_by_clauses, relabel_edit_clauses,
)
from app.matcher import split_opinion_blocks, keep_blocks_for_app
from app.edit_validate import (
    is_question_only_opinion, sanitize_declaring_company_edits, _employer_support_span,
    sanitize_paper_author_edits, sanitize_editorial_board_edits,
    is_identity_field_edit, sanitize_identity_edits, retarget_pre_return_title_edits,
    sanitize_grounded_edits, detect_work_plan_gaps,
    enforce_no_merge, is_heading_only_edit, filter_heading_only_edits,
    collapse_duplicate_find_edits, flag_title_conflicts, drop_noop_edits,
    filter_question_only_edits,
)
from app.opinion_sanitize import (
    is_year_template_meta, is_identity_meta_text, strip_year_template_header,
    sanitize_opinion_blocks, is_before_body_fragment, is_form_instruction_text,
)
from app.hj_form import remap_qm_section


def test_feedback44_45_46_grounding():
    app = (
        "申报人拟实现工作目标及可行性论证\n"
        "（一）未来三年工作目标\n研发目标：申报人将于X年加入公司。\n"
        "（五）可行性论证分析\n申报人在该领域研发经验和工作基础。\n"
        "七、用人单位情况及承诺\n"
        "综合效益：实现总产值5000万元的目标。\n"
        "将相关工序人工成本降低了约30%\n"
        "Angewandte Chemie, 2015, (14139-14142)\n"
        "Green Chemistry, 2023\n"
        "主持过由比利时领头大学资助的泰捷光伏专项项目，具备扎实的产业落地经验。\n"
    )
    papers = [{
        "find": "Discovery of a Potent Allosteric Kinase Modulator (Angewandte Chemie), 2015, (14139-14142). 30. 16.9",
        "replace": "Discovery of a Potent Allosteric Kinase Modulator (Angewandte Chemie（德国应用化学）), 2015, (14139-14142). 30. 16.9",
        "section": "论文",
    }]
    out, issues = sanitize_grounded_edits(papers, app)
    if out:
        assert "德国应用化学" not in out[0]["replace"], out[0]["replace"]
    assert any("期刊名" in x or "无依据改写" in x for x in issues), issues

    vague = [{
        "find": "将相关工序人工成本降低了约30%，显著提升了航空作业的安全标准与生产效能。",
        "replace": (
            "将相关工序人工成本降低了约30%，显著提升了作业安全标准与生产效能，"
            "实现了显著的工程应用价值。"
        ),
        "section": "专长成果",
    }]
    out, issues = sanitize_grounded_edits(vague, app)
    assert "显著" not in out[0]["replace"], out[0]["replace"]
    assert "30%" in out[0]["replace"]

    fake_co = [{
        "find": "综合效益：实现总产值5000万元的目标。",
        "replace": (
            "产业化效益：依托与中国民航技术装备材料有限公司战略合作及既有示范工程，"
            "在2023年700万元销售额基础上稳步提升产能，推动自动接机系统市场占有率达到50%，"
            "实现规模化产业化落地。"
        ),
        "section": "工作设想",
    }]
    out, issues = sanitize_grounded_edits(fake_co, app)
    assert out, issues
    rep = out[0]["replace"]
    assert "中国民航" not in rep, rep
    assert "700万" not in rep, rep
    assert "50%" not in rep, rep

    salt = [{
        "find": "主持过由比利时领头大学资助的泰捷光伏专项项目，具备扎实的产业落地经验。",
        "replace": (
            "主持过由比利时领头大学资助的泰捷光伏专项项目，具备扎实的产业落地经验，"
            "已形成工业级生产闭环基础。产品通过600小时超长盐雾测试，产能提升300%，年产2亿元。"
        ),
        "section": "工作计划",
    }]
    out, issues = sanitize_grounded_edits(salt, app)
    rep = out[0]["replace"] if out else ""
    assert "600小时" not in rep, rep
    assert "300%" not in rep, rep
    assert "2亿" not in rep, rep
    assert any("无依据数据" in x for x in issues), issues

    clauses = [{
        "cid": "S1", "section": "工作计划",
        "clause": "补充工作计划", "opinion": "工作计划大部分没改，比如说研发目标",
    }]
    edits = [{
        "clauseId": "S1",
        "find": "（五）可行性论证分析\n申报人在该领域研发经验和工作基础。",
        "replace": "（五）可行性论证分析\n申报人具备该领域研发经验和工作基础。",
    }]
    gaps = detect_work_plan_gaps(clauses, edits, app)
    assert any(str(g).startswith("【研发目标漏改】") for g in gaps), gaps
    print("feedback44-46 grounding ok", issues[-3:])


def test_word_point_comment_anchors():
    p = ROOT / "tasks" / "1a0bd6ec56f-d75c3a" / "input" / "冶金园-BAL MUKUND DHAR-修订.docx"
    if not p.exists():
        print("skip word anchors: file missing")
        return
    items = extract_comment_items(p)
    assert len(items) >= 9, items
    with_anchor = [it for it in items if it.get("anchor")]
    assert len(with_anchor) >= 8, [it.get("text") for it in items]
    col = [it for it in items if it.get("scope") == "column" or is_column_wide_opinion(it.get("text") or "", it.get("anchor") or "")]
    assert col, "column-wide comment not detected"
    print("word anchors ok", len(items), "column", [c.get("text")[:20] for c in col])


def test_split_wecom_screenshot_ocr():
    raw = (
        "文秀，鲁汉吉兹博士的材料，我们找了省专家看了，提了几个意见："
        "1.个人贡献部分披露产业化转化情况，增加经济效益方面、量产。。收入。。的表述（加分项，qm比较重视这个）；"
        "2.年薪调高一点，150万；"
        "3.专家表示一直在高校工作，论文不会这么少，咱们再核一下，看看有没有论文补充；"
        "4.三年计划，可行性那里写了申报人研发基础的表述，但缺少论据（实现了什么产业化目标），"
        "5.申报人支持条件：建议学习什维塔那份，写的细一点，增加人员配置，设备安排，产业线供给方面表述；"
        "6.推荐理由方面：增加企业与海外的关联度，提升对外籍人才引进的可能性；"
        "7. “终身副教授”改为“副教授”因为会影响人才入职企业的真实性。"
    )
    units = split_source_units(raw)
    assert len(units) >= 7, units
    blob = "\n".join(units)
    assert "年薪调高一点" in blob
    assert "终身副教授" in blob
    assert "申报人支持条件" in blob
    print("split numbered ok", len(units))


def test_question_unit_and_remap():
    assert is_question_only_opinion("3. 单位是？") is False
    assert is_question_only_opinion("国外助理教授相当于国内副教授？") is True
    sec = remap_qm_section("其他", "个人贡献", "1.个人贡献部分披露产业化转化情况，增加经济效益")
    assert sec == "项目", sec
    sec2 = remap_qm_section("其他", "年薪", "2.年薪调高一点，150万")
    assert sec2 == "其他", sec2
    sec3 = remap_qm_section("其他", "职务", "7. “终身副教授”改为“副教授”")
    assert sec3 == "工作", sec3
    print("question/remap ok")


def test_company_sanitize_and_support_span():
    app = (
        "申报企业：江苏晶华新材料科技有限公司\n"
        "拟提供申报人支持条件\n(300字以内)\n①工作环境 xxx\n"
        "7-2企业荣誉和资质\n"
        "申报人推荐理由\n双方前期在欧洲已有深入对接。\n"
    )
    edits = [
        {
            "find": "该成果以产业化应用落地",
            "replace": "该成果依托江苏晶华新材料科技有限公司推进转化。目前已完成中试并实现工业级批量稳定量产。双方前期已有深入对接，具备良好的合作互信基础。",
            "section": "项目",
        }
    ]
    out, issues = sanitize_declaring_company_edits(edits, app, ["江苏晶华新材料科技有限公司"])
    rep = out[0]["replace"]
    assert "江苏晶华" not in rep, rep
    assert "合作互信基础" not in rep, rep
    assert "已完成中试" in rep
    span = _employer_support_span(app)
    assert "工作环境" in span
    assert "推荐理由" not in span
    print("sanitize/span ok", issues)


def test_project_row_count():
    p = ROOT / "tasks" / "1a0bd6ec56f-d75c3a" / "work" / "txt" / "冶金园-BAL MUKUND DHAR-修订.txt"
    if not p.exists():
        print("skip row count")
        return
    n = count_project_rows(p.read_text(encoding="utf-8"))
    assert n >= 3, n
    print("project rows", n)


def test_short_comment_expands_to_paragraph():
    p = ROOT / "tasks" / "1a0bd82a7a4-1b74eb" / "input" / "冶金园-KATERINA GENSILA MALOLLARI.docx"
    if not p.exists():
        print("skip short comment: file missing")
        return
    items = extract_comment_items(p)
    conv = next(it for it in items if "依托哪些公司转化" in (it.get("text") or ""))
    assert "量产" in (conv.get("anchor") or ""), conv.get("anchor")
    assert (conv.get("anchor") or "") != "产"
    prod = next(it for it in items if "产品名称和应用推广" in (it.get("text") or ""))
    assert "16MPa" in (prod.get("anchor") or "")
    assert len(prod.get("anchor") or "") > 8
    print("short comment expand ok", conv.get("anchor")[:24], prod.get("anchor")[:24])


def test_locate_conversion_not_tech_field():
    from app.manual_fill import locate_anchor, extract_anchor, promote_unknown_to_manual_edits

    txt = (ROOT / "tasks" / "1a0bd82a7a4-1b74eb" / "work" / "txt" / "冶金园-KATERINA GENSILA MALOLLARI.txt").read_text(encoding="utf-8")
    op = "3. 建议给出具体的产品信息，依托哪些公司转化等信息\n标注原文：产"
    find, hint = locate_anchor(txt, extract_anchor(op), section="项目", opinion=op)
    assert "所属技术领域" not in find, find
    assert "量产" in find or "成果转化" in hint, (find, hint)
    find2, hint2 = locate_anchor(txt, "16MPa", section="项目", opinion="建议给出具体产品名称和应用推广情况")
    assert "16MPa" in find2
    assert len(find2) > 8, find2
    clauses = [
        {"cid": "S2", "section": "项目", "clause": "补充产品", "opinion": "建议给出具体产品名称和应用推广情况\n标注原文：16MPa"},
        {"cid": "S3", "section": "项目", "clause": "转化公司", "opinion": op},
    ]
    leftovers = [
        "【Gemini·项目】[S3] 建议给出具体的产品信息：人才库及申报材料中未提供具体合作转化单位名称，需由申报人核实",
        "【Gemini·项目】[S2] 未提供该高强度结构胶粘剂的具体商业产品型号",
    ]
    edits, lo, n = promote_unknown_to_manual_edits(clauses, [], leftovers, txt)
    assert n == 0, (n, edits)
    assert not any(e.get("manualFill") for e in edits)
    print("locate conversion ok", find[:40], "hint", hint)


def test_keep_corresponding_author_on_same_paper():
    find = (
        "2019-10-08 00:00:00\t免疫情绪素：一种由易引发自身免疫反应的 T 细胞所产生的新的焦虑诱发因子"
        "/Immuno-moodulin: a new anxiogenic factor produced by autoimmune-prone T cells\tbioRxiv\t12*/12\n通讯作者"
    )
    bad = (
        "2020-05-18 00:00:00\tImmuno-moodulin：一种由膜联蛋白-A1转基因自身免疫倾向T细胞产生的新型致焦虑因子"
        "/Immuno-moodulin: a new anxiogenic factor produced by Annexin-A1 transgenic autoimmune-prone T cells"
        "\tBrain, Behavior, and Immunity\t1/1\n第一作者兼通讯作者"
    )
    other = (
        "2008-12-01 00:00:00\t膜联蛋白 A1 和糖皮质激素作为炎症消退的效应因子"
        "/Annexin A1 and glucocorticoids as effectors of the resolution of inflammation"
        "\tNature Reviews Immunology\t2/2\n共同第一作者"
    )
    edits = [
        {"find": find, "replace": bad, "opinionGemini": bad, "section": "专长成果"},
        {"find": "2015-06-05\tMassage-like stroking boosts the immune system in mice\tScientific reports\t6/6", "replace": other},
        {"find": find, "replace": bad, "opinion": "改为第一作者", "clause": "作者位次"},
    ]
    out, issues = sanitize_paper_author_edits(edits)
    rep = out[0]["replace"]
    assert "12*/12" in rep, rep
    assert "第一作者" not in rep, rep
    assert "通讯作者" in rep, rep
    assert "Brain, Behavior, and Immunity" in rep
    assert "12*/12" in out[0]["opinionGemini"]
    assert "第一作者" not in out[0]["opinionGemini"]
    assert "2/2" in out[1]["replace"]
    assert "共同第一作者" in out[1]["replace"]
    assert "1/1" in out[2]["replace"]
    assert issues and "作者位次" in issues[0]
    print("author rank ok", issues[0])


def test_editorial_board_is_stable():
    app = (
        "4.其他（包括在国际学术会议做重要报告等情况）\n"
        "Others(including lectures delivered at international academic conferences)\n"
    )
    pool = "申报人策划并主编神经元与免疫细胞双向交流研究专题，系统梳理其作用。"
    clauses = [{
        "cid": "S2",
        "section": "专长成果",
        "clause": "补充列出核心期刊编委任职",
        "opinion": "2.科研情况及代表性成果中--核心期刊编委要列出;",
    }]
    invented = (
        "4.其他（包括在国际学术会议做重要报告等情况）\n"
        "Others(including lectures delivered at international academic conferences)\n"
        "学术兼职与核心期刊编委：担任《Frontiers in Immunology》专刊主编，长期担任特约审稿专家。"
    )
    edits = [{
        "find": app.strip(),
        "replace": invented,
        "opinionGemini": invented,
        "clauseId": "S2",
        "opinion": clauses[0]["opinion"],
        "clause": clauses[0]["clause"],
    }]
    leftovers = [
        "【Gemini·专长成果】[S2] 补充列出核心期刊编委任职：请人工核实",
        "【Gemini·专长成果】【意见未覆盖】S2 补充列出核心期刊编委任职：2.科研情况及代表性成果中--核心期刊编委要列出;",
        "【Gemini·其他】[S4] 补充提供承担项目的证明材料",
    ]
    out, issues, lo = sanitize_editorial_board_edits(edits, clauses, app, pool, leftovers)
    assert len(out) == 1, out
    assert "策划并主编神经元与免疫细胞双向交流研究专题" in out[0]["replace"]
    assert "审稿" not in out[0]["replace"]
    assert "Frontiers" not in out[0]["replace"]
    assert out[0]["clauseId"] == "S2"
    assert all("S2" not in str(x) for x in lo)
    assert any("承担项目" in str(x) for x in lo)
    assert issues
    again, _, _ = sanitize_editorial_board_edits(out, clauses, app, pool, lo)
    assert again[0]["replace"] == out[0]["replace"]
    print("editorial board ok")


def test_split_multi_person_summary_by_id():
    raw = (
        "40302\n"
        "突出高水平期刊与影响因子：“申报人累计发表论文14篇”处，需重点突出知名顶刊名称及高影响因子（IF）等量化表现。\n"
        "强化推荐理由的人企契合度：结合企业的具体技术瓶颈或战略发展方向，深入阐述申报人技术服务于企业解决难题的匹配度。\n"
        "补充近五年项目成果：补充提供近五年内产出的关键科研/工程项目成果。\n"
        "30708\n"
        "强化推荐理由的人企契合度：紧密结合企业技术瓶颈与战略方向，突出申报人技术与企业攻坚方向的契合性。\n"
        "补齐关键算法佐证材料：针对个人基本情况中提及的“响应曲面优化置信区域算法”，补充包含该技术的项目、论文等直接佐证材料。\n"
        "补充近五年第一负责人项目：补充近五年内申报人作为第一责任人主持/负责的重大项目。\n"
        "49547\n"
        "重写个人基本情况（300字）：彻底放弃简历式成就罗列，采用故事性、价值导向的方式重新撰写。\n"
        "共性优化要求\n"
        "人企匹配导向：推荐理由及正文描述需全面贴近申报企业的业务方向与战略需求。\n"
        "强化产业化落地：充分挖掘工作经历与业绩材料中的转化效益与应用实效。"
    )
    blocks = split_opinion_blocks(raw)
    heads = [blk.split("\n", 1)[0].strip() for blk in blocks]
    assert "30708" in heads, heads
    assert "40302" in heads, heads
    assert any("共性" in h for h in heads), heads
    kept, notes = keep_blocks_for_app(blocks, "30708")
    blob = "\n".join(kept)
    assert "响应曲面优化置信区域算法" in blob
    assert "第一责任人" in blob
    assert "累计发表论文14篇" not in blob
    assert "彻底放弃简历式" not in blob
    assert "人企匹配导向" in blob
    assert notes
    units = split_source_units(raw, app_no="30708")
    assert len(units) >= 3, units
    joined = "\n".join(units)
    assert "响应曲面优化置信区域算法" in joined
    assert "第一责任人" in joined
    assert "累计发表论文14篇" not in joined
    print("multi-person summary ok", len(units), notes)


def test_feedback43_project_proof_kinds():
    from app.attachments import extract_needed_kinds

    labels = [k["label"] for k in extract_needed_kinds(["4.承担项目需要证明材料;", "6.成果转化缺少证明;"])]
    assert "项目证明" in labels, labels
    assert "成果转化证明" in labels, labels
    leftover = "需线下补充提供申报人主持/参与代表性科研项目的立项通知书、任务书或项目资助机构出具的主持人身份证明等扫描件"
    labels2 = [k["label"] for k in extract_needed_kinds([leftover])]
    assert "身份证明" not in labels2, labels2
    print("feedback43 kinds ok", labels)


def test_project_paper_opinion_split():
    from app.attachments import extract_needed_kinds, format_attach_prompt, catalog_from_attach_items
    from app.runner import expand_qm_paper_project_clauses

    op = "修改意见：请补充这个人才的项目论文材料，并补充这两个模块的的申报书文字内容"
    labels = [k["label"] for k in extract_needed_kinds([op])]
    assert "论文全文" in labels, labels
    assert "项目证明" in labels, labels
    clauses = [{
        "cid": "S1", "sourceId": "S1", "section": "项目",
        "clause": "补充项目模块", "opinion": op,
    }]
    out = expand_qm_paper_project_clauses(clauses)
    secs = {c["section"] for c in out}
    assert "论文" in secs and "项目" in secs, out
    prompt = format_attach_prompt({
        "needed": ["论文全文"],
        "items": [{"kind": "论文全文", "title": "Demo", "filename": "p001.pdf", "download": "/x"}],
        "paperRecords": [{"title": "Demo Paper", "journal": "Nature", "year": "2016", "doi": "10.1/x"}],
        "notes": [],
    })
    assert "论文系统题录" in prompt and "Demo Paper" in prompt
    recs = catalog_from_attach_items([
        {"kind": "论文全文", "title": "复数躁狂游戏增强知识", "filename": "p001.pdf"},
        {"kind": "论文全文", "title": "p001.pdf", "filename": "p001.pdf"},
        {"kind": "论文装订附件", "title": "装订附件 48884.pdf", "filename": "x.pdf"},
    ])
    assert recs and recs[0]["title"] == "复数躁狂游戏增强知识", recs
    print("project+paper opinion split ok", labels)


def test_year_template_header_not_identity_edit():
    header = (
        "【26年 QM → 27年模板修改意见】\n"
        "申报人：PHAM BAO TRUNG\n"
        "申报 ID：42413\n"
        "库内 id：126"
    )
    birth = (
        "出生日期：1986-02-13\n"
        "模板：QM\n"
        "来源：26年\n"
        "请按下列条款修改申报书原文；「修改前」用于定位，「修改后」为写入内容。"
    )
    real = "1. 【申报类型】\n   修改前：青年人才\n   修改后：创新人才"
    proof = "2. 出生年月在1987年1月1日以前的，同步将职位修改为副高级以上职位（与申报书「回国前职务」一致）。"
    assert is_year_template_meta(header)
    assert is_year_template_meta(birth)
    assert is_identity_meta_text("申报人出生日期（1986-02-13）及模板修改指引")
    assert is_identity_meta_text("更正封面申报人姓名")
    assert not is_year_template_meta(real)
    assert not is_year_template_meta(proof)
    assert not is_identity_meta_text(real)
    mixed = header + "\n" + real
    assert "创新人才" in strip_year_template_header(mixed)
    assert "PHAM BAO TRUNG" not in strip_year_template_header(mixed)
    blocks, notes = sanitize_opinion_blocks([
        {"id": "S1", "name": "42413_修改意见.txt", "text": header},
        {"id": "S2", "name": "42413_修改意见.txt", "text": birth},
        {"id": "S3", "name": "42413_修改意见.txt", "text": real},
        {"id": "S4", "name": "42413_修改意见.txt", "text": proof},
    ])
    texts = [b["text"] for b in blocks]
    assert real in texts
    assert proof in texts
    assert all("PHAM BAO TRUNG" not in t or "修改前" in t for t in texts)
    assert any("出生日期" in n and "不改" in n for n in notes)
    edits = [
        {
            "find": "申 报 人    ANGELOPOULOS IOANNIS",
            "replace": "申 报 人    PHAM BAO TRUNG",
            "clause": "更正封面申报人姓名",
            "opinion": header,
        },
        {
            "find": "有效证件姓名\nANGELOPOULOS IOANNIS",
            "replace": "有效证件姓名\nPHAM BAO TRUNG",
            "clause": "更正有效证件姓名",
            "opinion": header,
        },
        {
            "find": "1984.07.30",
            "replace": "1986-02-13",
            "clause": "核准出生日期为1986-02-13",
            "opinion": birth,
        },
        {
            "find": "青年人才",
            "replace": "创新人才",
            "clause": "申报类型由青年人才修改为创新人才",
            "opinion": real,
        },
        {
            "find": "功率芯片应用工程师",
            "replace": "首席功率芯片应用工程师",
            "clause": "回国前职务修改为首席功率芯片应用工程师",
            "opinion": "4. 【回国前职务】\n   修改前：功率芯片应用工程师\n   修改后：首席功率芯片应用工程师",
        },
    ]
    app = (
        "申 报 人    ANGELOPOULOS IOANNIS\n"
        "有效证件姓名\nANGELOPOULOS IOANNIS\n性别\n1986-02-13\n越南\n1984.07.30\n国籍地区\n希腊\n"
    )
    assert is_identity_field_edit(edits[0], app)
    assert is_identity_field_edit(edits[1], app)
    assert is_identity_field_edit(edits[2], app)
    assert is_identity_field_edit({
        "find": "ANGELOPOULOS IOANNIS",
        "replace": "PHAM BAO TRUNG",
        "clause": "申报人及项目ID基础信息说明",
        "opinion": header,
    }, app)
    assert is_identity_field_edit({
        "find": "1984.07.30",
        "replace": "1986-02-13",
        "clause": "申报人出生日期（1986-02-13）及模板修改指引",
        "opinion": birth,
    }, app)
    assert not is_identity_field_edit(edits[3], app)
    assert not is_identity_field_edit(edits[4], app)
    out, issues = sanitize_identity_edits(edits, app)
    assert len(out) == 2, [e.get("clause") for e in out]
    assert {e["replace"] for e in out} == {"创新人才", "首席功率芯片应用工程师"}
    assert any("身份栏不可改" in x for x in issues)
    raw = (
        "【26年 QM → 27年模板修改意见】\n"
        "申报人：KRISTEN NICOLE PARRISH\n"
        "申报 ID：54578\n"
        "库内 id：829\n"
        "出生日期：1986-01-01\n"
        "模板：QM\n"
        "来源：26年\n\n"
        "请按下列条款修改申报书原文；「修改前」用于定位，「修改后」为写入内容。\n\n"
        "1. 【申报类型】\n"
        "   修改前：青年人才\n"
        "   修改后：创新人才\n\n"
        "2. 【回国前职务中文】\n"
        "   修改前：功率芯片应用工程师\n"
        "   修改后：首席功率芯片应用工程师\n"
    )
    units = split_source_units(raw)
    cleaned, _ = sanitize_opinion_blocks([{"id": "S" + str(i), "name": "op.txt", "text": u} for i, u in enumerate(units, 1)])
    cleaned_txt = "\n".join(b["text"] for b in cleaned)
    assert "创新人才" in cleaned_txt
    assert "首席功率芯片应用工程师" in cleaned_txt
    assert not any(is_year_template_meta(b["text"]) for b in cleaned)
    print("year-template identity guard ok", len(out), issues)


def test_pre_return_title_not_domestic_equiv():
    from app.manual_fill import locate_anchor, locate_pre_return_title

    app = (
        "现工作单位\n亚里士多德大学\n"
        "回国(来华)前职务\nAssociate Professor\n副教授\n"
        "相当于国内职务情况\n引进职务\n技术总监\n"
    )
    zh, hint = locate_anchor(app, "", opinion="2. 【回国前职务中文】\n   修改前：研究员\n   修改后：首席研究员")
    assert "回国(来华)前职务" in zh, zh
    assert "相当于国内职务情况" not in zh, zh
    assert "副教授" in zh, zh
    en, _ = locate_anchor(app, "", opinion="3. 【回国前职务英文】\n   修改前：Researcher\n   修改后：Chief Researcher")
    assert "Associate Professor" in en, en
    assert "相当于国内职务情况" not in en, en
    hit, _ = locate_pre_return_title(app, "zh")
    assert hit.startswith("回国(来华)前职务"), hit
    wrong = [{
        "find": "副教授\n相当于国内职务情况",
        "replace": "首席研究员\n相当于国内职务情况",
        "clause": "回国前职务中文修改为首席研究员",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究员\n   修改后：首席研究员",
    }]
    fixed, issues = retarget_pre_return_title_edits(wrong, app)
    assert len(fixed) == 1
    assert "相当于国内职务情况" not in fixed[0]["find"], fixed[0]
    assert "回国(来华)前职务" in fixed[0]["find"]
    assert "首席研究员" in fixed[0]["replace"]
    assert any("回国前职务定位" in x for x in issues)
    print("pre-return title locate ok", fixed[0]["find"].replace("\n", "|"))


def test_pre_return_title_keeps_document_line_order():
    """Word 抽出中文在前、英文在后时，find 必须保持该顺序，去空白后才能命中。"""
    from app.manual_fill import locate_pre_return_title
    from app.runner import find_in_app_text

    app = (
        "现工作单位\n英国标准协会\n"
        "回国（来华）前职务\n高级专家\nSenior Specialist\n"
        "用人单位名称\n东莞富美康电器科技有限公司\n"
        "引进职务\n技术总监\n"
    )
    zh, _ = locate_pre_return_title(app, "zh")
    en, _ = locate_pre_return_title(app, "en")
    assert find_in_app_text(app, zh), zh
    assert find_in_app_text(app, en), en
    assert "高级专家" in zh, zh
    assert "Senior Specialist" in en, en
    assert "高级专家" in en
    assert en.index("高级专家") < en.index("Senior Specialist"), en
    assert "Senior Specialist\n高级专家" not in zh
    assert "Senior Specialist\n高级专家" not in en
    buggy = [
        {
            "find": "回国（来华）前职务\nSenior Specialist\n高级专家",
            "replace": "回国（来华）前职务\nSenior Specialist\n首席工程师",
            "clause": "2. 【回国前职务中文】",
            "opinion": "2. 【回国前职务中文】\n   修改前：高级专家\n   修改后：首席工程师",
        },
        {
            "find": "回国（来华）前职务\nSenior Specialist",
            "replace": "回国（来华）前职务\nChief Engineer",
            "clause": "3. 【回国前职务英文】",
            "opinion": "3. 【回国前职务英文】\n   修改前：Senior Specialist\n   修改后：Chief Engineer",
        },
    ]
    fixed, issues = retarget_pre_return_title_edits(buggy, app)
    assert len(fixed) == 2
    for e in fixed:
        assert find_in_app_text(app, e["find"]), e["find"]
        assert "相当于国内" not in e["find"]
    assert "首席工程师" in fixed[0]["replace"], fixed[0]
    assert "Chief Engineer" in fixed[1]["replace"], fixed[1]
    assert any("回国前职务定位" in x for x in issues)
    print("pre-return zh-then-en document order ok", fixed[0]["find"].replace("\n", "|"), "/", fixed[1]["find"].replace("\n", "|"))


def test_feedback47_no_split_summary_counts():
    find = "成功主持过NIH R01等多项高水平科研项目，其深厚的国际化视野与科技成果转化经验，"
    rep = (
        "先后主持及参与美国国立卫生研究院（NIH）、哈佛医学院等重点前沿科研项目4项，"
        "在Biomaterials等权威学术期刊发表代表性论文4篇，获授权发明专利7项，"
        "其深厚的国际化视野与科技成果转化经验。"
    )
    out, issues = enforce_no_merge([{
        "find": find, "replace": rep, "clause": "成果汇总补充亮点学术成果及字数要求",
        "opinion": "专长及代表性成果中成果汇总信息不全，所有亮点学术成果都要放到里面。",
    }], find + "\n" + "申报人曾创办两家生物技术公司")
    assert len(out) == 1, (len(out), issues, [x.get("replace") for x in out])
    assert "项目4项" in out[0]["replace"]
    assert "论文4篇" in out[0]["replace"]
    assert not any("正序拆分" in x for x in issues), issues
    print("feedback47 no split summary counts ok")


def test_feedback47_split_handwritten_paragraphs():
    raw = (
        "审查意见（仅供参考）\n"
        "专长及代表性成果中成果汇总信息不全，所有亮点学术成果都要放到里面，举例：发表了多少篇论文；字数不少于4000字。\n"
        "代表性论著中的申报人角色一栏填通讯作者或其他，论文顺序按照QR排序，并在申报人角色一栏附上每篇论文QR。\n"
        "回国时间写到月即可，例如2026.1。"
    )
    units = split_source_units(raw)
    assert len(units) >= 3, units
    blob = "\n".join(units)
    assert "成果汇总信息不全" in blob
    assert "按照QR排序" in blob
    assert "回国时间写到月" in blob
    print("feedback47 split handwritten paragraphs ok", len(units))


def test_feedback48_drop_heading_only():
    e1 = {"find": "一、未来三年工作目标", "replace": "（一）未来三年工作目标",
          "clause": "(一)未来三年工作目标：按年度分项或合并撰写", "opinion": "可按年度分项撰写"}
    e2 = {"find": "五、可行性论证", "replace": "（五）可行性论证分析",
          "clause": "(五)可行性论证分析框架整理", "opinion": "(五)可行性论证分析"}
    e3 = {
        "find": "五、可行性论证\n1.申报人研发基础：深耕MCR领域30年。",
        "replace": "（五）可行性论证分析\n1.申报人在该领域研发经验和工作基础：深耕MCR领域30年，发表论文432篇。",
        "clause": "补充研发基础", "opinion": "小标题，请按此更新并补充研发投入",
    }
    assert is_heading_only_edit(e1)
    assert is_heading_only_edit(e2)
    assert not is_heading_only_edit(e3)
    kept, issues = filter_heading_only_edits([e1, e2, e3])
    assert len(kept) == 1, kept
    assert kept[0] is e3
    assert len(issues) == 2
    industry = {
        "find": "严重制约了我国战略性新兴产业的供应链安全与自主可控。",
        "replace": "严重制约了我国航空航天、高端芯片先进封装等战略性新兴产业的供应链安全与自主可控。",
        "clause": "6. 列出几个代表性高端产业",
        "opinion": "列出几个代表性高端产业，最好是关系国家战略的领域，如航空航天、芯片等",
        "clauseId": "S6",
    }
    dual = {
        "find": "本项目是支撑新能源汽车电力电子系统及高端芯片集成的关键“补链”工程。高可靠性胶粘剂直接决定组件在严苛环境下的服役寿命，实现其产业化攻关，是落实国家“双碳”战略、推动制造业向中高端迈进的迫切要求。",
        "replace": "本项目是支撑新能源汽车电力电子系统及高端芯片集成的关键“补链”工程。高可靠性胶粘剂直接决定组件在严苛环境下的服役寿命，实现其产业化攻关，是落实国家集成电路关键材料自主可控战略、推动制造业向中高端迈进的迫切要求。",
        "clause": "7. 这个方向貌似和“双碳”战略不怎么相关吧",
        "opinion": "这个方向貌似和“双碳”战略不怎么相关吧？可以查一下高端芯片相关的国家战略",
        "clauseId": "S7",
    }
    bg = {
        "find": "1、背景\n目前，具备高温环境下长期稳定性的结构胶粘剂市场长期被海外巨头垄断，严重制约了我国战略性新兴产业的供应链安全与自主可控。",
        "replace": "1、背景\n目前，具备高温环境下长期稳定性的结构胶粘剂市场长期被海外巨头垄断，严重制约了我国高端芯片、航空航天及智能装备等战略性新兴产业的供应链安全与自主可控。",
        "clauseId": "S6",
        "opinion": "列出几个代表性高端产业",
    }
    innov = {
        "find": "（四）创新之处\n1、国内外对比分析\n海外巨头长期占据高端市场，国内产品多集中于中低端。",
        "replace": "（四）创新之处\n1、国内外对比分析\n本项目创新性引入仿生分子设计与纳米杂化增韧体系，突破180℃极温稳定性瓶颈。",
        "clauseId": "S8",
        "opinion": "只写出来当前问题，没有写成创新之处",
    }
    assert not is_heading_only_edit(industry), industry
    assert not is_heading_only_edit(dual)
    assert not is_heading_only_edit(bg)
    assert not is_heading_only_edit(innov)
    kept2, issues2 = filter_heading_only_edits([industry, dual, bg, innov, e1])
    assert e1 not in kept2
    assert industry in kept2 and dual in kept2 and bg in kept2 and innov in kept2
    print("feedback48 drop heading-only ok")


def test_heading_only_rewrite_question_keeps_gemini():
    from app.manual_fill import realize_rewrite_question_edits
    app = (
        "所属前沿领域\n脑科学\n"
        "申报人所属技术领域\n生物医药产业 - 生物医学工程\n"
        "申报人基本情况 (300字以内)\n"
        "①重要履历\n"
        "申报人是自身技术创业家与光成像专家。曾于新加坡国立大学（QS8）深造，获光学生物成像博士学位。"
        "后继续在新加坡国立大学从事博士后研究。曾于“国际性人才投资创业加速器”之称的创业者伊始担任COO，"
        "后创立莱姆尼斯科技公司担任CEO兼COO，因其虚拟现实技术先进后被世界500强的META收购。"
        "现于INK AI有限公司担任联合创始人兼CPO。\n"
        "②主要技术能力\n申报人具备光学成像能力。\n"
    )
    e = {
        "find": "脑科学",
        "replace": "智能光电",
        "clause": "所属前沿领域",
        "opinion": "依托企业是光学仪器方向，脑科学合适吗？",
        "clauseId": "S1",
        "opinionGemini": "智能光电",
    }
    kept, issues = filter_heading_only_edits(
        [e],
        [{"cid": "S1", "opinion": "依托企业是光学仪器方向，脑科学合适吗？\n标注原文：脑科学"}],
    )
    assert len(kept) == 1, (kept, issues)
    assert kept[0].get("manualFill") is not True
    assert kept[0]["replace"] == "智能光电"
    realized, _ = realize_rewrite_question_edits(
        kept,
        [{"cid": "S1", "opinion": "1. （依托企业是光学仪器方向，脑科学合适吗？）\n标注原文：脑科学"}],
        app,
    )
    row = realized[0]
    assert row.get("manualFill") is not True
    assert "脑科学" in row["find"]
    assert "智能光电" in row["replace"]
    assert "脑科学" not in row["replace"]
    assert "智能光电" in str(row.get("opinionGemini") or "")

    s3 = {
        "find": "技术创业家",
        "replace": "技术型创业者",
        "clauseId": "S3",
        "opinion": (
            "叙述混乱。一、直接写博士毕业于新加坡国立大学；二、技术创业家表述不符合中文习惯；"
            "三创业者伊始是什么？四、因其虚拟现实技术先进后被世界500强的META收购，人被收购了？此段叙述不通顺！"
        ),
    }
    out3, notes = realize_rewrite_question_edits(
        [s3],
        [{"cid": "S3", "opinion": s3["opinion"] + "\n标注原文：术创业家与光成像专家。"}],
        app,
    )
    r3 = out3[0]
    assert r3.get("manualFill") is not True
    assert "技术创业家" in r3["find"]
    assert "博士毕业于新加坡国立大学" in r3["replace"]
    assert "技术创业家" not in r3["replace"]
    assert "创业者伊始" not in r3["replace"]
    assert "该公司因虚拟现实技术先进被世界500强META收购" in r3["replace"]
    assert r3["opinionGemini"] == r3["replace"]
    assert any("履历叙述" in x for x in notes)

    missing, miss_notes = realize_rewrite_question_edits(
        [],
        [{"cid": "S1", "opinion": "依托企业是光学仪器方向，脑科学合适吗？\n标注原文：脑科学"}],
        app,
    )
    assert missing and "光学仪器" in missing[0]["replace"]
    assert missing[0].get("manualFill") is not True

    body = {
        "find": "申报人长期从事脑科学成像研究。",
        "replace": "申报人长期从事光学仪器与精密成像研究。",
        "clauseId": "S5",
        "opinion": "依托企业是光学仪器方向，脑科学合适吗？",
    }
    kept_body, _ = filter_heading_only_edits([body])
    assert kept_body == [body]
    assert not kept_body[0].get("manualFill")
    q_only, q_issues = filter_heading_only_edits([
        {"find": "一、未来三年工作目标", "replace": "（一）未来三年工作目标",
         "clause": "按年度分项", "opinion": "可按年度分项撰写"},
    ])
    assert q_only == []
    assert any("已剔除" in x for x in q_issues)
    print("heading-only rewrite question keeps gemini ok")


def test_feedback49_clause_order_and_label():
    clauses = [
        {"cid": "S1", "opinion": "FULVIO DACQUISTO常州恒邦药业有限公司:\n1.科研情况及代表性成果中--创新成果缺论文支持;"},
        {"cid": "S7", "opinion": "7.研究目标的创新型不够;"},
        {"cid": "S8", "opinion": "8.研发内容写的风湿性关节炎与企业不相关;"},
        {"cid": "S9", "opinion": "9.拟解决的关键问题太学术，不够产业化。"},
    ]
    assert clause_display(clauses[0]).startswith("1. ")
    assert "创新成果缺论文支持" in clause_display(clauses[0])
    assert clause_display(clauses[1]).startswith("7. ")
    edits = [
        {"clauseId": "S7", "find": "b", "clause": "提升研究目标创新性"},
        {"clauseId": "S9", "find": "d", "clause": "调整拟解决关键问题1"},
        {"clauseId": "S8", "find": "c", "clause": "删除风湿性关节炎"},
        {"clauseId": "S1", "find": "a", "clause": "创新成果补充论文支持"},
    ]
    from app.runner import relabel_edit_clauses
    labeled = relabel_edit_clauses(edits, clauses)
    ordered = sort_edits_by_clauses(labeled, clauses)
    assert [e["clauseId"] for e in ordered] == ["S1", "S7", "S8", "S9"]
    assert ordered[0]["clause"].startswith("1. ")
    assert ordered[1]["clause"].startswith("7. ")
    print("feedback49 clause order and label ok")


def test_feedback50_intro_fans_out_projects():
    from app.runner import expand_qm_mixed_profile_clauses
    op = (
        "48615申报书写的倒是很工整，个人简介哪里，申报人掌握什么技术，精通什么，"
        "描述太普通，参与重点项目情况也少，项目效益换算成人民币。"
        "1.把引进企业拟攻关的技术目标抄成了人才现在的成果，第21页三、拟解决的关键技术问题，"
        "指标一模一样容易雷同。"
    )
    out = expand_qm_mixed_profile_clauses([{
        "cid": "S1", "sourceId": "S1", "section": "基本信息",
        "clause": "个人简介描述太普通", "opinion": op,
    }])
    secs = {c["section"] for c in out}
    assert "基本信息" in secs, out
    assert "项目" in secs, out
    assert "工作计划" in secs, out
    print("feedback50 intro fans out project+work-plan ok", [c["section"] for c in out])
    only_intro = expand_qm_mixed_profile_clauses([{
        "cid": "S1", "sourceId": "S1", "section": "基本信息",
        "clause": "个人简介", "opinion": "个人简介描述太普通，参与重点项目情况也少，项目效益换算成人民币。",
    }])
    secs2 = {c["section"] for c in only_intro}
    assert secs2 == {"基本信息", "项目"}, only_intro


def test_feedback51_work_plan_merged_limit():
    from app.form_reqs import apply_edits_to_text, char_count, enforce_merged_char_limits, parse_fields
    body = "甲" * 1400
    app = (
        "填表须知\n一、按栏填写。\n"
        "一、基本信息\n"
        "申报人拟实现工作目标及可行性论证（限1500字）\n"
        + body + "\n"
        "七、用人单位情况及承诺\n企业名称\n"
    )
    _, fields = parse_fields(app)
    assert any("工作目标及可行性" in str(f.get("title")) and int(f.get("n") or 0) == 1500 for f in fields), fields
    edits = [{"find": body[:30], "replace": body[:30] + ("乙" * 250), "section": "工作计划"}]
    notes = enforce_merged_char_limits(edits, app)
    block = body
    applied, _ = apply_edits_to_text(block, edits)
    assert char_count(applied) <= 1500, (char_count(applied), notes, edits[0]["replace"][:40])
    assert notes
    print("feedback51 merged work-plan limit ok", notes[0], char_count(applied))


def test_feedback52_collapse_same_find():
    gem = (
        "先后主持及参与美国国立卫生研究院（NIH）、哈佛医学院等重点前沿科研项目4项，"
        "在Biomaterials等权威学术期刊发表代表性论文4篇，获授权发明专利7项，"
        "其深厚的国际化视野与科技成果转化经验。"
    )
    find = "成功主持过NIH R01等多项高水平科研项目，其深厚的国际化视野与科技成果转化经验，"
    edits = [
        {"find": find, "replace": gem[:20], "opinionGemini": gem, "_k": "k1"},
        {"find": find, "replace": "项目4项，在Biomaterials", "opinionGemini": gem, "_k": "k1"},
        {"find": find, "replace": "论文4篇，获授权发明", "opinionGemini": gem, "_k": "k1"},
        {"find": "申报人曾创办两家生物技术公司并担任CEO，" + find, "replace": "专利7项，其深厚的国际化视野", "opinionGemini": gem, "_k": "k1"},
    ]
    out, issues = collapse_duplicate_find_edits(edits)
    assert len(out) == 2, [x.get("find")[:24] for x in out]
    same = [x for x in out if x.get("find") == find]
    assert len(same) == 1 and "项目4项" in same[0]["replace"] and "论文4篇" in same[0]["replace"]
    assert any(x.get("find") != find for x in out)
    assert any("重复锚点" in x for x in issues)
    print("feedback52 collapse same find ok")


def test_feedback53_connect_retryable():
    from app.opinion_extract import _payload_shape_retryable
    from app.llm import _is_connect_err, _is_read_err
    assert _payload_shape_retryable("无法连接 cdn.12ai.org：ConnectError")
    assert _is_connect_err(Exception("无法连接 cdn.12ai.org：ConnectError"))
    assert _payload_shape_retryable("cdn.12ai.org 读流中断：ReadError")
    assert _is_read_err(Exception("cdn.12ai.org 读流中断：ReadError"))
    print("feedback53 connect retryable ok")


def test_year_template_before_not_split():
    raw = (
        "5. 【申报人基本情况】\n"
        "   修改前：①重要履历\n"
        "申报人博士毕业于意大利马尔凯理工大学信息工程专业。现任马尔凯理工大学研究助理。\n"
        "②主要技术能力\n"
        "申报人具备扎实的模型预测控制与系统建模能力。\n"
        "③标志性成果\n"
        "申报人完成多项智能控制框架开发。\n"
        "   修改后：①重要履历\n"
        "申报人博士毕业于意大利马尔凯理工大学信息工程专业。现任马尔凯理工大学首席研究员。\n"
        "②主要技术能力\n"
        "申报人具备扎实的模型预测控制与系统建模能力。\n"
        "③标志性成果\n"
        "申报人完成多项智能控制框架开发。\n"
        "\n合计 5 处需修改。\n"
        "1. 发文时间改为2027年2月-3月。\n"
    )
    units = split_source_units(raw)
    assert not any(u.strip().startswith("②") for u in units), units
    assert not any(u.strip().startswith("③") for u in units), units
    assert any("申报人基本情况" in u and "修改后" in u and "②主要技术能力" in u for u in units), units
    assert any("发文时间" in u for u in units)
    assert is_before_body_fragment("②主要技术能力\n申报人具备扎实的模型预测控制")
    assert is_form_instruction_text("七、有关证明材料须严格按要求提供齐全。")
    blocks, _ = sanitize_opinion_blocks([
        {"id": "S1", "name": "op.txt", "text": "②主要技术能力\n申报人具备扎实的模型预测控制"},
        {"id": "S2", "name": "op.txt", "text": "七、有关证明材料须严格按要求提供齐全。"},
        {"id": "S3", "name": "op.txt", "text": units[0]},
    ])
    texts = [b["text"] for b in blocks]
    assert not any(t.strip().startswith("②") for t in texts)
    assert not any("证明材料须严格" in t for t in texts)
    print("year-template before-body not split ok", len(units))


def test_question_rewrite_kept():
    assert is_question_only_opinion("国外助理教授相当于国内副教授？") is True
    assert is_question_only_opinion("柯里姆私人有限公司？") is True
    assert is_question_only_opinion("脑科学（依托企业是光学仪器方向，脑科学合适吗？）") is False
    assert is_question_only_opinion("这段职责怎么会写成系统研发？按专业改写偏光学/机电。") is False
    kept, issues = filter_question_only_edits(
        [{"clauseId": "S5", "find": "脑科学", "replace": "智能光电", "clause": "领域"}],
        [{"cid": "S5", "opinion": "所属前沿领域\n脑科学（依托企业是光学仪器方向，脑科学合适吗？）"}],
    )
    assert len(kept) == 1, (kept, issues)
    dropped, _ = filter_question_only_edits(
        [{"clauseId": "S1", "find": "助理教授", "replace": "副教授"}],
        [{"cid": "S1", "opinion": "国外助理教授相当于国内副教授？"}],
    )
    assert dropped == []
    print("question rewrite kept ok")


def test_title_conflict_keep_both():
    find = "现任马尔凯理工大学研究助理。"
    edits = [
        {"find": find, "replace": "现任马尔凯理工大学首席研究员。", "clauseId": "S2"},
        {"find": find, "replace": "现任马尔凯理工大学副教授。", "clauseId": "S4"},
    ]
    collapsed, _ = collapse_duplicate_find_edits(edits)
    assert len(collapsed) == 2, collapsed
    flagged, issues = flag_title_conflicts(collapsed)
    assert all(e.get("conflict") for e in flagged)
    assert any("职务冲突" in x for x in issues)
    out, _ = drop_noop_edits([
        {"find": find, "replace": find, "clause": "空改"},
        {"find": find, "replace": "现任马尔凯理工大学首席研究员。"},
        {"find": find, "replace": find, "manualFill": True},
    ])
    assert len(out) == 2
    assert any(e.get("manualFill") for e in out)
    print("title conflict keep both ok")


def test_pre_return_uses_resume_when_before_there():
    from app.manual_fill import locate_anchor, locate_resume_sentence, change_needle
    app = (
        "回国(来华)前职务\nAssociate Professor\n副教授\n"
        "相当于国内职务情况\n副教授\n"
        "①重要履历\n申报人博士毕业于意大利马尔凯理工大学。现任马尔凯理工大学研究助理。\n"
        "②主要技术能力\n建模能力。\n"
    )
    zh, hint = locate_anchor(
        app, "",
        opinion="2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    )
    assert "回国(来华)前职务" in zh, (zh, hint)
    assert "副教授" in zh, zh
    assert "研究助理" not in zh, zh
    assert "相当于国内职务情况" not in zh, zh
    resume_op = (
        "5. 【申报人基本情况】\n"
        "   修改前：①重要履历\n申报人博士毕业于意大利马尔凯理工大学。现任马尔凯理工大学研究助理。\n"
        "   修改后：①重要履历\n申报人博士毕业于意大利马尔凯理工大学。现任马尔凯理工大学首席研究员。"
    )
    loc5, _ = locate_anchor(app, "", opinion=resume_op)
    assert "研究助理" in loc5, loc5
    assert "现任马尔凯理工大学" in loc5, loc5
    assert "①重要履历" in loc5, loc5
    assert "主要技术能力" in loc5, loc5
    assert "相当于国内职务情况" not in loc5
    assert "回国(来华)前职务" not in loc5
    wrong = [{
        "find": "副教授\n相当于国内职务情况",
        "replace": "副教授\n相当于国内职务情况",
        "clause": "回国前职务中文修改为首席研究员",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }]
    fixed, issues = retarget_pre_return_title_edits(wrong, app)
    assert len(fixed) == 1
    assert "回国(来华)前职务" in fixed[0]["find"], fixed[0]
    assert "首席研究员" in fixed[0]["replace"], fixed[0]
    assert "相当于国内职务情况" not in fixed[0]["find"]
    assert "研究助理" not in fixed[0]["find"]
    assert any("回国前职务定位" in x for x in issues)
    print("pre-return locates title field ok", fixed[0]["find"][:40])

    op_block = (
        "2. 【回国前职务中文】\n"
        "   修改前：①重要履历\n申报人博士毕业于意大利马尔凯理工大学。现任马尔凯理工大学研究助理。\n"
        "   修改后：①重要履历\n申报人博士毕业于意大利马尔凯理工大学。现任马尔凯理工大学首席研究员。"
    )
    assert "研究助理" in change_needle(op_block)
    loc, _ = locate_anchor(app, "", opinion=op_block)
    assert "回国(来华)前职务" in loc, loc
    assert "副教授" in loc, loc
    assert "研究助理" not in loc, loc
    resume_head, _ = locate_resume_sentence(app, "研究助理")
    assert resume_head and "研究助理" in resume_head
    smashed = [{
        "find": "现任马尔凯理工大学研究助理。",
        "replace": "现任马尔凯理工大学首席研究员。",
        "clause": "回国前职务中文修改为首席研究员",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }]
    fixed2, _ = retarget_pre_return_title_edits(smashed, app)
    assert len(fixed2) == 1
    assert "回国(来华)前职务" in fixed2[0]["find"], fixed2[0]
    assert "首席研究员" in fixed2[0]["replace"], fixed2[0]
    assert "现任马尔凯理工大学" not in fixed2[0]["find"]
    already = [{
        "find": "回国(来华)前职务\nAssociate Professor\n副教授",
        "replace": "回国(来华)前职务\nAssociate Professor\n首席研究员",
        "clause": "回国前职务中文",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }]
    kept, _ = retarget_pre_return_title_edits(already, app)
    assert "回国(来华)前职务" in kept[0]["find"]
    assert "首席研究员" in kept[0]["replace"]
    print("pre-return stays on title field ok", fixed2[0]["find"][:40])

    two = (
        "回国(来华)前职务\nAssociate Professor\n副教授\n"
        "相当于国内职务情况\n技术总监\n"
        "所属技术领域\n研究助理\n"
        "①重要履历\n申报人博士毕业于伦敦大学学院。目前担任亚里士多德大学的副教授。\n"
        "②主要专业能力\n生物制造。\n"
        "三、工作经历\n"
        "①重要履历\n申报人博士毕业于意大利马尔凯理工大学。现任马尔凯理工大学研究助理。\n"
        "②主要技术能力\n建模能力。\n"
    )
    loc2, _ = locate_anchor(
        two, "",
        opinion="2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    )
    assert "回国(来华)前职务" in loc2, loc2
    assert "副教授" in loc2, loc2
    assert "研究助理" not in loc2, loc2
    assert "相当于国内职务情况" not in loc2
    loc_resume, _ = locate_anchor(
        two, "",
        opinion="5. 【申报人基本情况】\n   修改前：研究助理\n   修改后：首席研究员",
    )
    assert "马尔凯理工大学研究助理" in loc_resume, loc_resume
    assert "亚里士多德" not in loc_resume, loc_resume
    assert "①重要履历" in loc_resume, loc_resume
    fixed3, _ = retarget_pre_return_title_edits([{
        "find": "回国(来华)前职务\nAssociate Professor\n副教授",
        "replace": "回国(来华)前职务\nAssociate Professor\n首席研究员",
        "clause": "回国前职务中文",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }], two)
    assert "回国(来华)前职务" in fixed3[0]["find"], fixed3[0]
    assert "首席研究员" in fixed3[0]["replace"], fixed3[0]
    assert "副教授" not in fixed3[0]["replace"]
    print("pre-return two resume blocks still title-field ok", fixed3[0]["find"][:40])

    glued = [{
        "find": "回国(来华)前职务\nAssociate Professor\n副教授",
        "replace": "回国(来华)前职务\nAssociate Professor\n首席研究员",
        "clause": "回国前职务中文修改为首席研究员",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }]
    fixed4, _ = retarget_pre_return_title_edits(glued, two)
    assert "首席研究员" in fixed4[0]["replace"], fixed4[0]
    assert "回国前职务中文修改为" not in fixed4[0]["replace"]
    print("pre-return clause not glued into replace ok")


def test_year_template_before_after_fills_like_s2():
    from app.manual_fill import fill_explicit_before_after_edits, explicit_before_after_edit
    from app.edit_validate import filter_heading_only_edits, collapse_duplicate_find_edits

    app = (
        "申  报  书\n(青年人才)\n"
        "回国(来华)前职务\nResearch Fellow\n研究助理\n"
        "相当于国内职务情况\n副教授\n"
        "申报人代表性奖项头衔\n青年人才\n"
        "①重要履历\n申报人博士毕业于意大利马尔凯理工大学信息工程专业，拥有多国跨界产学研经验。"
        "现任马尔凯理工大学研究助理。申报人积极拥抱前沿信息技术。\n"
        "②主要技术能力\n申报人具备扎实的模型预测控制与系统建模能力。\n"
        "③标志性成果\n申报人完成多项智能控制框架开发。\n"
        "博士后研究员Post-Doctoral Research Fellow\n"
    )
    clauses = [
        {
            "cid": "S1", "section": "基本信息",
            "clause": "1. 【申报类型】",
            "opinion": "1. 【申报类型】\n   修改前：青年人才\n   修改后：创新人才",
        },
        {
            "cid": "S2", "section": "基本信息",
            "clause": "2. 【回国前职务中文】",
            "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
        },
        {
            "cid": "S3", "section": "基本信息",
            "clause": "3. 【回国前职务英文】",
            "opinion": "3. 【回国前职务英文】\n   修改前：Research Fellow\n   修改后：Chief Researcher",
        },
        {
            "cid": "S4", "section": "基本信息",
            "clause": "4. 【回国前职务】",
            "opinion": "4. 【回国前职务】\n   修改前：研究助理\n   修改后：首席研究员",
        },
        {
            "cid": "S5", "section": "基本信息",
            "clause": "5. 【申报人基本情况】",
            "opinion": (
                "5. 【申报人基本情况】\n"
                "   修改前：①重要履历\n申报人博士毕业于意大利马尔凯理工大学信息工程专业，拥有多国跨界产学研经验。"
                "现任马尔凯理工大学研究助理。申报人积极拥抱前沿信息技术。\n"
                "②主要技术能力\n申报人具备扎实的模型预测控制与系统建模能力。\n"
                "③标志性成果\n申报人完成多项智能控制框架开发。\n"
                "   修改后：①重要履历\n申报人博士毕业于意大利马尔凯理工大学信息工程专业，拥有多国跨界产学研经验。"
                "现任马尔凯理工大学首席研究员。申报人积极拥抱前沿信息技术。\n"
                "②主要技术能力\n申报人具备扎实的模型预测控制与系统建模能力。\n"
                "③标志性成果\n申报人完成多项智能控制框架开发。"
            ),
        },
    ]
    s2 = explicit_before_after_edit(clauses[1], app)
    assert s2, "S2 should locate 回国(来华)前职务栏"
    assert "研究助理" in s2["find"]
    assert "首席研究员" in s2["replace"]
    assert "回国(来华)前职务" in s2["find"]
    assert "现任马尔凯理工大学" not in s2["find"]
    s5 = explicit_before_after_edit(clauses[4], app)
    assert s5 and "现任马尔凯理工大学" in s5["find"], s5
    assert "①重要履历" in s5["find"] and "②主要技术能力" in s5["find"] and "③标志性成果" in s5["find"], s5["find"]
    assert "回国(来华)前职务" not in s5["find"]
    assert "现任马尔凯理工大学首席研究员" in s5["replace"]
    assert "现任马尔凯理工大学研究助理" not in s5["replace"]

    heading_s1 = {
        "find": "一、申报类型", "replace": "（一）申报类型",
        "clauseId": "S1", "clause": "1. 【申报类型】",
        "opinion": clauses[0]["opinion"],
    }
    heading_s3 = {
        "find": "三、回国前职务英文", "replace": "（三）回国前职务英文",
        "clauseId": "S3", "clause": "3. 【回国前职务英文】",
        "opinion": clauses[2]["opinion"],
    }
    kept, issues = filter_heading_only_edits(
        [heading_s1, heading_s3], clauses, app,
    )
    assert len(kept) == 2, (kept, issues)
    by_id = {str(e.get("clauseId")): e for e in kept}
    assert "创新人才" in by_id["S1"]["replace"], by_id["S1"]
    assert "青年人才" in by_id["S1"]["find"], by_id["S1"]
    assert "Chief Researcher" in by_id["S3"]["replace"], by_id["S3"]
    assert "Post-Doctoral" not in by_id["S3"]["find"]
    assert any("重定位" in x for x in issues)

    edits, leftovers, n = fill_explicit_before_after_edits(
        clauses,
        [s2],
        ["【Gemini·基本信息】【意见未覆盖】S4 回国前职务",
         "【Gemini·基本信息】【意见未覆盖】S5 申报人基本情况",
         "【仅改小标题】第 1 条只改了章节标题格式，未按意见改写正文，已剔除"],
        app,
    )
    ids = {str(e.get("clauseId")): e for e in edits}
    assert n >= 3, (n, ids.keys())
    assert "S4" in ids and "首席研究员" in ids["S4"]["replace"]
    assert "S5" in ids and "首席研究员" in ids["S5"]["replace"]
    assert "研究助理" in ids["S4"]["find"]
    assert "研究助理" in ids["S5"]["find"]
    assert ids["S4"].get("manualFill") is not True
    assert ids["S5"].get("manualFill") is not True
    assert "S1" in ids and "创新人才" in ids["S1"]["replace"]
    assert not any("意见未覆盖" in x for x in leftovers)
    assert not any("仅改小标题" in x and "已剔除" in x for x in leftovers)

    collapsed, _ = collapse_duplicate_find_edits(edits)
    cids = [str(e.get("clauseId")) for e in collapsed]
    s2s4 = [c for c in cids if c in ("S2", "S4")]
    assert len(s2s4) == 1, cids
    assert "S5" in cids, cids
    s5e = next(e for e in collapsed if str(e.get("clauseId")) == "S5")
    pre = next(e for e in collapsed if str(e.get("clauseId")) in ("S2", "S4"))
    assert "现任马尔凯理工大学" in s5e["find"]
    assert "①重要履历" in s5e["find"] and "③标志性成果" in s5e["find"]
    assert "回国(来华)前职务" in pre["find"]
    print("year-template before-after fills like s2 ok", n, cids)


def test_profile_block_keeps_full_before():
    from app.manual_fill import explicit_before_after_edit, expand_profile_block_edits
    before = (
        "①重要履历\n"
        "申报人博士毕业于意大利马尔凯理工大学信息工程专业，拥有多国跨界产学研经验。"
        "现任马尔凯理工大学研究助理。申报人积极拥抱前沿信息技术，长期致力于将先进控制理论"
        "与现代软件工程、人工智能技术深度融合。\n"
        "②主要技术能力\n"
        "申报人具备扎实的模型预测控制与系统建模能力，并精通人工智能与大数据分析技术。"
        "在算法开发方面，熟练掌握基于支持向量机、卷积神经网络及模仿学习的数据驱动预测算法。\n"
        "③标志性成果\n"
        "申报人完成多项智能控制框架开发，开发出适用于多旋翼无人机、水下航行器及混合动力系统的"
        "先进控制与诊断方法，解决非线性系统建模难、实时性要求高等关键技术难题。"
        "相关成果已广泛应用于智能交通、可再生能源与辅助机器人领域。"
    )
    after = before.replace("现任马尔凯理工大学研究助理。", "现任马尔凯理工大学首席研究员。")
    app = "申报人基本情况（500字以内）\n" + before + "\n引进企业基本情况\n某公司\n"
    clause = {
        "cid": "S5", "section": "基本信息",
        "clause": "5. 【申报人基本情况】",
        "opinion": "5. 【申报人基本情况】\n   修改前：" + before + "\n   修改后：" + after,
    }
    item = explicit_before_after_edit(clause, app)
    assert item, item
    assert item["find"].startswith("①重要履历"), item["find"][:20]
    assert "②主要技术能力" in item["find"] and "③标志性成果" in item["find"]
    assert "现任马尔凯理工大学研究助理" in item["find"]
    assert "现任马尔凯理工大学首席研究员" in item["replace"]
    assert "现任马尔凯理工大学研究助理" not in item["replace"]
    assert "支持向量机" in item["find"] and "智能交通" in item["find"]
    short = [{
        "find": "现任马尔凯理工大学研究助理。",
        "replace": "现任马尔凯理工大学首席研究员。",
        "clauseId": "S5",
        "clause": "5. 【申报人基本情况】",
        "opinion": clause["opinion"],
    }]
    expanded, notes = expand_profile_block_edits(short, app)
    assert len(expanded) == 1
    assert "②主要技术能力" in expanded[0]["find"]
    assert "现任马尔凯理工大学首席研究员" in expanded[0]["replace"]
    assert any("基本情况定位" in x for x in notes)
    print("profile block keeps full before ok", len(item["find"]))


def test_collapse_by_located_find_not_clause():
    title_find = "回国(来华)前职务\nResearch Fellow\n研究助理"
    resume_find = "现任马尔凯理工大学研究助理。"
    s2 = {
        "find": title_find, "replace": title_find.replace("研究助理", "首席研究员"),
        "clauseId": "S2", "clause": "2. 【回国前职务中文】",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }
    s4 = {
        "find": title_find, "replace": title_find.replace("研究助理", "首席研究员"),
        "clauseId": "S4", "clause": "4. 【回国前职务】",
        "opinion": "4. 【回国前职务】\n   修改前：研究助理\n   修改后：首席研究员",
    }
    s5 = {
        "find": resume_find, "replace": "现任马尔凯理工大学首席研究员。",
        "clauseId": "S5", "clause": "5. 【申报人基本情况】",
        "opinion": "5. 【申报人基本情况】\n   修改前：研究助理\n   修改后：首席研究员",
    }
    same_find_diff_clause = {
        "find": resume_find, "replace": "现任马尔凯理工大学首席研究员。",
        "clauseId": "S2b", "clause": "2. 【回国前职务中文】",
        "opinion": "2. 【回国前职务中文】\n   修改前：研究助理\n   修改后：首席研究员",
    }
    out, _ = collapse_duplicate_find_edits([s2, s4, s5])
    cids = [str(e.get("clauseId")) for e in out]
    assert len(out) == 2, cids
    assert "S5" in cids
    assert len([c for c in cids if c in ("S2", "S4")]) == 1
    kept, _ = collapse_duplicate_find_edits([s5, same_find_diff_clause])
    assert len(kept) == 2, [e.get("clauseId") for e in kept]
    copies = [dict(s5, clauseId="S3", clause="3. 叙述混乱", opinion="3. 叙述混乱。技术创业家") for _ in range(4)]
    copies[2]["replace"] = copies[2]["replace"].replace("首席研究员", "Chief Researcher")
    out3, issues3 = collapse_duplicate_find_edits(copies)
    assert len(out3) == 1, [e.get("clauseId") for e in out3]
    assert any("重复锚点" in x for x in issues3)
    decl = [
        {"find": "①职务职责：仪表工程师\n②贡献：攻克高温工况。", "replace": "申报人", "clauseId": "S16", "clause": "16. （申报人）", "opinion": "16. （申报人）"},
        {"find": "①职务职责：仪表工程师\n②贡献：攻克高温工况。", "replace": "申报人", "clauseId": "S19", "clause": "19. （申报人）", "opinion": "19. （申报人）"},
        {"find": "①职务职责：仪表工程师\n②贡献：攻克高温工况。", "replace": "申报人", "clauseId": "S20", "clause": "20. （申报人）", "opinion": "20. （申报人）"},
    ]
    out4, _ = collapse_duplicate_find_edits(decl)
    assert len(out4) == 1, [e.get("clauseId") for e in out4]
    print("collapse by located find not clause ok", cids)


def test_grounded_keeps_gemini_frontier_rewrite():
    from app.manual_fill import realize_rewrite_question_edits
    app = "所属前沿领域\n脑科学\n光学仪器"
    e = {
        "find": "脑科学",
        "replace": "智能光电",
        "opinion": "依托企业是光学仪器方向，脑科学合适吗？",
        "clauseId": "S1",
        "clause": "1. 脑科学合适吗",
    }
    clauses = [{"cid": "S1", "opinion": "1. （依托企业是光学仪器方向，脑科学合适吗？）\n标注原文：脑科学"}]
    kept, issues = filter_heading_only_edits([e], clauses)
    assert len(kept) == 1, (kept, issues)
    assert kept[0].get("manualFill") is not True
    assert kept[0]["replace"] == "智能光电"
    realized, _ = realize_rewrite_question_edits(kept, clauses, app)
    out, g_issues = sanitize_grounded_edits(realized, app)
    assert len(out) == 1, (out, g_issues)
    assert out[0].get("manualFill") is not True
    assert "智能光电" in out[0]["replace"]
    assert not any("无依据改写" in x for x in g_issues)
    print("grounded keeps gemini frontier rewrite ok")


def test_frontier_survives_sanitize_drop_and_restore():
    from app.edit_validate import drop_noop_edits, validate_structured_edits, sanitize_identity_edits
    from app.manual_fill import realize_rewrite_question_edits, promote_unknown_to_manual_edits
    app = (
        "所属前沿领域\n脑科学\n"
        "申报人所属技术领域\n生物医药产业 - 生物医学工程\n"
        "光学仪器"
    )
    clauses = [
        {"cid": "S1", "opinion": "1. （依托企业是光学仪器方向，脑科学合适吗？）\n标注原文：脑科学",
         "clause": "核实脑科学研究方向是否与依托企业光学仪器方向匹配"},
        {"cid": "S2", "opinion": "2. （结合技术专长，填写生物医药显然不妥当）\n标注原文：生物医药产业 - 生物医学工程",
         "clause": "产业领域填写生物医药不妥"},
    ]
    heading_only = [
        {"find": "所属前沿领域", "replace": "所属前沿领域", "clauseId": "S1",
         "opinion": clauses[0]["opinion"], "clause": clauses[0]["clause"]},
        {"find": "申报人所属技术领域", "replace": "申报人所属技术领域", "clauseId": "S2",
         "opinion": clauses[1]["opinion"], "clause": clauses[1]["clause"]},
    ]
    realized, _ = realize_rewrite_question_edits(heading_only, clauses, app)
    out, g_issues = sanitize_grounded_edits(realized, app, "", clauses)
    out, _ = drop_noop_edits(out, clauses)
    if not any(str(e.get("clauseId")) == "S1" for e in out):
        out, _ = realize_rewrite_question_edits(out, clauses, app)
    by = {str(e.get("clauseId")): e for e in out}
    assert "S1" in by, (by.keys(), g_issues)
    assert "脑科学" in by["S1"]["find"]
    assert "脑科学" not in by["S1"]["replace"]
    assert "所属前沿领域" in by["S1"]["replace"]
    assert "脑科学合适吗" in str(by["S1"].get("clause") or "") or "脑科学" in str(by["S1"].get("clause") or "")
    print("frontier survives sanitize drop and restore ok")

    classified_only = [
        {"find": "所属前沿领域", "replace": "所属前沿领域", "clauseId": "S1",
         "clause": clauses[0]["clause"]},
        {"find": "申报人所属技术领域", "replace": "申报人所属技术领域", "clauseId": "S2",
         "clause": clauses[1]["clause"]},
    ]
    leftovers = [
        "【仅改小标题·转人工】第 1 条只改了标题，领域/职责不匹配类已留在计划表供人工改写",
        "【无依据改写】第 1 条清洗后与原文无实质差异，已跳过",
        "【仅改小标题·转人工】第 2 条只改了标题，领域/职责不匹配类已留在计划表供人工改写",
        "【无依据改写】第 2 条清洗后与原文无实质差异，已跳过",
    ]
    edits, _ = validate_structured_edits(classified_only, clauses, app)
    edits, _ = sanitize_grounded_edits(edits, app, "", clauses)
    edits, _ = drop_noop_edits(edits, clauses)
    edits, _ = realize_rewrite_question_edits(edits, clauses, app)
    edits, leftovers, _ = promote_unknown_to_manual_edits(clauses, edits, leftovers, app)
    edits, _ = sanitize_identity_edits(edits, app)
    edits = relabel_edit_clauses(edits, clauses)
    edits, _ = realize_rewrite_question_edits(edits, clauses, app)
    by = {str(e.get("clauseId")): e for e in edits}
    assert "S1" in by, by.keys()
    assert "S2" in by, by.keys()
    assert by["S1"].get("manualFill") is not True
    assert "脑科学" in by["S1"]["find"]
    assert "脑科学" not in by["S1"]["replace"]
    assert str(by["S1"].get("opinionGemini") or "").strip()
    assert "脑科学合适吗" in str(by["S1"].get("clause") or "")
    print("frontier survives full plan tail ok")


def test_expand_job_duty_and_contrib():
    from app.manual_fill import (
        expand_job_duty_contrib_edits, collapse_linked_duty_edits,
        locate_job_duty_block, is_duty_mismatch_opinion,
    )
    app = (
        "研究工程师 /Research Engineer\n"
        "研究工程师\n"
        "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
        "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
        "在保证信号高保真度的前提下，系统功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
        "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。\n"
        "3\n"
        "2014.09.09-2016.04.28\n"
        "博士后研究员/Postdoctoral Research Fellow\n"
        "博士后研究员\n"
        "①职务职责：担任博士后研究员，主导了弥散光学成像系统的性能表征与系统优化攻关。\n"
        "②贡献：针对硬件模块的精密调控需求，开发了基于自适应滤波与微弱信号提取的高精度光学探测算法，"
        "将系统在复杂生物样本探测中的信噪比提升了25dB以上。通过对多通道光学系统的深度集成，实现了等效噪声功率低至10−15W/的极高灵敏度。"
        "在功能性脑部探测系统的实验验证中，该算法使血氧动力学信号的提取精度提升了40%。\n"
        "4\n"
        "2016.05.17-2017.05.12\n"
        "创业者伊始/Entrepreneur First\n"
        "①职务职责：担任首席运营官，专注于深层技术从实验室向产业端的转化。\n"
        "②贡献：针对早期技术方案在商业化初期的工程实现难题，将复杂算法在极端环境下的鲁棒性提升了 60%。\n"
    )
    assert is_duty_mismatch_opinion("这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？")
    block, _ = locate_job_duty_block(app, "远程病人监护系统（RPMS）")
    assert "①职务职责" in block and "②贡献" in block
    assert "无线传输系统" in block
    assert "博士后研究员" not in block
    assert "创业者伊始" not in block

    s7 = {
        "find": (
            "①职务职责：作为研究工程师，主导了面向产前护理的远程病人监护系统（RPMS）的研发与系统集成。\n"
            "②贡献：研发了一套面向医疗监护的低功耗无线传输系统，解决了多源生理参数在远程传输中的失真问题。"
            "在保证信号高保真度的前提下，系统功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
            "该架构成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。"
        ),
        "replace": (
            "①职务职责：申报人担任研究工程师，负责产前生理监护机电设备的硬件架构开发与传感器集成。\n"
            "②贡献：研发了一套面向医疗监护的低功耗光电传感采集模块，解决了多源生理参数在信号采集中的失真问题。"
            "在保证信号高保真度的前提下，仪器功耗降低了35%，使终端设备在连续监测模式下的续航时间提升了120小时以上。"
            "该传感模块成功解决了远程诊断中的数据断续与延迟抖动，确保了生理参数在复杂网络环境下的实时在线率达 99.9%。"
        ),
        "clauseId": "S7",
        "opinion": "7. （这段表述有疑问，申报人学的是机电一体化、光学生物成像，怎么会去做系统研发？！！！）",
        "clause": "7. 怎么会去做系统研发",
    }
    s8 = {
        "find": (
            "①职务职责：担任博士后研究员，主导了弥散光学成像系统的性能表征与系统优化攻关。\n"
            "②贡献：针对硬件模块的精密调控需求，开发了基于自适应滤波与微弱信号提取的高精度光学探测算法，"
            "将系统在复杂生物样本探测中的信噪比提升了25dB以上。通过对多通道光学系统的深度集成，实现了等效噪声功率低至10−15W/的极高灵敏度。"
            "在功能性脑部探测系统的实验验证中，该算法使血氧动力学信号的提取精度提升了40%。"
        ),
        "replace": (
            "①职务职责：担任博士后研究员，主导了弥散光学成像系统的光学性能表征与光机探头设计攻关。\n"
            "②贡献：针对硬件模块的精密调控需求，开发了基于自适应滤波与微弱信号提取的高精度光学探测与光机调控，"
            "将仪器在复杂生物样本探测中的信噪比提升了25dB以上。通过对多通道光学仪器的深度集成，实现了等效噪声功率低至10−15W/的极高灵敏度。"
            "在功能性脑部探测系统的实验验证中，该方案使血氧动力学信号的提取精度提升了40%。"
        ),
        "clauseId": "S8",
        "opinion": "8. （这段经历这是，出现了系统优化、算法这样的表述，跟申报人专业方向不符，是专业写的不对？还是这里表述有问题）",
        "clause": "8. 专业方向不符",
    }
    s10 = {
        "find": "②贡献：针对早期技术方案在商业化初期的工程实现难题，将复杂算法在极端环境下的鲁棒性提升了 60%。",
        "replace": "②贡献：针对早期技术方案在商业化初期的工程实现难题，将复杂算法在极端环境下的抗干扰稳定性提升了 60%。",
        "clauseId": "S10",
        "opinion": "10. 鲁棒性（鲁棒性是啥？）",
        "clause": "10. 鲁棒性",
    }
    s11 = {
        "find": "①职务职责：担任首席运营官，专注于深层技术从实验室向产业端的转化。",
        "replace": "①职务职责：担任首席运营官，负责深层技术从实验室向产业端的转化与商业化。",
        "clauseId": "S11",
        "opinion": "11. 把「专注于」改成「负责」，并补上商业化。",
        "clause": "11. 职务表述改为负责",
    }
    out, notes = expand_job_duty_contrib_edits([s7, s8, s10, s11], app)
    by = {str(e.get("clauseId")): e for e in out}
    assert any("职责贡献同改" in x for x in notes)
    assert "②贡献" in by["S7"]["find"] and "无线传输系统" in by["S7"]["find"]
    assert "无线传输系统" not in by["S7"]["replace"]
    assert "光电传感" in by["S7"]["replace"]
    assert "仪器功耗" in by["S7"]["replace"]
    assert "延迟抖动" not in by["S7"]["replace"]
    assert "复杂网络" not in by["S7"]["replace"]
    assert "在线率" not in by["S7"]["replace"]
    assert "②贡献" in by["S8"]["find"]
    assert "探测算法" not in by["S8"]["replace"]
    assert "该算法" not in by["S8"]["replace"]
    assert "①职务职责" in by["S10"]["find"] and "②贡献" in by["S10"]["find"]
    assert "抗干扰稳定性" in by["S10"]["replace"]
    assert "鲁棒性" not in by["S10"]["replace"].split("②贡献", 1)[-1]
    s10_d = by["S10"]["replace"].split("②贡献", 1)[0]
    assert "首席运营官" in s10_d
    assert "②贡献" in by["S11"]["find"]
    assert "负责深层技术" in by["S11"]["replace"]
    assert "鲁棒性提升了 60%" in by["S11"]["find"]
    print("expand job duty and contrib ok")
    collapsed, cnotes = collapse_linked_duty_edits(out, app)
    by2 = {str(e.get("clauseId")): e for e in collapsed}
    assert "S7" in by2 and "S8" in by2 and "S10" in by2 and "S11" in by2
    assert "光电传感" in by2["S7"]["replace"]
    print("collapse leaves distinct jobs ok")


def test_resume_not_classified_as_work():
    op = (
        "①重要履历\n申报人曾于新加坡国立大学从事博士后研究。现任INK AI有限公司CPO。\n"
        "（叙述混乱。直接写博士毕业于新加坡国立大学。）"
    )
    sec = remap_qm_section("工作", "重要履历叙述混乱", op)
    assert sec == "基本信息", sec
    print("resume not classified as work ok")


if __name__ == "__main__":
    test_feedback44_45_46_grounding()
    test_word_point_comment_anchors()
    test_split_wecom_screenshot_ocr()
    test_question_unit_and_remap()
    test_company_sanitize_and_support_span()
    test_project_row_count()
    test_short_comment_expands_to_paragraph()
    test_locate_conversion_not_tech_field()
    test_keep_corresponding_author_on_same_paper()
    test_editorial_board_is_stable()
    test_split_multi_person_summary_by_id()
    test_feedback43_project_proof_kinds()
    test_project_paper_opinion_split()
    test_year_template_header_not_identity_edit()
    test_pre_return_title_not_domestic_equiv()
    test_pre_return_title_keeps_document_line_order()
    test_feedback47_no_split_summary_counts()
    test_feedback47_split_handwritten_paragraphs()
    test_feedback48_drop_heading_only()
    test_heading_only_rewrite_question_keeps_gemini()
    test_feedback49_clause_order_and_label()
    test_feedback50_intro_fans_out_projects()
    test_feedback51_work_plan_merged_limit()
    test_feedback52_collapse_same_find()
    test_feedback53_connect_retryable()
    test_year_template_before_not_split()
    test_question_rewrite_kept()
    test_title_conflict_keep_both()
    test_pre_return_uses_resume_when_before_there()
    test_year_template_before_after_fills_like_s2()
    test_profile_block_keeps_full_before()
    test_collapse_by_located_find_not_clause()
    test_resume_not_classified_as_work()
    test_grounded_keeps_gemini_frontier_rewrite()
    test_frontier_survives_sanitize_drop_and_restore()
    test_expand_job_duty_and_contrib()
    print("ALL OK")
