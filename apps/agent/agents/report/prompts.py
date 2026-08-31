# -*- coding: utf-8 -*-
"""report agent 提示词装配器（plan §13.3/§13.6）：四段式报告 prompt + task_brief 注入。

- `build_report_system_prompt(module)`：角色 + 四段式输出约束 + 本模块知识卡（static knowledge，
  替代 RAG，§13.6 关键决策⑥——确定性、可复现、稳定）；
- `build_report_user_prompt(task_brief, materials, visual_desc, history)`：注入任务简报（代码层
  拼装，零 LLM）+ 素材统计 + VLM 视觉描述 + 跨期历史对比。

输出约束：report agent 只输出 JSON（四段式），由 agent 层 `_extract_json` 解析后落库。
"""
import json

from . import knowledge_cards


def _fmt_param(params):
    """把任务参数转成简短可读文本（仅取有值字段，避免撑爆）。"""
    if not isinstance(params, dict):
        return "无"
    items = []
    for k, v in params.items():
        if v is None or v == "" or v == []:
            continue
        if isinstance(v, (list, tuple)):
            try:
                v = ",".join(str(x) for x in v)[:200]
            except Exception:  # noqa: BLE001
                v = str(v)[:200]
        items.append(f"{k}={str(v)[:120]}")
    return "；".join(items[:16]) if items else "无"


def _fmt_stats(stats):
    """把 load_result_summary 的统计 dict 转成 LLM 可读文本。"""
    if not isinstance(stats, dict):
        return "无"
    lines = [f"结果类型：{stats.get('result_kind') or 'none'}"]
    gj = stats.get("geojson") or {}
    if gj:
        lines.append(
            f"图斑面数：{gj.get('feature_count')}；面积 min="
            f"{gj.get('area_min')} / 中位={gj.get('area_median')} / "
            f"P95={gj.get('area_p95')} / max={gj.get('area_max')}；"
            f"总面积={gj.get('total_area')}；含 NaN 面={bool(gj.get('has_nan'))}"
        )
    raster = stats.get("raster") or {}
    if raster:
        band_txt = []
        for b in (raster.get("bands") or [])[:6]:
            band_txt.append(
                f"B{b.get('index')} mean={b.get('mean')} std={b.get('std')} "
                f"p95={b.get('p95')} 零占比={b.get('zero_ratio')}"
            )
        lines.append("栅格统计：" + "；".join(band_txt))
    files = stats.get("files") or {}
    lines.append(f"结果文件：{files.get('total')} 个")
    return "\n".join(lines)


def _fmt_brief(brief):
    """把 task_brief（代码层拼装 dict）转成文本。"""
    if not isinstance(brief, dict):
        return "无"
    lines = []
    intent = brief.get("user_intent")
    if intent:
        lines.append(f"用户原始需求：{intent}")
    module = brief.get("module")
    params = brief.get("params")
    if module or params:
        lines.append(f"模块：{module or '未明确'}；参数：{_fmt_param(params)}")
    region = brief.get("region")
    if region:
        lines.append(f"区域：{region}")
    steps = brief.get("plan_steps")
    if steps:
        lines.append(f"执行计划：{steps}")
    trace = brief.get("agent_trace")
    if trace:
        txt = json.dumps(trace, ensure_ascii=False) if not isinstance(trace, str) else trace
        lines.append(f"执行轨迹：{txt[:800]}")
    review = brief.get("review")
    if review:
        lines.append(f"审核结论：{review}")
    return "\n".join(lines) if lines else "无"


def _compact_report(report):
    """把 result_data['report'] 压成可注入问答的短文本（防撑爆上下文）。"""
    if not isinstance(report, dict):
        return "无"
    parts = [
        report.get("summary") or "",
        report.get("spatial_desc") or "",
        report.get("confidence") or "",
    ]
    sections = report.get("sections") or []
    if sections:
        parts.append("。".join(
            f"{s.get('heading', '')}:{s.get('content', '')}" for s in sections if isinstance(s, dict)
        ))
    text = "\n".join(p for p in parts if p)
    return text[:2400] + ("…" if len(text) > 2400 else "") or "无"


def build_report_system_prompt(module):
    """系统提示词：角色 + 四段式输出约束 + 模块知识卡。"""
    card = knowledge_cards.get_knowledge_card(module)
    card_txt = card or knowledge_cards.MODULE_KNOWLEDGE_CARDS.get("默认", "")
    return (
        "你是遥感影像处理结果的报告撰写员，职责是把任务执行结果整理成面向用户的专业报告。\n"
        "只输出一个 JSON 对象，结构如下，不要有 JSON 之外的任何字符：\n"
        '{"summary": "一句话结论", "spatial_desc": "空间分布与形态描述", '
        '"confidence": "结论置信度与依据说明", "appendix": [{"title": "附表名", "content": "内容"}], '
        '"sections": [{"heading": "小节标题", "content": "小节正文"}]}\n'
        "撰写要求：\n"
        "1. summary 用 1~2 句总括本任务检出结果；spatial_desc 描述结果面/栅格的空间分布、聚集形态、"
        "明显区域（可借助视觉描述）；confidence 说明结论可信度及依据（统计完备性/是否有审核结论）；\n"
        "2. appendix 可放关键统计表；sections 可扩展补充小节（如方法、区域解读、对比结论）；\n"
        "3. 只依据用户素材中客观存在的数据撰写，绝对不要编造数值、模块名或空间事实；素材缺失的维度写"
        "'数据不足以判断'；\n"
        "4. 若审核结论表明结果存疑，在 confidence 中如实说明，不掩盖；\n"
        "5. 用中文，专业、简洁、结构清晰，避免堆砌术语。\n\n"
        "【本任务模块知识卡】\n"
        f"{card_txt}\n"
    )


def build_report_user_prompt(task_brief, materials, visual_desc, history):
    """用户提示词：任务简报 + 素材统计 + 视觉描述 + 跨期历史对比。"""
    parts = ["请为以下遥感任务撰写报告。"]
    brief_txt = _fmt_brief(task_brief)
    parts.append(f"【任务简报】\n{brief_txt}\n")
    mstats = (materials or {}).get("stats") or {}
    mfiles = (materials or {}).get("result_files") or []
    parts.append("【结果素材】\n" + _fmt_stats(mstats))
    if mfiles:
        parts.append("结果文件清单：" + "、".join(str(f) for f in mfiles))
    parts.append(f"文件清单已如上。\n")
    review = (materials or {}).get("review") or {}
    opt_note = (materials or {}).get("optimization_note") or ""
    if review:
        grade = review.get("grade") or ""
        parts.append(
            f"【审核信息】verdict={review.get('verdict', '未知')}；"
            + (f"勾画质量等级（grade）={grade}；" if grade else "")
            + f"conclusion={review.get('conclusion') or (materials or {}).get('result_conclusion') or '无'}；"
            f"原因={review.get('reason') or '无'}"
            + (f"；遗留/优化建议={opt_note}" if opt_note else "")
            + "\n"
        )
    elif opt_note:
        parts.append(f"【审核信息】遗留/优化建议={opt_note}\n")
    parts.append(f"【视觉描述】{visual_desc or '（未提供视觉描述，仅依据统计数据撰写。）'}\n")
    if history and isinstance(history, dict) and history.get("items"):
        items = []
        for h in history["items"]:
            items.append(
                f"- 任务{h.get('task_id')}（完成 {h.get('completed_at') or '未知'}）："
                f"{h.get('report_summary') or '（无历史摘要）'}"
            )
        parts.append("【历史可对比任务】\n" + "\n".join(items) + "\n（可做'本期 vs 上期'对比）\n")
    else:
        parts.append("【历史对比】无历史可比任务。\n")
    return "\n".join(parts)