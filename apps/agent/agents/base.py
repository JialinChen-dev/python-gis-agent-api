"""BaseAgent：工具装配（按权限过滤）/ 模型绑定 / 通用工具循环引擎 / tool_choice 钩子。

plan §7 步骤 3：公共循环引擎抽自原 `service._run_tool_loop`，tool_choice / 结束条件
钩子保留给 vlm_vector（finalize 收敛）。§8.3 将在此骨架上细化模板方法
（cache → build_messages → build_tools → run_tool_loop → _finalize_result）。

`run_tool_loop` 为通用驱动骨架，子类通过钩子注入差异：
- `chat_func(messages, tools, tool_choice, step) -> message`：文本/视觉 LLM 调用
  （param 用 util.llm_client.chat_completion；vector 用 util.vision.vision_chat +
  provider 拒收 tool_choice 时降级 auto 重试）；
- `build_tools(step) -> list[dict]`：本轮可用工具声明；
- `handle_tool_calls(tool_calls, messages, step) -> bool`：分发一轮工具调用，
  返回 True 提前结束循环（如 extract_params 成功 / finalize_polygon 收敛）；
- `on_no_tool_calls(msg, messages, step) -> bool`：无工具调用时的处理，
  返回 True 结束循环（param 用）；返回 False 追加提示继续（vector 用）；
- `choose_tool_choice(step)`：tool_choice 钩子（vector 末轮指定 finalize_polygon 兜底）。

红线：`LlmCancelled` 不被熔断吞掉（原 bbox_agent.py:412 模式）——本引擎每轮
cancel_check 命中即上抛，由上层转为 cancelled 响应。
"""
import logging

from ..tools import get_tools_for_agent
from ..util.llm_client import LlmCancelled

logger = logging.getLogger(__name__)


class BaseAgent:
    name: str = "base"
    description: str = ""
    max_steps: int = 5
    model: str = None
    tool_names: tuple[str, ...] = ()

    def __init__(self):
        # 注册期权限过滤：只装配 allowed_agents 含本 agent 的工具
        self._tools = get_tools_for_agent(self.name)

    @property
    def tools(self):
        return self._tools

    # ---------------- 工具循环消息工具 ----------------
    @staticmethod
    def _assistant(tc):
        return {"role": "assistant", "content": None, "tool_calls": [tc]}

    @staticmethod
    def _tool_result(tc, content):
        return {"role": "tool", "tool_call_id": tc.get("id", ""), "content": content}

    # ---------------- 通用工具循环引擎 ----------------
    def run_tool_loop(self, messages, *, chat_func, build_tools, handle_tool_calls,
                      on_no_tool_calls=None, choose_tool_choice=None,
                      max_steps=None, cancel_check=None) -> int:
        """通用工具循环引擎（模板骨架），返回实际执行的轮数。

        每轮：cancel_check → build_tools → chat_func → 分发 tool_calls；
        分发返回 True 提前结束；无工具调用时按 on_no_tool_calls 决定结束或继续。
        """
        max_steps = max_steps or self.max_steps
        step = 0
        for step in range(1, max_steps + 1):
            if cancel_check is not None and cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
            tools = build_tools(step)
            choice = choose_tool_choice(step) if choose_tool_choice else "auto"
            msg = chat_func(messages, tools, choice, step)
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                if on_no_tool_calls is None or on_no_tool_calls(msg, messages, step):
                    break
                continue
            if handle_tool_calls(tool_calls, messages, step):
                break
        return step
