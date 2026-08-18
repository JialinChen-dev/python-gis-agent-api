"""Tool 基类：工具声明（name/description/parameters/allowed_agents/allowed_models）+ 执行（run）。

分层依赖规则（plan §2）：`tools/` 可调 `util/`、`apps/foundation/`，**禁止反向依赖
`agents/`**。因此工具依赖的 agent 侧数据（模块目录 MODULES、schema 生成函数、参数
提取编排）一律经**构造注入**：由装配方（各 agent 的 `__init__.py`）在注册时传入，
本文件与各 *_tools.py 不 import 任何 agents 内部模块。

- `name` / `description` / `parameters`：Function Calling 工具声明；
- `allowed_agents`：可装配本工具的 agent（注册期过滤 `get_tools_for_agent`）；
- `allowed_models`：可调用本工具的模型（None=不限；执行期 `check_model` 校验）；
- `run(args, ctx) -> 可序列化`：执行工具；`ctx` 为调用方注入的每请求可变状态
  （如 selected_module / polys / tif_path），run 可就地修改；
- `spec(ctx)`：转 Function Calling 声明 dict；`parameters`/`description` 支持 Callable
  工厂（用 ctx 现算，供 extract_params 按当前模块动态生成 schema）。
"""
from typing import Callable


class Tool:
    name: str = ""
    description: str | Callable[[dict], str] = ""
    parameters: dict | Callable[[dict], dict] = {}
    allowed_agents: tuple[str, ...] = ()
    allowed_models: tuple[str, ...] | None = None

    def __init__(self, *, name=None, description=None, parameters=None,
                 allowed_agents=None, allowed_models=None):
        if name is not None:
            self.name = name
        if description is not None:
            self.description = description
        if parameters is not None:
            self.parameters = parameters
        if allowed_agents is not None:
            self.allowed_agents = allowed_agents
        if allowed_models is not None:
            self.allowed_models = allowed_models

    def spec(self, ctx=None) -> dict:
        """转 Function Calling 工具声明 dict（description/parameters 支持工厂）。"""
        params = self.parameters(ctx) if callable(self.parameters) else self.parameters
        desc = self.description(ctx) if callable(self.description) else self.description
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": desc,
                "parameters": params,
            },
        }

    def check_model(self, model) -> bool:
        """执行期模型校验：allowed_models 为 None 时不限；否则必须含绑定模型。"""
        if self.allowed_models is None:
            return True
        return model in self.allowed_models

    def run(self, args, ctx):
        raise NotImplementedError
