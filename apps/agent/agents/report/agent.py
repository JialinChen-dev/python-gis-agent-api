# -*- coding: utf-8 -*-
"""Report Agent（plan §13）：把任务执行结果整理成四段式用户报告（交付职责，A6）。

**边界**：report 只编排素材 + 生成文本，不判定、不重跑、不新建任务；VLM 仅返回结果渲染图的
一段描述供归因（report agent 本身不调 VLM）。素材（统计/渲染/审核）全部来自现有任务数据与
review 结论，报告为纯文本 + 图片附件（含 `result_data["report"]` 落库，零迁移）。

**编排方式（确定性 + 单次 LLM，用户确认）**：不走 run_tool_loop——报告生成本质是
「装载素材 → 一次 LLM 写文 → 落库」的确定性管道（review agent 同款，不用模型决定工具顺序）：
1. `load_result_summary`：统计 / 文件清单 / 审核摘要 / 可选 VLM 视觉描述；
2. `retrieve_history`：同模块历史终态任务报告摘要（跨期对比素材）；
3. 单次 `chat_completion` 生成四段式 JSON（system=四段式约束+知识卡，user=task_brief+素材）；
4. `save_report` 落 `result_data["report"]`。

**红线**：`LlmCancelled` 上抛（不被熔断吞掉）；其余异常 → 降级返回（保留已有 report / 跳过），
绝不抛、绝不中断主链路、不改任务状态（§13 红线）。
"""
import datetime
import logging

from django.conf import settings

from ...util.llm_client import LlmCancelled, chat_completion
from ...util.vision import _extract_json
from ..base import BaseAgent
from . import prompts

logger = logging.getLogger(__name__)

_AGENT = "report"
# 期望的输出字段；缺省时填空（容错，不因缺字段失败）
_REPORT_KEYS = ("summary", "spatial_desc", "confidence", "appendix", "sections")


class ReportAgent(BaseAgent):
    name = _AGENT
    description = (
        "把任务执行结果整理成四段式用户报告（统计/渲染/审核素材编排 + 文本生成），"
        "写 result_data['report']；不判定、不重跑"
    )
    tool_names = ("load_result_summary", "save_report", "retrieve_history")
    # 不参与 Lead 委派确认（report 由信号链自动 / 手动端点触发，非用户可委派步骤）
    requires_approval = False

    @property
    def model(self):
        return (
            getattr(settings, "REPORT_MODEL", None)
            or getattr(settings, "LLM_MODEL", None)
        )

    def run(self, *, task_id=None, module=None, task_brief=None, cancel_check=None):
        """报告生成入口。返回报告 dict（或 {degraded, reason}，绝不抛）。"""
        from apps.foundation.models import TaskResult

        try:
            task = TaskResult.objects.get(id=task_id)
        except TaskResult.DoesNotExist:
            return {"degraded": True, "reason": f"任务 {task_id} 不存在"}
        module = module or task.module
        tools = {t.name: t for t in self._tools}

        try:
            return self._generate(task, module, tools, task_brief, cancel_check=cancel_check)
        except LlmCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 —— 熔断：报告失败绝不中断主链路
            logger.exception("report agent 生成异常（降级保留）")
            existing = (task.result_data or {}).get("report")
            return {
                "degraded": True,
                "reason": f"报告生成失败：{exc}",
                "existing_report": existing,
            }

    # ---------------- 确定性编排管道 ----------------
    def _generate(self, task, module, tools, task_brief, cancel_check=None):
        ctx = {"task_id": task.id, "module": module, "cancel_check": cancel_check}

        # 1. 素材装载（统计/文件/审核/视觉描述）
        materials = {"task_id": task.id, "module": module, "stats": {}, "review": {}}
        load_tool = tools.get("load_result_summary")
        if load_tool is not None:
            res = load_tool.run({"task_id": task.id}, ctx)
            if isinstance(res, dict) and "error" not in res:
                materials = {**materials, **res}

        # 2. 历史对比（同模块终态任务报告摘要）
        history = {}
        hist_tool = tools.get("retrieve_history")
        if hist_tool is not None:
            res = hist_tool.run({"module": module, "exclude_task_id": task.id}, ctx)
            if isinstance(res, dict) and "error" not in res:
                history = res

        # 3. 单次 LLM 生成四段式
        messages = [
            {"role": "system", "content": prompts.build_report_system_prompt(module)},
            {"role": "user", "content": prompts.build_report_user_prompt(
                task_brief,
                materials,
                materials.get("visual_desc"),
                history,
            )},
        ]
        msg = chat_completion(
            messages,
            model=self.model,
            temperature=0.3,
            max_tokens=int(getattr(settings, "REPORT_MAX_TOKENS", 2048)),
            cancel_check=cancel_check,
        )
        content = (msg.get("content") or "") if isinstance(msg, dict) else ""
        parsed = _extract_json(content) if isinstance(content, str) else None
        if not isinstance(parsed, dict):
            raise ValueError("LLM 报告输出无法解析为 JSON")

        # 4. 字段容错 + 附视觉描述/时间戳
        report = {k: parsed.get(k) for k in _REPORT_KEYS}
        report["summary"] = report["summary"] or "报告生成但结论缺失，请结合附件数据查看。"
        report["spatial_desc"] = report["spatial_desc"] or "空间分布信息不完整。"
        report["confidence"] = report["confidence"] or "置信度未明确说明。"
        report["appendix"] = _clean_section(report["appendix"], node_key="title")
        report["sections"] = _clean_section(report["sections"], node_key="heading")
        report["visual_desc"] = materials.get("visual_desc") or None
        report["generated_at"] = datetime.datetime.now().isoformat(timespec="seconds")

        # 5. 落库
        save_tool = tools.get("save_report")
        if save_tool is not None:
            save_tool.run({"task_id": task.id, "report": report}, ctx)
        return report


def _clean_section(raw, node_key):
    """归一化 appendix/sections 为 [{node_key, content}] 列表；非法项剔除。"""
    if not isinstance(raw, list):
        return []
    out = []
    for node in raw:
        if not isinstance(node, dict):
            continue
        title = node.get(node_key) or node.get("title") or ""
        content = node.get("content") or ""
        if title or content:
            out.append({node_key: str(title), "content": str(content)})
    return out