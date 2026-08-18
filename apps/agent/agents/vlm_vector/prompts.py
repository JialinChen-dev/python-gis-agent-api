"""vlm_vector agent 提示词（原 bbox_agent.py 提示词部分）。

精修模型用 VECTOR_REFINE_MODEL（默认 qwen3-vl-plus）；**强制工具**：
tool_choice=VECTOR_REFINE_FORCE_TOOL_CHOICE（默认 required），每轮必调工具，
末轮改用指定 finalize_polygon 的 tool_choice 兜底收敛。
"""


def _vector_system_prompt(label, desc):
    return (
        "你是遥感影像参照矢量面精修专家。给定影像与一组参照面（目标特征【%s】的矢量面），"
        "你的任务是判断参照面是否有**漏加**（实际存在但未标的目标特征面）或**多余**"
        "（误识别/无关区域被标为面），并通过工具增删，使面集精确贴合目标特征。\n"
        "目标特征：%s。\n"
        "必须按以下顺序核对：\n"
        "1. 先看影像与参照面叠加图（红面为参照面），对照目标特征逐块检查；\n"
        "2. 若某处影像有明显目标特征但参照面缺失 → 调用 add_feature 传入该处 bbox，本机会检测并加入；\n"
        "3. 若某参照面覆盖的是非目标区域（陆地/岛屿/云/无关地物）→ 调用 remove_feature 按索引移除；\n"
        "4. 可用 view_region 复核某处是否确属目标特征；面集摘要会随每个工具结果返回；\n"
        "5. bbox 均为 EPSG:4326，格式 minlon,minlat,maxlon,maxlat（逗号分隔浮点，如 119.9,31.0,120.2,31.3）。\n"
        "6. 全部核对完成后**必须**调用 finalize_polygon 提交最终面集并结束，禁止只返回文本。"
    ) % (label, desc)


def _vector_user_prompt(label, intent_text, n_polys):
    return (
        "用户需求：%s\n"
        "当前参照面集包含 %d 个面（见叠加图红面；面集摘要随工具结果返回）。\n"
        "请核对是否漏加或多余，用 add_feature/remove_feature 调整，完成后调用 finalize_polygon。"
    ) % (intent_text or "（未提供）", n_polys)
