"""智能对话编排：意图路由（parse / kb / direct / search）→ 全持久化单路径。

流程（对应策划方案阶段一 B1）：
  ① 先做四类意图分类（classify_intent）：参数检测 / 项目知识问答 / 直接回答 / 联网搜索；
  ② parse：工具循环 select_module → lookup_region → extract_params → 参数预校验自纠错，
     附加 search_catalog / dispatch_image 影像目录工具；
  ③ kb：RAG 知识库检索（向量/关键词降级均随响应告知）→ 基于资料回答；
  ④ direct：LLM 直接回答；search：占位提示（预留联网搜索 tools 接入点）。

对话记忆（策划方案 6.5.1）：
  - 每次对话 = 一个 Conversation（持久化），会话间无上下文联系；
  - 无 conversation_id 时自动创建会话（history 参数保留签名但不再使用）；
  - 上下文超过 LLM_CONTEXT_SUMMARY_RATIO（默认 50%）自动 compact（滚动摘要）；
  - 所有降级（意图分类失败/向量检索降级/自动摘要失败）一律经 notices 告知用户，绝不静默。
"""
import json
import logging
from datetime import date

from django.conf import settings
from django.db import transaction
from rest_framework import serializers as drf_serializers
from rest_framework.exceptions import ValidationError

from . import bbox_agent, classify, gazetteer, knowledge
from .context import build_context, estimate_tokens, maybe_auto_summarize
from .llm_client import chat_completion
from .models import Conversation, ConversationMessage
from .schemas import MODULES, MODULE_MAP, module_required_fields, module_schema

logger = logging.getLogger(__name__)

MAX_ROUNDS = 5


# ---------------- 提示词 / 工具构建 ----------------
def _system_prompt() -> str:
    catalog = "\n".join(
        f"- {m['key']}（{m['label']}）：{m['desc']}，至少 {m['min_files']} 张 TIF"
        for m in MODULES
    )
    return (
        "你是遥感影像处理 API 的智能参数助手。用户用自然语言描述检测需求，"
        "你通过工具调用把需求转成对应算法模块的请求参数。\n\n"
        "规则：\n"
        "1. 若用户未指定算法模块，第一步调用 select_module 从下列模块选择最匹配的；"
        "若用户已明确指定模块，可直接调用 extract_params；\n"
        "2. 地名/范围不确定时，先调用 lookup_region 查询行政区划或湖泊的近似 bbox，"
        "再据此推断 bbox 参数；\n"
        "3. 最后调用 extract_params 输出参数对象，字段必须符合其 JSON Schema，"
        "只输出用户需求相关且能确定的字段；\n"
        "4. bbox 形如 \"minlon,minlat,maxlon,maxlat\"（EPSG:4326，逗号分隔），"
        "例如太湖西北部近似取 \"119.90,30.90,120.30,31.30\"，缺省可留空表示全幅；\n"
        "5. 若无法确定某必填参数，先给出最合理的猜测值；工具返回的 errors 会提示缺失项，"
        "请据此修正后重新调用 extract_params。\n\n"
        "6. 需要检索影像目录中的可用影像（替代影像推荐等）时调用 search_catalog；"
        "需要把选定影像派发到算法工作流执行时调用 dispatch_image。\n\n"
        "可用模块：\n" + catalog
    )


def build_user_content(message: str, files=None) -> str:
    content = message
    if files:
        names = ", ".join(str(f.get("name")) for f in files if f.get("name"))
        if names:
            content += f"\n（已上传文件：{names}）"
    return content


def _select_module_tool():
    return {
        "type": "function",
        "function": {
            "name": "select_module",
            "description": "从 11 个遥感算法模块中选择最匹配用户需求的模块",
            "parameters": {
                "type": "object",
                "properties": {
                    "module": {
                        "type": "string",
                        "enum": [m["key"] for m in MODULES],
                        "description": "模块 key",
                    },
                    "reasoning": {"type": "string", "description": "选择理由（供展示）"},
                },
                "required": ["module"],
            },
        },
    }


def _lookup_region_tool():
    return {
        "type": "function",
        "function": {
            "name": "lookup_region",
            "description": "查询行政区划/湖泊水库的近似经纬度范围，返回 bbox: [minlon,minlat,maxlon,maxlat]（EPSG:4326）",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "地名关键词，如 太湖、江西"},
                },
                "required": ["name"],
            },
        },
    }


def _extract_params_tool(module_key: str):
    return {
        "type": "function",
        "function": {
            "name": "extract_params",
            "description": (
                f"提取算法模块 {module_key}（{MODULE_MAP.get(module_key, {}).get('label', module_key)}）"
                "的请求参数对象，字段须完全符合 schema"
            ),
            "parameters": module_schema(module_key),
        },
    }


def _search_catalog_tool():
    return {
        "type": "function",
        "function": {
            "name": "search_catalog",
            "description": "从影像目录数据库检索与指定范围相交的可用影像（Sentinel-2 等），返回影像列表（含采集日期/云量/image_id）",
            "parameters": {
                "type": "object",
                "properties": {
                    "bbox": {"type": "string", "description": "四段经纬度 minlon,minlat,maxlon,maxlat（逗号分隔，EPSG:4326）"},
                    "date_from": {"type": "string", "description": "开始日期 YYYY-MM-DD，可选"},
                    "date_to": {"type": "string", "description": "结束日期 YYYY-MM-DD，可选"},
                    "cloud_max": {"type": "number", "description": "云量上限 0~100，可选"},
                    "limit": {"type": "integer", "description": "返回条数，默认 5，最大 100"},
                },
                "required": ["bbox"],
            },
        },
    }


def _dispatch_image_tool():
    return {
        "type": "function",
        "function": {
            "name": "dispatch_image",
            "description": "把影像目录中选定的一条影像派发到遥感算法工作流执行（按模块所需参数运行算法），返回 task_id",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_id": {"type": "integer", "description": "影像目录记录 id（来自 search_catalog 返回的 image_id）"},
                    "module": {"type": "string", "enum": [m["key"] for m in MODULES], "description": "算法模块 key"},
                    "params": {"type": "object", "description": "该模块的请求参数对象（模块专属字段，参照 extract_params 的 schema）"},
                },
                "required": ["image_id", "module"],
            },
        },
    }


def _assistant(tc):
    return {"role": "assistant", "content": None, "tool_calls": [tc]}


def _tool_result(tc, content):
    return {"role": "tool", "tool_call_id": tc.get("id", ""), "content": content}


def _coerce_bbox_arg(raw):
    """bbox 字符串/列表 → [minlon,minlat,maxlon,maxlat]；非法返回 None。"""
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.split(",")]
    else:
        parts = list(raw or [])
    try:
        vals = [float(x) for x in parts]
    except (TypeError, ValueError):
        return None
    return vals if len(vals) == 4 else None


def _parse_date_arg(value):
    """'YYYY-MM-DD' → date；非法/空返回 None。"""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _coerce_cloud_max(value):
    """cloud_max → 0~100 浮点；非数值/越界/None → None（不过滤，避免 LLM 输出字符串把查询打爆）。"""
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return round(max(0.0, min(100.0, num)), 1)


def _run_search_catalog(args):
    """search_catalog 工具执行：查影像目录，返回 {"items": [...]} 或 {"error": ...}。"""
    bbox = _coerce_bbox_arg(args.get("bbox"))
    if bbox is None:
        return {"error": "bbox 格式错误，需要 minlon,minlat,maxlon,maxlat"}
    try:
        from apps.imagery.services import search_catalog
        items = search_catalog(
            bbox,
            date_from=_parse_date_arg(args.get("date_from")),
            date_to=_parse_date_arg(args.get("date_to")),
            cloud_max=_coerce_cloud_max(args.get("cloud_max")),
            limit=args.get("limit") or 5,
        )
    except Exception:  # noqa: BLE001 —— 工具调用容错，返回 error 由 LLM 修正
        logger.warning("search_catalog 工具执行异常", exc_info=True)
        return {"error": "影像目录检索失败"}
    return {"items": items}


def _run_dispatch_image(args):
    """dispatch_image 工具执行：校验 image_id/module 后派发算法任务。"""
    image_id = args.get("image_id")
    module = args.get("module")
    params = args.get("params") if isinstance(args.get("params"), dict) else {}
    if not isinstance(image_id, int) or isinstance(image_id, bool):
        return {"error": "image_id 必须为整数"}
    if module not in MODULE_MAP:
        return {"error": f"未知模块 {module}"}
    from apps.imagery.services import dispatch_to_workflow
    return dispatch_to_workflow(image_id, module, params)


# ---------------- 参数预校验 ----------------
def validate_params(module_key: str, params: dict) -> dict:
    """用模块 serializer 校验 LLM 提取的参数（文件相关字段跳过），返回 {字段: [错误]}。"""
    from .schemas import get_module_serializer_class

    serializer_class = get_module_serializer_class(module_key)
    s = serializer_class()
    errors = {}

    for name in module_required_fields(module_key):
        if params.get(name) in (None, "", []):
            errors[name] = ["该字段必填，请根据用户描述补充"]

    for name, val in params.items():
        field = s.fields.get(name)
        if field is None:
            # 未知字段：跳过（service 已按 schema 白名单过滤，这里兜底不误报）
            continue
        if isinstance(field, (drf_serializers.FileField, drf_serializers.ListField)):
            continue
        try:
            # 字段级校验（类型/枚举/边界/validators）
            field.run_validation(val)
            # serializer 级校验方法（如 validate_bbox / validate_output_name）
            validator = getattr(s, f"validate_{name}", None)
            if validator is not None:
                validator(val)
        except ValidationError as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                errors[name] = list(detail.values())
            elif isinstance(detail, list):
                errors[name] = detail
            else:
                errors[name] = [str(detail)]

    return errors


# ---------------- 结果组装 ----------------
def _build_result(module_key, params, errors, confidence, region_hits, actions=None):
    params = params or {}
    missing = []
    suggested = []
    if module_key:
        meta = MODULE_MAP.get(module_key, {})
        missing = [
            name for name in module_required_fields(module_key)
            if params.get(name) in (None, "", [])
        ]
        if missing:
            suggested = [
                f"{meta.get('label', module_key)} 缺少必填参数「{name}」，请补充（例如省份：江西）"
                for name in missing
            ]
    result = {
        "module": module_key,
        "params": params,
        "confidence": confidence,
        "missing_fields": missing,
        "errors": errors,
        "suggested_questions": suggested,
    }
    if region_hits:
        result["region"] = [
            {"name": e["name"], "bbox": e["bbox"], "note": e["note"]} for e in region_hits
        ]
    if actions:
        result["actions"] = actions
    return result


def build_result_text(result: dict) -> str:
    """服务端渲染 assistant 展示文本（镜像前端 buildParseReply），供持久化与恢复显示。"""
    if not result.get("module"):
        return result.get("errors", {}).get("_message") or "未能解析出可用参数，请换一种描述方式。"
    meta = MODULE_MAP.get(result["module"], {})
    lines = [
        "已将你的需求解析为：",
        f"- 模块：{meta.get('label', result['module'])}（{result['module']}）",
    ]
    if result.get("region"):
        r = result["region"][0]
        lines.append(f"- 区域：{r['name']}（bbox: {','.join(str(x) for x in r['bbox'])}）")
    params = result.get("params") or {}
    pairs = [f"{k}={v}" for k, v in params.items() if v not in (None, "", [])]
    lines.append(f"- 参数：{'，'.join(pairs) if pairs else '暂未提取到'}")
    confidence_map = {"high": "高", "medium": "中", "low": "低"}
    lines.append(f"- 置信度：{confidence_map.get(result.get('confidence'), result.get('confidence'))}")
    if result.get("missing_fields"):
        lines.append(f"\n⚠ 缺少必填：{'、'.join(result['missing_fields'])}，可在右侧表单补充后提交。")
    return "\n".join(lines)


# ---------------- 工具循环（两种模式共用） ----------------
def _run_tool_loop(messages, module):
    """Function Calling 多轮循环（原 run_parse 主体）。

    messages 末元素约定为「当前 user 消息」；循环内追加 tool 往返。
    返回结构化 result dict。
    """
    selected_module = module or None
    params = None
    errors = None
    confidence = "high"
    seen_regions = {}
    actions = []  # search_catalog / dispatch_image 等工具动作，随结果返回前端展示

    tools = []
    if settings.LLM_GAZETTEER_ENABLED:
        tools.append(_lookup_region_tool())
    if not selected_module:
        tools.append(_select_module_tool())
    tools.append(_search_catalog_tool())
    tools.append(_dispatch_image_tool())

    for _round in range(MAX_ROUNDS):
        current_tools = list(tools)
        if selected_module:
            current_tools.append(_extract_params_tool(selected_module))

        msg = chat_completion(messages, tools=current_tools)
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            break

        # 先处理 select_module / lookup_region，再处理 extract_params，避免同轮先后依赖
        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            if name == "select_module":
                mkey = args.get("module") or selected_module
                if mkey in MODULE_MAP:
                    selected_module = mkey
                messages.append(_assistant(tc))
                messages.append(_tool_result(tc, f"已选择模块 {selected_module or ''}"))
            elif name == "lookup_region":
                hits = gazetteer.search(args.get("name") or "")
                for hit in hits:
                    seen_regions[hit["name"]] = hit
                messages.append(_assistant(tc))
                messages.append(_tool_result(tc, json.dumps(hits, ensure_ascii=False)))
            elif name == "search_catalog":
                result = _run_search_catalog(args)
                actions.append({"action": "search_catalog", **result})
                messages.append(_assistant(tc))
                messages.append(_tool_result(tc, json.dumps(result, ensure_ascii=False)))
            elif name == "dispatch_image":
                result = _run_dispatch_image(args)
                actions.append({"action": "dispatch_image", **result})
                messages.append(_assistant(tc))
                messages.append(_tool_result(tc, json.dumps(result, ensure_ascii=False)))

        for tc in tool_calls:
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            if name != "extract_params":
                continue
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            # 兼容两种形态：常规模型按 schema 直接输出参数对象（顶层）；个别实现会包一层 "params"
            params = args.get("params") if isinstance(args.get("params"), dict) else args
            params = params if isinstance(params, dict) else {}
            # 剔除 schema 之外的杂散键（如 reasoning），避免 process 序列化器拒收
            if selected_module:
                allowed = set(module_schema(selected_module).get("properties", {}).keys())
                params = {k: v for k, v in params.items() if k in allowed}
            errs = validate_params(selected_module, params) if selected_module else {"_module": ["未选择模块"]}
            messages.append(_assistant(tc))
            if errs:
                errors = errs
                confidence = "medium"
                if not settings.LLM_RETRY:
                    return _build_result(selected_module, params, errors, confidence, list(seen_regions.values()), actions)
                messages.append(_tool_result(tc, json.dumps({"ok": False, "errors": errs}, ensure_ascii=False)))
            else:
                messages.append(_tool_result(tc, json.dumps({"ok": True}, ensure_ascii=False)))
                return _build_result(selected_module, params, None, confidence, list(seen_regions.values()), actions)

    if params is not None:
        return _build_result(selected_module, params, errors, confidence, list(seen_regions.values()), actions)
    result = {
        "module": selected_module,
        "params": {},
        "confidence": "low",
        "errors": {"_message": ["大模型未能提取到参数，请换一种描述方式"]},
        "missing_fields": [],
        "suggested_questions": ["请描述具体检测需求，例如：帮我分析太湖西北部叶绿素浓度"],
        "region": list(seen_regions.values()),
    }
    if actions:
        result["actions"] = actions
    return result


# ---------------- RAG / 直接回答 / 搜索占位 ----------------
def _kb_prompt(hits) -> str:
    """kb 分支 system prompt：注入检索片段，要求仅依据资料回答、资料不足如实告知。"""
    lines = [
        "你是遥感影像处理平台的问答助手。用户问的是平台项目相关内容"
        "（流程节点、平台功能、使用步骤、当前进度、算法说明等）。",
        "请仅依据下面检索到的项目资料回答；资料未覆盖的部分明确告知用户"
        "「知识库暂未收录该内容」，不要编造。回答不要注明引用的文档名（来源），保持简洁。",
    ]
    if hits:
        lines.append("\n检索到的相关资料：")
        for i, h in enumerate(hits, 1):
            lines.append(f"--- 资料{i}（来源：{h['source']}，章节：{h['title']}）---")
            lines.append(h["text"])
    else:
        lines.append("\n未检索到相关资料，请如实告知用户未找到相关内容。")
    return "\n".join(lines)


def _direct_prompt() -> str:
    return (
        "你是遥感影像处理平台的智能助手。用户的问题不需要检索项目资料即可直接回答"
        "（寒暄、闲聊、通用常识等）。请简洁、友好地回答；"
        "若涉及本平台能力，只描述已实现的功能，不要编造不存在的模块。"
    )


def _search_placeholder() -> str:
    """search 分支占位回复。

    TODO(联网搜索): 接入 search 工具后，此处替换为带联网搜索 tools 的 chat_completion
    调用（复用 classify 的降级告知模式），回复改为模型基于搜索结果的回答。
    """
    return "该问题需要联网搜索实时信息才能准确回答，联网搜索模块即将上线，请稍后再试或换个问法。"


def _rag_search(message):
    """知识库检索，返回 (hits, notice)。notice 为降级/异常告知文本（None 表示正常）。"""
    hits, notice = knowledge.get_knowledge_base().search(message)
    return hits, notice


# ---------------- bbox 精细修正 ----------------
def _coarse_bbox_from_result(result) -> str:
    """取解析结果的粗 bbox（字符串 minlon,minlat,maxlon,maxlat）。

    优先 LLM 在 extract_params 输出的 params.bbox；缺失时回退 lookup_region
    地名库命中的 region[0].bbox（列表 → 逗号分隔字符串）。无粗框返回 None。
    """
    params = result.get("params") or {}
    coarse = params.get("bbox")
    if coarse:
        return str(coarse)
    region = result.get("region") or []
    if region and region[0].get("bbox"):
        return ",".join(str(v) for v in region[0]["bbox"])
    return None


def _apply_bbox_refinement(result, tif_path, message):
    """解析结果带粗 bbox 且有 TIF 原图时，调用 VLM bbox 精修并写回 params。

    精修失败/无 bbox/未选择模块 → 返回带 skipped 标记的补丁；绝不抛异常。
    """
    module = result.get("module")
    coarse = _coarse_bbox_from_result(result)
    if not module or not coarse:
        reason = "未选择模块" if not module else "解析未产出粗 bbox（params.bbox 与 region.bbox 均为空）"
        return {"bbox_refinement": {"skipped": True, "reason": reason}}
    params = result.get("params") or {}
    refinement = bbox_agent.refine_bbox(module, tif_path, coarse, message)
    refined = refinement.get("refined_bbox")
    if refined and refined != refinement.get("orig_bbox"):
        params = dict(params)
        params["bbox"] = refined
        result = dict(result)
        result["params"] = params
    data = dict(result)
    data["bbox_refinement"] = refinement
    return data


# ---------------- 主编排 ----------------
def run_parse(message: str, history=None, module=None, files=None, conversation_id=None, tif_path=None):
    """全持久化智能对话入口：意图分类 → 单条持久化路径。

    - 每次对话 = 一个 Conversation，会话间无上下文联系；
    - 无 conversation_id 时自动创建会话（history 参数保留签名但不再使用）；
    - tif_path：可选，TIF 原图路径，解析出粗 bbox 后触发 VLM bbox 精修（红线#3 修订）。
    """
    intent, classify_notice = classify.classify_intent(message, module)
    if not conversation_id:
        conversation_id = Conversation.objects.create().id
    return _run_parse_persistent(
        conversation_id, message, module, files, intent, classify_notice, tif_path=tif_path
    )


def _run_parse_persistent(conversation_id, message, module, files, intent="parse", classify_notice=None,
                          tif_path=None):
    """全持久化路径：整轮在会话行锁内串行化，避免并发双触发摘要/交错追加。

    user 消息先落库（LLM 失败也留痕）；assistant 消息双写 content（展示文本）
    + data（结构化结果）。按意图分发 parse / kb / direct / search 四个分支，
    所有降级统一收集到 notices 随响应告知用户。
    """
    with transaction.atomic():
        convo = Conversation.objects.select_for_update().get(pk=conversation_id)
        user_content = build_user_content(message, files)
        ConversationMessage.objects.create(
            conversation=convo, role="user",
            content=user_content, token_count=estimate_tokens(user_content),
        )
        notices = [n for n in [classify_notice] if n]

        if intent == "kb":
            hits, rag_notice = _rag_search(message)
            if rag_notice:
                notices.append(rag_notice)
            system_prompt = _kb_prompt(hits)
            ctx = build_context(convo, system_prompt)
            msg = chat_completion(ctx["messages"])  # 无 tools：纯知识问答
            reply = msg.get("content") or "（未能生成回答）"
            data = {
                "mode": "kb",
                "reply": reply,
                "sources": [
                    {"source": h["source"], "title": h["title"], "score": h.get("score")}
                    for h in hits
                ],
            }
            text = reply
        elif intent == "direct":
            system_prompt = _direct_prompt()
            ctx = build_context(convo, system_prompt)
            msg = chat_completion(ctx["messages"])  # 无 tools：直接回答
            reply = msg.get("content") or "（未能生成回答）"
            data = {"mode": "direct", "reply": reply}
            text = reply
        elif intent == "search":
            reply = _search_placeholder()
            system_prompt = _direct_prompt()
            ctx = build_context(convo, system_prompt)
            data = {"mode": "search", "reply": reply}
            text = reply
        else:
            system_prompt = _system_prompt()
            ctx = build_context(convo, system_prompt)
            result = _run_tool_loop(ctx["messages"], module)
            data = dict(result)
            # bbox 精细修正（VLM 主导）：解析出粗 bbox 且带 TIF 原图时触发
            if getattr(settings, "BBOX_REFINE_ENABLED", True) and tif_path:
                try:
                    data.update(_apply_bbox_refinement(result, tif_path, message))
                except Exception as exc:  # noqa: BLE001 —— 精修容错，绝不中断 parse
                    logger.warning("bbox refine 失败已跳过: %s", exc)
            data["mode"] = "parse"
            text = build_result_text(data)

        asst_msg = ConversationMessage.objects.create(
            conversation=convo, role="assistant",
            content=text, data=data, token_count=estimate_tokens(text),
        )
        if not convo.title:
            convo.title = user_content[:30]
        sm = maybe_auto_summarize(convo, system_prompt)
        if sm.get("failed"):
            notices.append(sm.get("error", "上下文自动压缩失败"))
        # 摘要触发时 context_percent 已由 _apply_summary 刷新并落库
        ctx_percent = sm["context_percent"] if sm["triggered"] else ctx["context_percent"]
        convo.context_percent = ctx_percent
        convo.save(update_fields=["context_percent", "title", "updated_at"])

    result = {
        **data,
        "conversation_id": convo.id,
        "context_percent": ctx["context_percent"],
        "summary_triggered": sm["triggered"],
        "summary": convo.summary_text,
        "assistant_message_id": asst_msg.id,
    }
    if notices:
        result["notices"] = notices
    return result
