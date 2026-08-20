"""WorkflowTool 工作流引擎包（docs/WorkflowTool工作流工具方案.md §2/§3）。

- **WORKFLOWS 注册表**（与 AGENTS/TOOLS 同模式）：`register_workflow` /
  `get_workflow` / `workflow_catalog()`（prompt 注入）；
- **v1 预注册 1 条端到端流水线** `leg_occupy_land_pipeline`（链路最全：
  parse → refine → plan → execute，审核由任务 SUCCESS 信号链自动闭环，非流水线节点）；
- **分层合规**（方案 §2）：本包可调 `tools/`、`util/`、`apps/foundation/`、
  agents 注册表（get_agent）；执行引擎放 `workflow/` 而非 `tools/`（runtime 需调
  `delegate_to_agent_executor`），`tools/workflow_tools.py` 只放声明 + executor 注入。

子模块：states（状态）/ nodes（节点类型）/ compiler（校验+目录）/ journal（磁盘
journal）/ runtime（执行引擎）/ resume（恢复+缓存判定）。
"""
from . import journal, nodes, resume, runtime, states  # noqa: F401
from .compiler import (  # noqa: F401
    compile_from_schema,
    compile_workflow,
    validate_inputs,
    validate_workflow,
)

WORKFLOWS: dict = {}


def register_workflow(spec) -> str:
    """注册 workflow（重名即抛，启动 fail-fast，杜绝静默覆盖）；返回 workflow_id。"""
    compiled = compile_workflow(spec)
    wf_id = compiled["id"]
    if wf_id in WORKFLOWS:
        raise RuntimeError(f"重复注册 workflow {wf_id}")
    WORKFLOWS[wf_id] = compiled
    return wf_id


def get_workflow(workflow_id):
    return WORKFLOWS.get(workflow_id)


def workflow_catalog() -> list:
    """可执行流水线目录（供 Lead prompt 注入）：id/name/description/input_schema 精简版。"""
    return [
        {
            "id": w["id"],
            "name": w["name"],
            "description": w["description"],
            "input_schema": w["input_schema"],
        }
        for w in WORKFLOWS.values()
    ]


def register_default_workflows():
    """v1 预注册：leg_occupy_land_pipeline（parse+refine+plan+execute 全链路）。

    审核不在节点链内：算法任务 SUCCESS 后由 Celery 信号链自动审核（REVIEW_TASK_HOOK），
    Lead 感知阶段可 query_task 读取审核摘要——与方案 §1.1「固定流水线」边界一致。
    """
    register_workflow({
        "id": "leg_occupy_land_pipeline",
        "name": "林地占用检测全流程",
        "description": "对话解析参数 → VLM 参照面精修 → 影像参数规划 → 算法执行（自动审核闭环）",
        "input_schema": {
            "type": "object",
            "properties": {
                "province": {"type": "string", "description": "省份（如：湖南省）"},
                "area_name": {"type": "string", "description": "区域名称（如：XX县）"},
                "requirement": {"type": "string", "description": "用户检测需求原文（传给参数提取）"},
                "refine_enabled": {
                    "type": "boolean",
                    "description": "是否启用 VLM 参照矢量面精修（默认 true）",
                },
            },
            "required": ["requirement"],
        },
        "nodes": [
            # 1) 参数提取：llm_param 单轮提取（§12.2 形态，不进对话历史）
            {"id": "parse", "type": "agent", "agent": "llm_param",
             "inputs": {"message": {"var": "inputs.requirement"}}},
            # 2) 参照面精修：仅当用户开启精修时执行（条件不满足 → 跳过）
            {"id": "refine", "type": "agent", "agent": "vlm_vector",
             "if": "inputs.refine_enabled",
             "inputs": {
                 "module": {"var": "parse.module"},
                 "province": {"var": "parse.params.province"},
                 "area_name": {"var": "parse.params.area_name"},
                 "intent_text": {"var": "inputs.requirement"},
             }},
            # 3) 影像驱动参数规划：感知影像元数据/直方图/历史任务（白名单 §9.6）
            {"id": "plan", "type": "agent", "agent": "planner",
             "inputs": {
                 "module": {"var": "parse.module"},
                 "params": {"var": "parse.params"},
                 "instruction": "plan",
                 # §3.1 planner 感知用户原始需求：用户明确指定算法/参数时以用户为准
                 "intent_text": {"var": "inputs.requirement"},
             }},
            # 4) 算法执行：LLM 参数 + 规划值合并（规划优先）→ 建任务入队
            {"id": "execute", "type": "task", "module": "leg_occupy_land",
             "params": {
                 "module": {"var": "parse.module"},
                 "params": {"var": "parse.params"},
                 "plan_params": {"var": "plan.plan_params"},
                 "refine_vector": {"var": "refine.refined_polygons"},
             }},
        ],
    })


register_default_workflows()

__all__ = [
    "WORKFLOWS", "register_workflow", "get_workflow", "workflow_catalog",
    "journal", "nodes", "resume", "runtime", "states",
]
