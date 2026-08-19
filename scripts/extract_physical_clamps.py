# -*- coding: utf-8 -*-
"""P3 规则冷启动脚本：扫描模块物理钳制 → 规则表草案（plan §10.3/§11.1）。

用法：
    python scripts/extract_physical_clamps.py                 # 打印草案
    python scripts/extract_physical_clamps.py --out scripts/review_rules_draft.json

扫描内容（只读，绝不改动业务代码）：
1. **serializer 数值字段边界**（确定性）：apps/api/v1/modules/<m>/serializers.py 中
   IntegerField/FloatField/DecimalField 的 min_value/max_value → 直接可用；
2. **算法物理钳制启发式**（草案）：apps/services/<m>/algorithms/*.py 中与阈值/边界
   相关的数值常量（名称含 threshold/min/max/clamp/limit/range 的赋值与比较），
   仅供人工确认，不直接入库。

输出结构：
    {"serializer_bounds": {module: {field: [min, max]}},
     "algorithm_hints":   {module: {字段名: 命中列表}},
     "note": "人工确认后把 serializer_bounds 增补进 apps/agent/agents/review/rules.py 的 MODULE_PHYSICAL_RANGES"}
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

MODULES = [
    "atmos_trace", "black_water", "clip_connectfunc", "est_ph",
    "forest_land_optics", "leg_ena", "leg_occupy_land", "leg_tsm",
    "sea_ea", "vgt_des", "water_auto",
]

_NUM_FIELDS = ("IntegerField", "FloatField", "DecimalField")


def _const(node):
    """取 ast 常量字面量；非字面量返回 None。"""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = _const(node.operand)
        return -v if isinstance(node.op, ast.USub) and v is not None else v
    return None


def _serializer_bounds(module):
    """解析 serializer 数值字段 min/max（确定性）。"""
    path = BASE / "apps" / "api" / "v1" / "modules" / module / "serializers.py"
    if not path.exists():
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError:
        return {}
    out = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not (isinstance(target, ast.Name) and isinstance(node.value, ast.Call)):
            continue
        call = node.value
        fname = getattr(call.func, "attr", None) or getattr(call.func, "id", "")
        if fname not in _NUM_FIELDS:
            continue
        kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        lo, hi = _const(kwargs.get("min_value")), _const(kwargs.get("max_value"))
        if lo is None and hi is None:
            continue
        out[target.id] = [lo, hi]
    return out


_HINT_RE = re.compile(
    r"(threshold|min_polygon|min_|max_|clamp|limit|range|area|area_min|area_max)"
    r"\s*[:=]\s*(-?\d+(?:\.\d+)?)", re.IGNORECASE,
)


def _algorithm_hints(module):
    """算法文件阈值/边界常量启发式扫描（草案，供人工确认）。"""
    alg_dir = BASE / "apps" / "services" / module / "algorithms"
    if not alg_dir.exists():
        return {}
    hits = {}
    for py in sorted(alg_dir.glob("*.py")):
        try:
            text = py.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for m in _HINT_RE.finditer(text):
            key = m.group(1).lower()
            line_no = text[: m.start()].count("\n") + 1
            hits.setdefault(key, []).append({
                "file": py.name, "line": line_no, "value": float(m.group(2)),
                "snippet": text[max(0, m.start() - 40):m.end() + 20].replace("\n", " ")[:100],
            })
    # 每类取前 10 条，防刷屏
    return {k: v[:10] for k, v in hits.items()}


def main():
    ap = argparse.ArgumentParser(description="扫描算法物理钳制生成审核规则草案（P3）")
    ap.add_argument("--out", default=None, help="输出 JSON 路径（缺省打印）")
    args = ap.parse_args()

    serializer_bounds = {}
    algorithm_hints = {}
    for m in MODULES:
        sb = _serializer_bounds(m)
        if sb:
            serializer_bounds[m] = sb
        ah = _algorithm_hints(m)
        if ah:
            algorithm_hints[m] = ah

    draft = {
        "generated_by": "scripts/extract_physical_clamps.py",
        "note": (
            "人工确认后，把 serializer_bounds（确定性）增补进 "
            "apps/agent/agents/review/rules.py 的 MODULE_PHYSICAL_RANGES；"
            "algorithm_hints 仅作线索，需结合算法代码语义人工核对。"
        ),
        "serializer_bounds": serializer_bounds,
        "algorithm_hints": algorithm_hints,
    }
    text = json.dumps(draft, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"草案已写入 {out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
