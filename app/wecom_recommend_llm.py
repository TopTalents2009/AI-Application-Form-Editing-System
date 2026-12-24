"""推荐确认：Gemini 判断「是否在问老师推人」以及老师对多张卡的态度。本模块温度固定 0.1。"""
from __future__ import annotations

import json

from .config import LLM_RETRIES, LLM_TIMEOUT_CLASSIFY, resolve_gemini
from .llm import LlmError, chat, extract_json_lenient

RECOMMEND_TEMPERATURE = 0.1
RECOMMEND_THINKING = "low"
RECOMMEND_RETRIES = max(2, int(LLM_RETRIES or 4))

_OFFER_PROMPT = """你在看企业微信里「我方顾问」和「老师」的对话。任务：判断窗口里最后一条我方消息，是不是在请老师拍板要不要推某个人才。

只输出 JSON：
{"isOffer":true或false,"talentId":"4到6位编号或空","company":"公司名或空","region":"区域或空","plan":"计划层次或空","reason":"一两句"}

话术不固定：不要只认「合适吗 / 锁定 / 确认」这些词。意思是把某个人交给老师决定推不推、报不报、锁不锁，才是 true。

- isOffer=true：在问老师要不要这个人、合不合适、锁不锁定、能不能报。
- isOffer=false：闲聊、改申报书、传修改意见、请查收、只发推荐报告/清单、问意向协议/承诺书/汇总表、问这些ID是不是某张表里的人、已提交、问要不要在平台上操作、与「要不要这个人」无关。
- 编号必须是聊天原文或文件名里出现的人才号。手机号、日期、年份、表名里的 1231 这种不要当 talentId。没有就空字符串，不要编。
- company 只填承接/申报企业。现任某某大学、毕业院校不要填进来。
"""

_STANCE_PROMPT = """你在看老师对「我方推荐的人才卡」的回复。一张卡 = 一个编号 + 一家公司。

先读「上文」（老师这句话之前的对话），再读老师这句话。必须分两步想，不要只看老师这句孤零零像不像肯定：

第一步：这句话对「要不要这个人」是什么态度——肯定 / 否定 / 暂缓 / 看不出。
第二步：如果像肯定，结合上文判断老师到底在应和什么。肯定的对象必须是「采纳我方推荐的这个人」。老师也可能在应和别的事：收到文件、答应看材料、同意稍等/核对、回答别人问的进度或指标、应和上一句无关推荐的话。

只输出 JSON：
{"items":[{"cardId":"卡id","stance":"accept或reject或hold或unclear","evidence":"原话依据"}]}

话术不固定，不要靠关键词表，有错别字也按意思猜。下面只说明要判断什么，不是穷尽：

- accept：老师在拍板要这个人（收下、锁定、放哪家企业、开始做这个人的材料、确认了要启动申报、企业可以承接并推进）。错别字按意思猜（把「要了」写成「药了」这类，只要是在说要这个人）。老师先说确认启动、下一句才报「编号是 XXXX」，结合上文应 accept 这个号。
- reject：明确不要这个人、换人、换公司、不申报。
- hold：还没拍板，以后再说。不是「流程中在等平台反馈」。
- unclear：看不出对这个人的去留。包括：只报编号没有表态、只是让对方把简历/名单拿来看一看、催进度、纯签收、履历介绍、让把材料上传平台、工作通知点名跟进、肯定的是别的事情。工作经历里的年份不是人才编号。

硬性：
- 只判断下面列出的卡，不要扩到其它人。
- 语气肯定不等于 accept。好的/是/可以 要看上文问的是不是「要不要这个人」。
- 没有拍板、只是过目/看材料，不能 accept。
- 老师这句没点这张卡的编号时，不要因为「确认了 / 启动申报」就把旁边另一张待确认卡判 accept 或 hold；stance 只能 unclear。
- 「流程中只有某人、在等平台反馈」是进度，stance 只能 unclear，不能 hold。
- 「安排人上传到平台 / 申请人是…专家」不是 accept。
- 工作通知、【通知】【说明】里点名跟进材料，不是当场拍板，stance 只能 unclear。
- 上文问「要不要在平台上操作」，老师回「暂时不需要」，stance 只能 unclear，不是 reject。
- evidence 必须能看出「针对这个人的去留」；只重复编号、没有表态，stance 只能 unclear。
- 「放在某公司 / 某公司不变」是指定企业并要人，不是拒绝。职务层级「不行」不是不要这个人。
"""

_ID_PROMPT = """根据编号出现的那句聊天，判断这个数字是不是在指某个人才的编号。

不是人才编号：引用次数、论文篇数、字数、金额、年份、网址参数、纯计量。
是人才编号：在点某个人（句首号、ID、文件名号、老师确认这个人）。

只输出 JSON：
{"items":[{"id":"编号","isTalentId":true或false}]}

只判断列出的编号。看不出就 isTalentId=false。不要编。
"""


_AFFIRM_PROMPT = """老师这句话看起来像肯定语气。你必须结合上文，判断老师肯定的对象，是不是「要不要采纳我方推荐的这些人」。

话术不固定。肯定可能对着完全不同的事：答应看材料、确认收到文件、同意稍等或核对、回答别人问的进度/指标/改哪一段、应和上一句无关推荐的话。只报了号、或只是让人把简历拿来看，也不是在拍板要人。

只输出 JSON：
{"items":[{"cardId":"卡id","aboutRecommend":true或false,"evidence":"依据"}]}

- aboutRecommend=true：老师是在拍板要不要这个人（收下、锁定、放哪家、做这个人的材料、确认启动这个人的申报）。
- aboutRecommend=false：肯定的是别的事，或还没拍板。包括：同意上传材料、流程还在等平台、工作通知、只介绍履历、没点这个编号的「确认了」。
- 只判断列出的卡。
"""


def resolve_recommend_llm() -> dict:
    """本模块强制流式、temperature=0.1、thinking=low；超时与重试走 chat()。"""
    prof = dict(resolve_gemini())
    prof["label"] = "推荐确认"
    prof["stream"] = True
    prof["enableThinking"] = True
    prof["reasoningEffort"] = RECOMMEND_THINKING
    prof["temperature"] = RECOMMEND_TEMPERATURE
    try:
        timeout = int(prof.get("timeoutSec") or 90)
    except (TypeError, ValueError):
        timeout = 90
    prof["timeoutSec"] = max(15, min(timeout, int(LLM_TIMEOUT_CLASSIFY or 180)))
    return prof


async def _recommend_chat(content: str) -> str:
    """流式读完再拼 JSON。超时、连接超时、429/读失败会按 RECOMMEND_RETRIES 重试。"""
    prof = resolve_recommend_llm()
    resp = await chat(
        [{"role": "user", "content": content}],
        json_mode=True,
        timeout_s=float(prof.get("timeoutSec") or 90),
        profile=prof,
        retries=RECOMMEND_RETRIES,
        apply_profile_timeout=False,
    )
    return resp.get("content") or ""


def parse_offer_json(text: str) -> dict:
    data = extract_json_lenient(text)
    if not isinstance(data, dict):
        raise ValueError("询问判定无法解析")
    tid = str(data.get("talentId") or data.get("talent_id") or "").strip()
    return {
        "is_offer": bool(data.get("isOffer") or data.get("is_offer")),
        "talent_id": tid,
        "company": str(data.get("company") or "").strip()[:40],
        "region": str(data.get("region") or "").strip()[:16],
        "plan": str(data.get("plan") or "").strip()[:16],
        "reason": str(data.get("reason") or "").strip()[:200],
        "source": "gemini",
    }


def parse_stance_json(text: str, cards: list) -> list:
    data = extract_json_lenient(text)
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("items") if isinstance(data.get("items"), list) else []
        if not rows and data.get("cardId"):
            rows = [data]
    else:
        raise ValueError("态度判定无法解析")
    allowed = {"accept", "reject", "hold", "unclear"}
    known = {str(c.get("id") or "") for c in (cards or []) if isinstance(c, dict)}
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cardId") or row.get("card_id") or "").strip()
        st = str(row.get("stance") or "").strip().lower()
        if st in ("接受", "同意", "锁定", "肯定", "要"):
            st = "accept"
        elif st in ("否定", "拒绝", "换", "不行"):
            st = "reject"
        elif st in ("暂缓", "再看看"):
            st = "hold"
        elif st in ("无法判断", "不确定"):
            st = "unclear"
        if st not in allowed:
            st = "unclear"
        if known and cid not in known and len(known) != 1:
            continue
        if not cid and len(cards) == 1:
            cid = str(cards[0].get("id") or "")
        out.append({
            "card_id": cid,
            "stance": st,
            "evidence": str(row.get("evidence") or "")[:200],
        })
    return out


def _card_line(card: dict) -> str:
    c = card if isinstance(card, dict) else {}
    return (
        "cardId=" + str(c.get("id") or "")
        + " 编号=" + str(c.get("talent_id") or "")
        + " 公司=" + str(c.get("company") or "")
        + " 区域=" + str(c.get("region") or "")
        + " 计划=" + str(c.get("plan") or "")
        + " 询问摘录=" + str(c.get("ask_text") or "")[:120]
    )


def parse_talent_id_json(text: str, items: list) -> dict:
    data = extract_json_lenient(text)
    rows = []
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("items") if isinstance(data.get("items"), list) else []
        if not rows and ("isTalentId" in data or "is_talent_id" in data or "id" in data):
            rows = [data]
    known = {str(x.get("talent_id") or "") for x in (items or []) if isinstance(x, dict)}
    out = {k: False for k in known if k}
    for row in rows:
        if not isinstance(row, dict):
            continue
        tid = str(row.get("id") or row.get("talentId") or row.get("talent_id") or "").strip()
        if known and tid not in known:
            continue
        flag = row.get("isTalentId")
        if flag is None:
            flag = row.get("is_talent_id")
        if tid:
            out[tid] = bool(flag)
    return out


def _id_payload(items: list) -> str:
    lines = []
    for x in items or []:
        if not isinstance(x, dict):
            continue
        tid = str(x.get("talent_id") or "").strip()
        if not tid:
            continue
        src = str(x.get("src_blob") or "")[:800]
        ask = str(x.get("ask_blob") or "")[:800]
        lines.append("编号 " + tid + "\n上文：" + src + "\n本句：" + ask)
    return "\n\n".join(lines)


async def judge_talent_ids(items: list) -> dict:
    """每个候选号只答是/否。只给该号出现的那句 + 当前问句，不给整窗。失败当否。"""
    rows = [x for x in (items or []) if isinstance(x, dict) and str(x.get("talent_id") or "").strip()]
    if not rows:
        return {}
    content = _ID_PROMPT + "\n\n" + _id_payload(rows)
    try:
        return parse_talent_id_json(await _recommend_chat(content), rows)
    except (LlmError, ValueError, TypeError, json.JSONDecodeError):
        return {str(x.get("talent_id") or ""): False for x in rows}


async def judge_offer(window_text: str, window_msgs=None) -> dict:
    content = _OFFER_PROMPT + "\n\n窗口：\n" + str(window_text or "")[:6000]
    try:
        return parse_offer_json(await _recommend_chat(content))
    except (LlmError, ValueError, TypeError, json.JSONDecodeError) as e:
        raise ValueError("询问判定失败：" + str(e)[:160]) from e


def _stance_payload(cards: list, teacher_text: str, window_text: str = "") -> str:
    lines = [_card_line(c) for c in (cards or []) if isinstance(c, dict)]
    win = str(window_text or "").strip()
    block = "\n\n上文：\n" + win[:5000] if win else ""
    return (
        "\n\n推荐卡：\n"
        + "\n".join(lines)
        + block
        + "\n\n老师这句话：\n"
        + str(teacher_text or "")[:2000]
    )


async def judge_stances(cards: list, teacher_text: str, teacher_msg=None, window_text: str = "") -> list:
    content = _STANCE_PROMPT + _stance_payload(cards, teacher_text, window_text)
    try:
        return parse_stance_json(await _recommend_chat(content), cards)
    except (LlmError, ValueError, TypeError, json.JSONDecodeError) as e:
        raise ValueError("态度判定失败：" + str(e)[:160]) from e


def parse_affirm_json(text: str, cards: list) -> list:
    data = extract_json_lenient(text)
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("items") if isinstance(data.get("items"), list) else []
        if not rows and ("aboutRecommend" in data or "about_recommend" in data):
            rows = [data]
    else:
        raise ValueError("肯定对象无法解析")
    known = {str(c.get("id") or "") for c in (cards or []) if isinstance(c, dict)}
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("cardId") or row.get("card_id") or "").strip()
        if known and cid not in known and len(known) != 1:
            continue
        if not cid and len(cards) == 1:
            cid = str(cards[0].get("id") or "")
        flag = row.get("aboutRecommend")
        if flag is None:
            flag = row.get("about_recommend")
        out.append({
            "card_id": cid,
            "aboutRecommend": bool(flag),
            "evidence": str(row.get("evidence") or "")[:200],
        })
    return out


async def judge_affirm_target(cards: list, teacher_text: str, window_text: str = "") -> list:
    """肯定语气之后：老师到底在肯定的是不是我方推荐的这些人。"""
    content = _AFFIRM_PROMPT + _stance_payload(cards, teacher_text, window_text)
    try:
        return parse_affirm_json(await _recommend_chat(content), cards)
    except (LlmError, ValueError, TypeError, json.JSONDecodeError) as e:
        raise ValueError("肯定对象判定失败：" + str(e)[:160]) from e
