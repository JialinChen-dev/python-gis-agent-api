"""WorkflowTool 工作流引擎包（docs/WorkflowTool工作流工具方案.md §2/§3）。

- **WORKFLOWS 注册表**（与 AGENTS/TOOLS 同模式）：`register_workflow` /
  `get_workflow` / `workflow_catalog()`（prompt 注入）；
- **预注册 1 条通用多态流水线** `algorithm_pipeline`（12 节点，11 模块通用：
  parse → gate_parse → confirm_params → refine → gate_refine → confirm_refine →
  plan → gate_plan → execute → review → gate_review → report）；其中 4 个
  `decision` 决策门（gate_parse/gate_refine/gate_plan/gate_review）由 Lead 读
  上一节点结果决定继续/回退/转用户——「节点级 Lead 决策」机制（问题 3）；
  旧单模块 `leg_occupy_land_pipeline` 经 `_DEPRECATED_WORKFLOW_MAP`
  映射兼容旧 run_id（新请求不再产生旧 id）；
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

# 旧单模块流水线 → 通用流水线映射（resume/query_workflow 兼容旧 run_id journal）：
# 新请求只产生 algorithm_pipeline，不再预注册 leg_occupy_land_pipeline。
_DEPRECATED_WORKFLOW_MAP = {
    "leg_occupy_land_pipeline": "algorithm_pipeline",
}


def register_workflow(spec) -> str:
    """注册 workflow（重名即抛，启动 fail-fast，杜绝静默覆盖）；返回 workflow_id。"""
    compiled = compile_workflow(spec)
    wf_id = compiled["id"]
    if wf_id in WORKFLOWS:
        raise RuntimeError(f"重复注册 workflow {wf_id}")
    WORKFLOWS[wf_id] = compiled
    return wf_id


def get_workflow(workflow_id):
    wf = WORKFLOWS.get(workflow_id)
    if wf is None:
        target = _DEPRECATED_WORKFLOW_MAP.get(workflow_id)
        if target and target in WORKFLOWS:
            return WORKFLOWS[target]
    return wf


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
    """预注册一条通用多态流水线 algorithm_pipeline（11 模块通用，12 节点）。

    顺序：参数提取 → [gate_parse] → 参数确认★ → VLM 参照面精修 → [gate_refine] →
    精修面确认★ → planner 路由参数 → [gate_plan] → 算法执行 → 结果审核 →
    [gate_review] → 生成报告。★=经 Lead 弹窗向用户确认后才继续（确认纪律）；
    [gate_*]=Lead 决策门（节点级决策，可回退 predecessor 重跑）。

    - 模块：主要由 llm_param（param）锁定；planner 只做**路由参数**（algo/min_polygon/
      波段等白名单）+ parse 未产出模块时缺省选模块（execute module_fallback 兜底）；
    - 审核/报告为同步节点（按 task_id 幂等复用 run_task_review_impl /
      run_task_report_impl）；execute 打 _workflow_run_id 标记 → 信号链免双跑。
    """
    register_workflow({
        "id": "algorithm_pipeline",
        "name": "AI 工作流（通用算法流水线）",
        "description": "对话解析参数 → 参数确认 → VLM 参照面精修与确认 → 影像参数规划"
                       " → 算法执行 → 结果审核 → 生成报告（11 模块通用）",
        "input_schema": {
            "type": "object",
            "properties": {
                "requirement": {"type": "string",
                                "description": "用户检测需求原文（传给参数提取）"},
                "refine_enabled": {
                    "type": "boolean",
                    "description": "是否启用 VLM 参照矢量面精修（默认 true）",
                },
                "module": {"type": "string",
                           "description": "模块提示候选（最终以 llm_param 解析锁定为准）"},
                "files": {"type": "array",
                          "description": "输入文件列表（v1 仅单 TIF，经 tif_path 注入）"},
            },
            "required": ["requirement"],
        },
        "nodes": [
            # 1) 参数提取：llm_param 单轮提取（§12.2 形态，不进对话历史）；
            #    模块主要由 param 锁定（inputs.module 仅作候选提示）。
            {"id": "parse", "type": "agent", "agent": "llm_param",
             "label": "参数提取",
             "inputs": {
                 "message": {"var": "inputs.requirement"},
                 "module": {"var": "inputs.module"},
             }},
            # 1.5) 参数提取决策门★：Lead 读 parse 结果（模块/参数/降级），决定继续、
            #     回退 parse（带 feedback 改参）或转用户确认（§12.6 节点级决策）。
            {"id": "gate_parse", "type": "decision",
             "label": "Lead 决策：参数提取",
             "after": "parse",
             "targets": ["parse"],
             "max_retry": 2,
             "questions": ["参数模块/参数是否可信？低置信度或缺必填 → 回退 parse 重新提取"]},
            # 2) 参数确认★：模块 + 参数摘要经 Lead 弹窗（on_reject=degrade；
            #    重新提取→feedback 降级继续）。
            {"id": "confirm_params", "type": "confirm",
             "label": "参数确认",
             "question_template": "参数提取完成，请确认以下参数（模块 + 参数）；"
                                  "有异议可输入修正意见重新提取",
             "choices": ["确认继续", "重新提取"],
             "on_reject": "degrade",
             "inputs": {
                 "module": {"var": "parse.module"},
                 "params": {"var": "parse.params"},
             }},
            # 3) 参照面精修：仅当用户开启 + 模块有参照矢量 + 有 TIF 才执行
            #    （否则跳过；workflow 内传 confirm_handler=None，内部文本弹窗收口给
            #    confirm_refine 预览弹窗，防双弹窗）。
            {"id": "refine", "type": "agent", "agent": "vlm_vector",
             "label": "参照面精修",
             "if": "inputs.refine_enabled",
             "inputs": {
                 "module": {"var": "parse.module"},
                 "province": {"var": "parse.params.province"},
                 "area_name": {"var": "parse.params.area_name"},
                 "intent_text": {"var": "inputs.requirement"},
             }},
            # 3.5) 精修决策门★：Lead 读 refine（降级/空产出/from-scratch 存疑），决定
            #     回退 refine（带「补勾画什么」feedback，服务无参照从零勾画）或接受继续。
            {"id": "gate_refine", "type": "decision",
             "label": "Lead 决策：参照面精修",
             "after": "refine",
             "targets": ["refine"],
             "max_retry": 2,
             "if": "inputs.refine_enabled",
             "questions": ["精修/勾画是否可接受？降级或空产出存疑 → 回退 refine 补充勾画说明"]},
            # 4) 精修面确认★：content_source=refine 取 orig/refined_render 预览图 +
            #    面数/置信度，Lead 弹窗并排对比；拒绝带补充指令 → 有界重跑 refine
            #    （retry_max=2）再确认；无精修结果则跳过确认不阻塞。
            {"id": "confirm_refine", "type": "confirm",
             "label": "精修面确认",
             "question_template": "VLM 参照面勾画完成，请对比原面 / 精修面后确认；"
                                  "不满意可输入补充指令重新精修",
             "choices": ["确认使用精修面", "重新精修"],
             "on_reject": "degrade",
             "content_source": "refine",
             "retry_agent": "refine",
             "retry_max": 2,
             "inputs": {"module": {"var": "parse.module"}}},
            # 5) 影像参数规划：planner 路由参数（白名单 §9.6），消费 confirm_refine
            #    已确认区域信号（refine_result）；parse 无模块时缺省选模块。
            {"id": "plan", "type": "agent", "agent": "planner",
             "label": "影像参数规划",
             "inputs": {
                 "module": {"var": "parse.module"},
                 "params": {"var": "parse.params"},
                 "instruction": "plan",
                 # §3.1 planner 感知用户原始需求：用户明确指定算法/参数时以用户为准
                 "intent_text": {"var": "inputs.requirement"},
                 # 已确认精修区域（仅 approved 面；拒绝/降级为 None）
                 "refine_result": {"var": "confirm_refine"},
             }},
            # 5.5) 规划决策门★：Lead 读 plan（模型/参数/降级），决定继续、回退 plan
            #     或转用户；规划降级（如跳过）时补拍板。
            {"id": "gate_plan", "type": "decision",
             "label": "Lead 决策：影像参数规划",
             "after": "plan",
             "targets": ["plan"],
             "max_retry": 2,
             "questions": ["规划参数/降级可信？低置信或无规划 → 回退 plan 重启规划"]},
            # 6) 算法执行：LLM 参数 + 规划值合并（规划优先）→ 建任务入队；
            #    模块 = parse.module（parse 已锁则绝不变更）；parse 无模块 → plan.module
            #    （planner 缺省选择）兜底；refine_vector 仅 confirm_refine approved 注入。
            {"id": "execute", "type": "task",
             "label": "算法执行",
             "params": {
                 "module": {"var": "parse.module"},
                 "module_fallback": {"var": "plan.module"},
                 "params": {"var": "parse.params"},
                 "plan_params": {"var": "plan.plan_params"},
                 "refine_vector": {"var": "confirm_refine.refined_polygons"},
                 "_confirm": {"var": "confirm_refine"},
             }},
            # 7) 结果审核：轮询任务终态 → 同步幂等复跑审核（复用信号链实现；
            #    带 _workflow_run_id 标记任务信号链会跳过，故此处负责）。
            #    auto_rerun=False：审核节点只做 L0 规则 + VLM 判向并落 review_data，
            #    不达标置 PENDING_REVIEW（绝不自动建子任务重跑、绝不占位符 bbox 自写
            #    参数重跑）；是否重跑、改什么参数统一由下一个 gate_review 决策门
            #    （Lead 提建议 + 预算耗尽转用户定夺）裁决。
            {"id": "review", "type": "review",
             "label": "结果审核",
             "task_id_ref": "execute.task_id",
             "auto_rerun": False},
            # 7.5) 审核决策门★：Lead 读 review 结论（未达标/失败），决定回退 execute/plan/refine
            #     改参重跑，或回退 refine 补勾画；可带 params_delta 覆盖参数防空转。
            {"id": "gate_review", "type": "decision",
             "label": "Lead 决策：结果审核",
             "after": "review",
             "targets": ["execute", "plan", "refine"],
             "max_retry": 2,
             "questions": ["审核未达标时是否回退 execute/plan/refine 改参重跑？"]},
            # 8) 生成报告：审核终态门控（REVIEWED / 无 review_data 的 SUCCESS）→
            #    同步幂等生成（复用 run_task_report_impl）。
            {"id": "report", "type": "report",
             "label": "生成报告",
             "task_id_ref": "execute.task_id"},
        ],
    })


register_default_workflows()

__all__ = [
    "WORKFLOWS", "_DEPRECATED_WORKFLOW_MAP",
    "register_workflow", "get_workflow", "workflow_catalog",
    "journal", "nodes", "resume", "runtime", "states",
]
