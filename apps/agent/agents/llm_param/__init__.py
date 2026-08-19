"""llm_param agent 子包：注册 param_agent 单例与工具（plan §2/§4/§8.6）。

工具数据（模块目录 MODULES / schema 生成 / 参数提取编排）经**构造注入**——
`tools/` 禁止反向依赖 `agents/`，故此处作为装配方：用本包 schemas/validate/agent
的函数构造工具后注册进 TOOLS 注册表，再创建 agent（BaseAgent 按 allowed_agents
过滤装配工具集）。

`model = settings.LLM_MODEL`（property 惰性读取，各 agent 在自己包内声明模型绑定，
注册表汇总，无需外部 AGENT_MODELS dict）。
"""
from ...tools import register_tool
from ...tools.orchestrator_tools import DelegateToAgentTool, RequestUserConfirmTool
from ...tools.param_tools import (
    DispatchImageTool,
    ExtractParamsTool,
    LookupRefRegionTool,
    LookupRegionTool,
    SearchCatalogTool,
    SelectModuleTool,
)
from .. import register_agent
from .agent import _extract_params, LlmParamAgent
from .orchestrate import build_agents_catalog, delegate_to_agent_executor
from .schemas import MODULES, MODULE_MAP, module_schema


def _register_tools():
    label_of = lambda mkey: MODULE_MAP.get(mkey, {}).get("label", mkey)  # noqa: E731
    tools = (
        SelectModuleTool(modules=MODULES),
        LookupRegionTool(),
        LookupRefRegionTool(),
        ExtractParamsTool(
            schema_provider=module_schema, extractor=_extract_params, label_of=label_of,
        ),
        SearchCatalogTool(),
        DispatchImageTool(modules=MODULES),
        DelegateToAgentTool(
            executor=delegate_to_agent_executor,
            agents_catalog=build_agents_catalog(),
        ),
        RequestUserConfirmTool(
            allowed_agents=["llm_param", "vlm_vector", "planner"],
        ),
    )
    for t in tools:
        register_tool(t)


# 先注册工具，再注册 agent（agent 装配时按权限过滤取工具）
_register_tools()
param_agent = LlmParamAgent()
register_agent(param_agent)
