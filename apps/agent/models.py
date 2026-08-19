"""对话记忆模型：长期记忆（保留全部会话与消息）+ 短期记忆（滑动窗口/摘要水位线）。

记忆分层（对应策划方案 6.5.1）：
- 短期记忆：`summary_text` / `summary_upto_id` 滑动窗口注入，由 apps.agent.util.context 管理；
- 长期记忆：本文件两表持久化全部会话与消息，前端可列表/恢复历史会话。

多智能体隔离（plan §3）：同一数据库、同一张表，通过 `Conversation.agent` 字段隔离
各子 agent 的会话与上下文（param 会话只查 agent="llm_param"，vector 只查
"vlm_vector"）。choices 由 AGENTS 注册表派生（AGENT_CHOICES，见 agents/__init__.py）——
新增 agent 时同步 AGENT_CHOICES，AppConfig.ready() 启动 fail-fast 校验一致性。
"""
from django.db import models
from django.utils import timezone

from .agents import AGENT_CHOICES


class Conversation(models.Model):
    """一次用户会话（长期记忆）。summary_* 字段是上下文注入覆盖层，不替代原始消息。"""

    class Status(models.TextChoices):
        """会话生命周期状态（plan §8.5 双循环状态机，扩展现有枚举）。

        基础态：ACTIVE/CLOSED（会话管理）；Lead 编排态：PLANNING（计划待确认）->
        APPROVED（计划已确认）-> EXECUTING（执行循环中）-> DONE / CANCELLED。
        存量行保持 active 不迁移；kb/direct 等无委派轮次直接落回 ACTIVE（无副作用）。
        """

        ACTIVE = "active", "进行中"
        CLOSED = "closed", "已关闭"
        PLANNING = "planning", "计划待确认"
        APPROVED = "approved", "计划已确认"
        EXECUTING = "executing", "执行循环中"
        DONE = "done", "已完成"
        CANCELLED = "cancelled", "已取消"

    # Lead 状态机流转目标（非 choices，便于代码判断）
    ORCHESTRATION_STATES = {"planning", "approved", "executing", "done", "cancelled"}

    id = models.BigAutoField(primary_key=True)
    agent = models.CharField(
        max_length=32, choices=AGENT_CHOICES, default="llm_param",
        help_text="所属智能体，上下文按此字段隔离（AGENT_CHOICES 由 AGENTS 注册表派生）",
    )
    title = models.CharField(
        max_length=200, blank=True, default="",
        help_text="会话标题，默认取首条用户消息前 30 字",
    )
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.ACTIVE,
    )
    summary_text = models.TextField(
        blank=True, default="",
        help_text="滚动摘要（注入层，不替代原始消息）",
    )
    summary_upto_id = models.PositiveBigIntegerField(
        null=True, blank=True,
        help_text="水位线：id <= 此值的消息已折叠进摘要，不再原文注入",
    )
    context_percent = models.FloatField(
        default=0.0,
        help_text="最近一次窗口占用百分比 0~100（去规范化，供列表页免扫描）",
    )
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "conversation"
        ordering = ["-updated_at"]

    def __str__(self):
        return f"Conversation #{self.id} {self.title or ''}".strip()


class ConversationMessage(models.Model):
    """会话内单条消息。assistant 双写 content（展示文本）+ data（结构化 result dict）。"""

    class Role(models.TextChoices):
        USER = "user"
        ASSISTANT = "assistant"
        SYSTEM = "system"

    id = models.BigAutoField(primary_key=True)
    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages",
    )
    role = models.CharField(max_length=16, choices=Role.choices)
    content = models.TextField(
        blank=True, default="",
        help_text="展示文本（assistant 为 build_result_text 渲染结果）",
    )
    data = models.JSONField(
        null=True, blank=True,
        help_text="结构化结果（assistant 存 run_parse 的 result dict，供前端恢复渲染）",
    )
    token_count = models.PositiveIntegerField(
        default=0, help_text="estimate_tokens 估算值",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "conversation_message"
        indexes = [models.Index(fields=["conversation", "id"])]
        ordering = ["id"]

    def __str__(self):
        return f"Message #{self.id} {self.role}"


class ErrorPattern(models.Model):
    """审核反思意外模式聚合（plan §10.8）：按归因类型聚合计数，供 A7 规则固化。

    只记归因类型（root_cause），不记参数组合——参数组合检索重合率≈0 已放弃（§10.8）；
    同一归因类型 count ≥ 3 且人工确认有效 resolution 后固化为规则表新规则。
    """

    root_cause = models.CharField(
        max_length=64, unique=True, db_index=True,
        help_text="归因类型（如 value_out_of_range / boundary_misalignment / cloud_residue）",
    )
    count = models.PositiveIntegerField(default=0, help_text="累计出现次数")
    sample_messages = models.JSONField(
        default=list, blank=True, help_text="样本消息（上限截断，供人工判断共性）",
    )
    resolved = models.BooleanField(
        default=False, help_text="人工确认已找到有效 resolution 后置 True，供规则固化",
    )
    resolution = models.TextField(
        blank=True, help_text="人工确认的有效解决方案（固化规则素材）",
    )
    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "error_pattern"
        ordering = ["-count"]

    def __str__(self):
        return f"ErrorPattern {self.root_cause} x{self.count}"

    @classmethod
    def record(cls, root_cause, message="", max_samples=20):
        """按归因类型聚合计数 + 样本消息截断记录；get_or_create + F 更新（并发安全）。

        异常一律吞掉（聚合记录失败不阻断审核主链路，§5 红线）。
        """
        from django.db.models import F

        try:
            obj, _ = cls.objects.get_or_create(root_cause=root_cause)
            samples = list(obj.sample_messages or [])
            if message and message not in samples:
                samples.append(str(message)[:200])
                obj.sample_messages = samples[-max_samples:]
            obj.count = F("count") + 1
            obj.last_seen = timezone.now()
            obj.save(update_fields=["count", "last_seen", "sample_messages"])
            return obj
        except Exception:  # noqa: BLE001 —— 聚合失败不阻断主链路
            return None
