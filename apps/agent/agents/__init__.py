"""AGENTS 注册表（唯一事实源）：get_agent(name) / get_agents()。

每个子 agent 一个子包，在 `agents/<name>/__init__.py` 中声明并注册单例
（name / model / tool_names / run 入口）。新增 agent 成本 = 新建子包 + 注册一行
（plan §5 checklist），不再改动其他层。

**本模块不 import 任何子包**：`apps.agent.models` 在 Django 加载期 import
`AGENT_CHOICES`，若此处反向导入子包（子包 → util → models）会形成循环导入。
子包注册由 `AppConfig.ready()` 触发（import `agents.llm_param` / `agents.vlm_vector`）。

`AGENT_CHOICES` 说明：Django 4.2 的 Field.choices 不支持 Callable，须在 models.py
import 时确定值。故此处以静态元组列出（即「新增 agent 的第二行」），
`validate_registry()` 会断言 AGENTS 注册表与 AGENT_CHOICES 完全一致，启动即 fail-fast。
"""

AGENTS: dict = {}


# Conversation.agent 字段 choices（与 AGENTS 注册表一致；新增 agent 时同步更新，下同）
AGENT_CHOICES = [
    ("lead", "lead"),
    ("llm_param", "llm_param"),
    ("vlm_vector", "vlm_vector"),
    ("planner", "planner"),
    ("review", "review"),
    ("report", "report"),
]


def register_agent(agent):
    """注册 agent 单例；重名即抛（启动 fail-fast，杜绝静默覆盖）。"""
    if agent.name in AGENTS:
        raise RuntimeError(f"重复注册 agent {agent.name}")
    AGENTS[agent.name] = agent


def get_agent(name):
    return AGENTS.get(name)


def get_agents():
    return list(AGENTS.values())


def validate_registry():
    """AppConfig.ready() 启动 fail-fast 校验（plan §5）。

    任何不一致（choices 与注册表不符 / 工具引用未注册 agent / agent 声明工具缺失 /
    allowed_models 与绑定模型冲突）启动即报错，杜绝 typo 静默失败。
    """
    from ..tools import TOOLS

    # 1. AGENT_CHOICES 与注册表完全一致（新增/移除 agent 必须两处同步）
    registered = set(AGENTS)
    choices = {name for name, _ in AGENT_CHOICES}
    if registered != choices:
        raise RuntimeError(
            "AGENTS 注册表与 AGENT_CHOICES 不一致（新增/移除 agent 需同步 AGENT_CHOICES）："
            f"registered={sorted(registered)}, choices={sorted(choices)}"
        )

    # 2. TOOLS 引用的 agent 必须已注册
    for tool_name, tool in TOOLS.items():
        for an in tool.allowed_agents:
            if an not in AGENTS:
                raise RuntimeError(f"工具 {tool_name} 引用了未注册 agent {an}")

    # 3. agent 声明的工具必须存在于 TOOLS、allowed_agents 含该 agent、模型不冲突、
    #    且实际装配（get_tools_for_agent）与声明一致
    for name, agent in AGENTS.items():
        mounted = {t.name: t for t in agent.tools}
        for tool_name in getattr(agent, "tool_names", ()) or ():
            tool = TOOLS.get(tool_name)
            if tool is None:
                raise RuntimeError(f"agent {name} 声明了未注册工具 {tool_name}")
            if name not in tool.allowed_agents:
                raise RuntimeError(f"工具 {tool_name} 的 allowed_agents 不含 agent {name}")
            if tool.allowed_models is not None and agent.model not in tool.allowed_models:
                raise RuntimeError(
                    f"工具 {tool_name} 的 allowed_models={tool.allowed_models} 与 "
                    f"agent {name} 绑定模型 {agent.model} 冲突"
                )
            if mounted.get(tool_name) is not tool:
                raise RuntimeError(
                    f"agent {name} 实际装配（get_tools_for_agent）与声明 tool_names 不一致：{tool_name}"
                )
