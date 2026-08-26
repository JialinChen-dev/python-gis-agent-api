"""Workflow 描述校验 + 目录生成（docs/WorkflowTool工作流工具方案.md §3）。

v1 手写注册：WORKFLOWS 注册表在包 `__init__.py`（与 AGENTS/TOOLS 同模式）；
本模块负责：

- `validate_workflow(spec)`：整体校验（id/name/description/nodes/input_schema），
  非法抛 ValueError（含具体原因，启动 fail-fast 可读）；
- `compile_workflow(spec)`：校验 + 编译节点为节点对象（AgentNode/TaskNode）；
- `validate_inputs(input_schema, inputs)`：按 input_schema 校验 start_workflow 的
  inputs（注册表白名单之后的第二道防线，防模型伪造/缺参），返回错误文案或 None。

结构预留：后续可从模块 schema 编译流水线（模块 schema → 节点链），本模块保留
`compile_from_schema` 命名空间（v1 不实现）。
"""
import logging

from .nodes import build_node

logger = logging.getLogger(__name__)


def validate_workflow(spec: dict) -> dict:
    """校验并规范化 Workflow 描述；非法抛 ValueError。"""
    if not isinstance(spec, dict):
        raise ValueError("workflow 描述必须是 dict")
    wf_id = spec.get("id")
    if not wf_id or not isinstance(wf_id, str) or not wf_id.strip():
        raise ValueError("workflow 缺少合法的 id（非空字符串）")
    name = spec.get("name")
    if not name or not isinstance(name, str) or not name.strip():
        raise ValueError(f"workflow {wf_id}: 缺少合法的 name")
    nodes = spec.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError(f"workflow {wf_id}: nodes 必须是非空列表")
    if len(nodes) > _MAX_NODES:
        raise ValueError(f"workflow {wf_id}: 节点数超上限（{_MAX_NODES}）")
    seen = []
    built = []
    for n in nodes:
        node = build_node(n)  # 校验单个节点（非法抛 ValueError）
        if node.id in seen:
            raise ValueError(f"workflow {wf_id}: 节点 id 重复「{node.id}」")
        seen.append(node.id)
        built.append(node)
    # 跨节点引用校验：confirm 的 content_source/retry_agent、decision 的 after/targets
    # 须指向本 workflow 已声明节点（防止 gate 回退/读取到不存在的节点）。
    seen_set = set(seen)
    for node in built:
        if getattr(node, "type", None) not in ("confirm", "decision"):
            continue
        refs = ("content_source", "retry_agent") if node.type == "confirm" \
            else ("after", *(f"target#{t}" for t in (node.targets or [])))
        for ref in refs:
            rid = (
                getattr(node, "after", None)
                if node.type == "decision" and ref == "after"
                else (ref.split("#", 1)[1] if ref.startswith("target#") else getattr(node, ref, None))
            )
            if rid and rid not in seen_set:
                raise ValueError(
                    f"workflow {wf_id}: {node.type} 节点「{node.id}」的 {ref} "
                    f"引用未知节点 {rid!r}"
                )
    input_schema = spec.get("input_schema") or {"type": "object", "properties": {}}
    if not isinstance(input_schema, dict) or input_schema.get("type") != "object":
        raise ValueError(f"workflow {wf_id}: input_schema 须为 object 类型 JSON Schema")
    return {
        "id": wf_id,
        "name": name,
        "description": spec.get("description") or "",
        "input_schema": input_schema,
    }


# v1 顺序链式上限（防模型注入超大 workflow / 异常循环）
_MAX_NODES = 16


def compile_workflow(spec: dict) -> dict:
    """校验 + 编译：返回 {id, name, description, input_schema, nodes:[BaseNode]}。"""
    validated = validate_workflow(spec)
    validated["nodes"] = [build_node(n) for n in spec["nodes"]]
    return validated


# ---------------- input_schema 校验（start_workflow 第二道防线）----------------
_TYPES = ("string", "number", "integer", "boolean")


def validate_inputs(input_schema: dict, inputs: dict) -> str | None:
    """按 input_schema 校验 inputs；合法返回 None，否则返回错误文案。

    宽松校验（v1）：required 必填 + 顶层字段类型（string/number/integer/boolean）
    粗略匹配；不认识的字段忽略（供下游节点/条件判定使用，不阻断）。
    """
    schema = input_schema or {}
    properties = schema.get("properties") or {}
    if not isinstance(properties, dict):
        return "input_schema 非法（properties 缺失）"
    if not isinstance(inputs, dict):
        return "inputs 必须是对象"
    for req in schema.get("required") or []:
        if req not in inputs or inputs.get(req) in (None, ""):
            return f"缺少必填输入字段「{req}」"
    for key, value in inputs.items():
        meta = properties.get(key)
        if not isinstance(meta, dict):
            continue  # 未声明字段放行（供条件/下游使用）
        expected = meta.get("type")
        if expected and expected in _TYPES and value is not None:
            if expected == "string" and not isinstance(value, str):
                return f"输入字段「{key}」须为字符串"
            if expected == "boolean" and not isinstance(value, bool):
                return f"输入字段「{key}」须为布尔值"
            if expected in ("number", "integer") and not isinstance(value, (int, float)):
                return f"输入字段「{key}」须为数字"
    return None


# 预留：从模块 schema 编译流水线（v1 不实现，避免误导）
def compile_from_schema(module_key: str) -> dict:  # pragma: no cover - 预留接口
    raise NotImplementedError("模块 schema 自动编译流水线为后续版本，v1 使用手写注册")


__all__ = [
    "validate_workflow", "compile_workflow", "validate_inputs", "compile_from_schema",
]
