"""TOOLS 注册表（唯一事实源）+ 权限过滤。

- `register_tool`：各 agent 在 `__init__.py` 装配时注册自己的工具（数据经构造注入）；
- `get_tool(name)` / `get_tools_for_agent(agent_name)`：按名取工具 / 按权限过滤取工具；
- **注册期过滤**：`get_tools_for_agent(name)` 只返回 `allowed_agents` 含该 agent 的工具
  —— param agent 拿不到 `add_feature` 等矢量工具，vector agent 拿不到 `select_module`
  等搜索工具（plan §4）。

启动 fail-fast 校验在 `AppConfig.ready()`（agents.validate_registry），这里只做
注册表基础设施。分层依赖规则：`tools/` 禁止反向依赖 `agents/`。

工具实例的构造与注册由各 agent 子包完成（`agents/llm_param/__init__.py` 注册
6 个 param 工具、`agents/vlm_vector/__init__.py` 注册 5 个 vector 工具），
本包不主动 import 子工具模块，避免装配顺序耦合。
"""
from .base import Tool

TOOLS: dict[str, Tool] = {}


def register_tool(tool):
    """注册工具；重名即抛（启动 fail-fast，杜绝静默覆盖）。"""
    if tool.name in TOOLS:
        raise RuntimeError(f"重复注册工具 {tool.name}")
    TOOLS[tool.name] = tool


def get_tool(name):
    return TOOLS.get(name)


def get_tools_for_agent(agent_name):
    """注册期权限过滤：只返回 allowed_agents 含该 agent 的工具。"""
    return [t for t in TOOLS.values() if agent_name in t.allowed_agents]


__all__ = ["Tool", "TOOLS", "register_tool", "get_tool", "get_tools_for_agent"]
