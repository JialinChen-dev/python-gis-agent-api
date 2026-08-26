"""模块目标知识卡（VLM 矢量精修 / Lead 勾画引导 / 决策门共享域数据）。

foundation 层数据表——被 `agents/`（lead、vlm_vector）与 `tools/`（vector_tools）
无反向依赖引入，统一「各模块检测/勾画什么、常见误检、光谱类、收紧提示」语义。

每模块字段：
- label            模块中文名（展示）；
- class_type       光谱类：water/crop/forest（tools 缺省选指数用；None = 无单一指数）；
- what_to_outline  要勾画的目标区域（Lead 告知 vlm「勾画什么」）；
- false_positive   常见误检（pending_visual / scan note 判误检参考）；
- tighten_hint     边界过度膨胀时如何收紧（modify index_threshold 等）；
- outlinable       该模块是否可目视勾画面（False → workflow 守卫维持跳过，防大气/pH 空耗 VLM）；
- rule             模块判别规则散文（渲染进 vlm system prompt，源自原 prompts.py:MODULE_RULES）。

`_DEFAULT_GUIDE` 兜底（未收录模块：按目标特征泛化，outlinable=True 不误跳过）。
用户已核对语义：water_auto=水体范围、atmos_trace=浓度异常/羽流、est_ph=陆地上双时相
pH 变化区（先判陆地再判变化）、sea_ea=**暂不开发 → outlinable=False 维持跳过**；
tighten_hint 等个别字段仍待用户核对可随时修正。
"""
from __future__ import annotations

from typing import Any, Optional

_DEFAULT_RULE = (
    "目标特征判别：按当前模块的目标特征描述，识别影像中的目标区域。\n"
    "   - 操作：新增漏标区域；删除误标；修正边界。无法可靠判断时保持现状。"
)

OUTLINE_GUIDES: dict[str, dict[str, Any]] = {
    "clip_connectfunc": {
        "label": "河流连通域分析",
        "class_type": "water",
        "what_to_outline": "河流断流、河道缩窄、连通性受阻的河段",
        "false_positive": "河谷阴影、山坡背光、坝体或围垦（非连通性问题）",
        "tighten_hint": "范围过大把河谷阴影包入时用 index_threshold 收紧到水面",
        "outlinable": True,
        "rule": (
            "1. 水资源过度开发（河流连通性）\n"
            "   - 目标：标记河流断流、河道缩窄、连通性受阻的河段。\n"
            "   - 判别特征：水体不连续、河道干涸、存在坝体或围垦阻断。\n"
            "   - 操作：新增漏标河段；删除非水体误标；修改矢量边界以贴合当前水体。"
        ),
    },
    "leg_ena": {
        "label": "水面侵占分析",
        "class_type": "water",
        "what_to_outline": "河湖水面被围垦、填埋、建设用地侵占的区域",
        "false_positive": "云影、阴影、岸边湿地（非侵占）",
        "tighten_hint": "范围过大把岸边非侵占区包入时用 index_threshold 收紧到侵占边缘",
        "outlinable": True,
        "rule": (
            "2. 河湖水面侵占\n"
            "   - 目标：标记河湖水面被围垦、填埋、建设用地侵占的区域。\n"
            "   - 判别特征：原水域区域变为裸土、建筑、道路等非水体。\n"
            "   - 操作：新增侵占区域；删除误标；修正边界。"
        ),
    },
    "leg_occupy_land": {
        "label": "耕地侵占分析",
        "class_type": "crop",
        "what_to_outline": "耕地被建筑、道路、采矿、人工硬化等占用图斑",
        "false_positive": "林缘、未耕裸土、阴影（非侵占）",
        "tighten_hint": "边界过度膨胀时用 NDVI backend index_threshold 收紧到硬化边缘",
        "outlinable": True,
        "rule": (
            "3. 耕地占用\n"
            "   - 目标：标记耕地被建筑、道路、采矿、人工硬化等占用区域。\n"
            "   - 判别特征：耕地纹理或绿色植被变为不透水面、裸土、工地等。\n"
            "   - 操作：新增占用图斑；删除误标；修正边界。"
        ),
    },
    "leg_tsm": {
        "label": "悬浮泥沙反演",
        "class_type": "water",
        "what_to_outline": "排污口及污染羽流扩散范围",
        "false_positive": "平流/悬浮物散射、水色差异（非排污）",
        "tighten_hint": "范围过大时用 index_threshold 收紧到羽流核心高强度区",
        "outlinable": True,
        "rule": (
            "4. 非法排污\n"
            "   - 目标：标记排污口及污染羽流扩散范围。\n"
            "   - 判别特征：水体颜色异常、黑臭、悬浮物羽流、排污口附近扩散。\n"
            "   - 操作：新增排污口或污染羽流；修改范围；删除误标。"
        ),
    },
    "vgt_des": {
        "label": "植被退化/沙漠化分析",
        "class_type": "forest",
        "what_to_outline": "两个时相间草地退化、沙化、转为裸地或建设用地的变化区域",
        "false_positive": "阴影、物候差异、地类边界（非变化）",
        "tighten_hint": "边界过大时用 NDVI index_threshold 收紧到实际退化斑块",
        "outlinable": True,
        "rule": (
            "5. 草地破坏（双时相对比）\n"
            "   - 目标：标记两个时相间草地退化、沙化、转为裸地或建设用地的变化区域。\n"
            "   - 判别特征：前期为草地，后期植被减少、NDVI下降、沙化或人工覆盖。\n"
            "   - 操作：只标记变化区域；新增变化图斑；修正边界；删除未变化误标。"
        ),
    },
    "atmos_trace": {
        "label": "大气污染痕迹分析",
        "class_type": None,
        "what_to_outline": "大气痕量气体或气溶胶浓度异常（高值区/扩散羽流）",
        "false_positive": "地形阴影、云影、城市热点（非气体异常）",  # 用户校正
        "tighten_hint": "范围过大时收紧到浓度高值核心区",  # 待用户核对
        "outlinable": True,  # 用户确认：浓度反演图可目视勾画
        "rule": (
            "6. 大气痕量\n"
            "   - 目标：标记大气痕量气体或气溶胶浓度异常区域。\n"
            "   - 判别特征：基于气体浓度反演图或伪彩色图，识别浓度高值区或扩散羽流。\n"
            "   - 操作：新增异常区域；修正范围；删除无异常误标。若输入仅为普通可见光影像且无法可靠判断，返回空数组。"
        ),
    },
    "black_water": {
        "label": "黑臭水体识别",
        "class_type": "water",
        "what_to_outline": "黑色或黑臭水体区域",
        "false_positive": "深色阴影、船影、深水（非黑臭）",
        "tighten_hint": "范围过大时用 index_threshold 收紧到深色水体边缘",
        "outlinable": True,
        "rule": (
            "7. 黑水检测\n"
            "   - 目标：标记黑色或黑臭水体区域。\n"
            "   - 判别特征：水体呈深黑色、反射率低，与正常水体有明显色差。\n"
            "   - 操作：新增黑水区域；修正边界；删除误标。"
        ),
    },
    "est_ph": {
        "label": "土壤 pH 估算",
        "class_type": None,
        "what_to_outline": "陆地区域上两时相间土壤 pH 显著变化的区域（先判陆地，再判双时相 pH 变化，两点都满足才勾画）",
        "false_positive": "海岸/水域像素（非陆地）、季节植被差异、物候、土壤湿度变化（非 pH 变化）",  # 用户校正
        "tighten_hint": "边界过大时收紧到显著变化斑块",  # 待用户核对
        "outlinable": True,  # 用户确认：可目视勾画
        "rule": (
            "8. 土壤pH估算（双时相对比）\n"
            "   - 目标：标记陆地区域上两个时相间土壤pH值发生显著变化的区域。\n"
            "   - 判别特征：**先判陆地区域（排除海岸/水域像素），再在陆地内对比两时相的"
            "土壤盐分指数、植被胁迫、土壤光谱等数据产品推断pH变化**——只有同时落在陆地"
            "且发生pH显著变化的区域才勾画，不勾水边/海岸像素。\n"
            "   - 操作：只标记陆地上显著变化区域；新增变化图斑；修正边界；删除非陆地/"
            "未变化误标。若输入数据不足以估算pH，返回空数组。"
        ),
    },
    "forest_land_optics": {
        "label": "林地光学变化检测",
        "class_type": "forest",
        "what_to_outline": "两个时相间森林被砍伐、退化、转为其他地类的变化区域",
        "false_positive": "林缘、采伐迹地与裸地混淆、阴影",
        "tighten_hint": "边界过大时用 NDVI index_threshold 收紧到真实变化斑块",
        "outlinable": True,
        "rule": (
            "9. 林地破坏（双时相对比）\n"
            "   - 目标：标记两个时相间森林被砍伐、退化、转为其他地类的变化区域。\n"
            "   - 判别特征：前期为林地，后期NDVI下降、纹理消失、出现裸土或建筑等。\n"
            "   - 操作：只标记变化区域；新增变化图斑；修正边界；删除未变化误标。"
        ),
    },
    "water_auto": {
        "label": "水质自动反演",
        "class_type": "water",
        "what_to_outline": "水体范围/水域掩膜（河流湖库水域）",  # 用户确认
        "false_positive": "浅水/泥滩/露滩、云影、周边植被（非水体）",  # 用户核对
        "tighten_hint": "范围内有陆地/泥滩误包时用 index_threshold 收紧到水体边缘",  # 用户核对
        "outlinable": True,  # 用户确认：可目视勾画水域
        "rule": (
            "10. 水质自动反演\n"
            "   - 目标：标记水体范围（水域掩膜）。\n"
            "   - 判别特征：NDWI 提取的连续水体，蓝色/深色低反射。\n"
            "   - 操作：新增漏标水域；删除陆地/浅滩误标；修正边界贴合水面。"
        ),
    },
    # 用户指示：sea_ea（海域要素分析）目前已确认不开发 → outlinable=False 维持 skip，
    # vlm 从零勾画/精修守卫见 runtime._module_outlinable。
    "sea_ea": {
        "label": "海域要素分析",
        "class_type": "water",
        "what_to_outline": "海域要素（水体/滩涂/养殖区/船只等，按用户需求定义目标）",
        "false_positive": "陆地/岛屿误包、波浪纹理、水产养殖网格（非目标要素）",
        "tighten_hint": "边界过大时收紧到目标海域要素边缘",
        "outlinable": False,  # 用户确认：目前不做该模块开发，维持跳过
        "rule": (
            "11. 海域要素分析\n"
            "   - 目标：标记当前交互中指明的海域要素区域。\n"
            "   - 判别特征：按用户/需求指明的海域目标（水体/滩涂/养殖区/船只等）识别。\n"
            "   - 操作：新增目标要素；删除误标；修正边界。无法判定时保持现状。"
        ),
    },
}

# 未收录模块兜底：按当前模块目标特征泛化，outlinable=True 不误跳过
_DEFAULT_GUIDE: dict[str, Any] = {
    "label": None,
    "class_type": None,
    "what_to_outline": "当前模块的目标特征区域",
    "false_positive": "阴影、地物混淆、非目标干扰",
    "tighten_hint": "边界过度膨胀时用 index_threshold 收紧到目标边缘",
    "outlinable": True,
    "rule": _DEFAULT_RULE,
}


def guide(module: Optional[str]) -> dict[str, Any]:
    """取模块知识卡；未收录/空 → _DEFAULT_GUIDE（不抛）。"""
    if not module:
        return dict(_DEFAULT_GUIDE)
    return OUTLINE_GUIDES.get(module) or dict(_DEFAULT_GUIDE)


def class_type(module: Optional[str]) -> Optional[str]:
    """模块默认光谱类（water/crop/forest）；无/未知 → None。"""
    return guide(module).get("class_type")


def module_outlinable(module: Optional[str]) -> bool:
    """模块是否可目视勾画面（False → workflow 守卫维持跳过）。缺省 True。"""
    return bool(guide(module).get("outlinable", True))


def rule_text(module: Optional[str]) -> str:
    """模块判别规则散文（注入 vlm system prompt）。"""
    return guide(module).get("rule") or _DEFAULT_RULE


def outline_instruction(module: Optional[str], intent: Optional[str] = None) -> str:
    """确定性合成「目标勾画说明」：模块要勾画什么 + 用户意图/区域。

    Lead 委派 vlm_vector 时调用，作为最前面的、显式的前置指令注入提示词，
    vlm 据此知道「无参照矢量时该从零勾画什么」。确定性（零额外 LLM 轮次）。
    """
    g = guide(module)
    target = g.get("what_to_outline") or "当前模块的目标特征区域"
    label = g.get("label") or module or "当前模块"
    out = f"【本次要勾画的目标】{label}：{target}。"
    if intent and intent.strip():
        out += f" 用户要求/区域线索：{intent.strip().strip('【】')}"
    else:
        out += " 用户未提供额外限制，按该模块标准目标从影像中识别勾画。"
    out += " 若影像中确实无法可靠识别目标区域，允许 finalize 提交空面集，不要强行勾画不相干地物。"
    return out


def screening_text(module: Optional[str]) -> str:
    """模块感知的「判误检 + 收紧」引导句（pending_visual 注入 / scan·visual note 用）。"""
    g = guide(module)
    false_p = g.get("false_positive") or "阴影、地物混淆"
    tighten = g.get("tighten_hint") or "边界过度膨胀时用 index_threshold 收紧"
    ct = g.get("class_type")
    index_note = "（NDWI/MNDWI）“" if ct == "water" else ("（NDVI）" if ct in ("crop", "forest") else "")
    return (
        f"请结合本图判断：该处是否确为 {g.get('what_to_outline') or '目标特征'}。"
        f"常见误检：{false_p}。判为误检 → delete_vector 删除，或 modify_vector 传更高 "
        f"index_threshold {index_note}收紧边界直到贴合目标边缘；确属目标 → add_vector 补齐或保持。"
        "面积小/占比低多为细长支流或弱目标而非误报，拿不准时先看本局部放大图再判。"
    )


__all__ = [
    "OUTLINE_GUIDES", "guide", "class_type", "module_outlinable", "rule_text",
    "outline_instruction", "screening_text",
]