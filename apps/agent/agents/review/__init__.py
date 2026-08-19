"""review agent 子包：注册 4 个审核工具 + ReviewAgent 单例（plan §10.9）。

工具为机械执行（统计加载 / 注入规则检查 / VLM 复核 / 状态机动作），规则回调与
提示词构造经**构造注入**（tools 禁反向依赖 agents）：
- `ExpertRuleCheckTool(checker=rules.run_l0_checks)`；
- `VlmVisualReviewTool(prompt_builder=...)`（prompts.build_visual_review_prompt 包装，
  module+stats 内聚为一句摘要，供 VLM 对照）。

`model = settings.REVIEW_MODEL`（property 惰性读取，未设回退 LLM_VISION_MODEL/LLM_MODEL）。
"""
from ...tools import register_tool
from ...tools.review_tools import (
    ExpertRuleCheckTool,
    LoadStatisticsTool,
    MarkPendingReviewTool,
    VlmVisualReviewTool,
)
from .. import register_agent
from . import rules, prompts
from .agent import ReviewAgent


def _visual_prompt_builder(module, stats, issues_hint=""):
    """VLM 视觉复核提示词构造（注入 VlmVisualReviewTool，tools 不反向依赖 agents）。"""
    return prompts.build_visual_review_prompt(
        module, prompts.build_stats_summary(stats), issues_hint,
    )


for _t in (
    LoadStatisticsTool(),
    ExpertRuleCheckTool(checker=rules.run_l0_checks),
    VlmVisualReviewTool(prompt_builder=_visual_prompt_builder),
    MarkPendingReviewTool(),
):
    register_tool(_t)

review_agent = ReviewAgent()
register_agent(review_agent)
