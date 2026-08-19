from django.apps import AppConfig


class LlmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.agent"
    label = "llm"
    verbose_name = "智能体层（大模型输入解析）"

    def ready(self):
        # 触发各子 agent 注册（子包 __init__ 注册单例与工具）后做启动 fail-fast 校验：
        # 注册表 / AGENT_CHOICES / 工具权限 / allowed_models 任何不一致启动即报错（plan §5）
        from apps.agent.agents import lead, llm_param, planner, review, vlm_vector  # noqa: F401
        from apps.agent.agents import validate_registry

        validate_registry()

        # 审核闭环信号（plan §10.2）：任务 SUCCESS 自动入队审核（REVIEW_TASK_HOOK 守卫）
        from apps.agent.tasks import review as review_tasks  # noqa: F401,E402
        review_tasks.register_signals()
