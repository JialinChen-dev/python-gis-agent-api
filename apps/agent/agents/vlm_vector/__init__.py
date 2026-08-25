"""vlm_vector agent 子包：注册 vector_agent 单例与 7 个 vector 工具（plan §2/§4）。

工具为纯机械执行（几何由 foundation.featuremask 像素检测生成，不依赖任何 agent），
直接构造注册；`model = settings.VECTOR_REFINE_MODEL`（property 惰性读取）。
"""
from ...tools import register_tool
from ...tools.vector_tools import (
    AddVectorTool,
    DeleteVectorTool,
    FinalizePolygonTool,
    GetExtentTool,
    ModifyVectorTool,
    ScanFeaturesTool,
    ViewRegionTool,
    VisualizePolygonTool,
)
from .. import register_agent
from .agent import VlmVectorAgent

# 先注册工具，再注册 agent（agent 装配时按权限过滤取工具）
for _t in (
    GetExtentTool(),
    ViewRegionTool(),
    VisualizePolygonTool(),
    ScanFeaturesTool(),
    AddVectorTool(),
    DeleteVectorTool(),
    ModifyVectorTool(),
    FinalizePolygonTool(),
):
    register_tool(_t)

vector_agent = VlmVectorAgent()
register_agent(vector_agent)
