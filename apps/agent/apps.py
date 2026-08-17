from django.apps import AppConfig


class LlmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.agent"
    label = "llm"
    verbose_name = "智能体层（大模型输入解析）"
