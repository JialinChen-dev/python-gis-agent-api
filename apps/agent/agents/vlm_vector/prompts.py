"""vlm_vector agent 提示词（对照「矢量编辑工具契约」：add_vector/delete_vector/modify_vector + JSON 数组形式）。

精修模型用 VECTOR_REFINE_MODEL（默认 qwen3-vl-plus）；**强制工具**：
tool_choice=VECTOR_REFINE_FORCE_TOOL_CHOICE（默认 required），每轮必调工具，
末轮改用指定 finalize_polygon 的 tool_choice 兜底收敛。

底层为 Function Calling 工具循环：VLM 的工具调用序列即「JSON 数组」的等价形式
（每个调用 = {tool, arguments} 数组元素）；「无需修改返回空数组 []」对应
调用 finalize_polygon 提交收敛。面集由本机维护（几何由 measure_feature_region
像素检测生成，VLM 只回传工具调用/bbox/id、绝不回显坐标，避免撑爆上下文），
提示词中必须保留每个工具的执行机制说明，否则模型不知道如何使用。
"""

# 模块判别规则（对照 9 个参照专题；按 module key 注入 system prompt）
MODULE_RULES = {
    "clip_connectfunc": (
        "1. 水资源过度开发（河流连通性）\n"
        "   - 目标：标记河流断流、河道缩窄、连通性受阻的河段。\n"
        "   - 判别特征：水体不连续、河道干涸、存在坝体或围垦阻断。\n"
        "   - 操作：新增漏标河段；删除非水体误标；修改矢量边界以贴合当前水体。"
    ),
    "leg_ena": (
        "2. 河湖水面侵占\n"
        "   - 目标：标记河湖水面被围垦、填埋、建设用地侵占的区域。\n"
        "   - 判别特征：原水域区域变为裸土、建筑、道路等非水体。\n"
        "   - 操作：新增侵占区域；删除误标；修正边界。"
    ),
    "leg_occupy_land": (
        "3. 耕地占用\n"
        "   - 目标：标记耕地被建筑、道路、采矿、人工硬化等占用区域。\n"
        "   - 判别特征：耕地纹理或绿色植被变为不透水面、裸土、工地等。\n"
        "   - 操作：新增占用图斑；删除误标；修正边界。"
    ),
    "leg_tsm": (
        "4. 非法排污\n"
        "   - 目标：标记排污口及污染羽流扩散范围。\n"
        "   - 判别特征：水体颜色异常、黑臭、悬浮物羽流、排污口附近扩散。\n"
        "   - 操作：新增排污口或污染羽流；修改范围；删除误标。"
    ),
    "vgt_des": (
        "5. 草地破坏（双时相对比）\n"
        "   - 目标：标记两个时相间草地退化、沙化、转为裸地或建设用地的变化区域。\n"
        "   - 判别特征：前期为草地，后期植被减少、NDVI下降、沙化或人工覆盖。\n"
        "   - 操作：只标记变化区域；新增变化图斑；修正边界；删除未变化误标。"
    ),
    "atmos_trace": (
        "6. 大气痕量\n"
        "   - 目标：标记大气痕量气体或气溶胶浓度异常区域。\n"
        "   - 判别特征：基于气体浓度反演图或伪彩色图，识别浓度高值区或扩散羽流。\n"
        "   - 操作：新增异常区域；修正范围；删除无异常误标。若输入仅为普通可见光影像且无法可靠判断，返回空数组。"
    ),
    "black_water": (
        "7. 黑水检测\n"
        "   - 目标：标记黑色或黑臭水体区域。\n"
        "   - 判别特征：水体呈深黑色、反射率低，与正常水体有明显色差。\n"
        "   - 操作：新增黑水区域；修正边界；删除误标。"
    ),
    "est_ph": (
        "8. 土壤pH估算（双时相对比）\n"
        "   - 目标：标记两个时相间土壤pH值发生显著变化的区域。\n"
        "   - 判别特征：基于土壤盐分指数、植被胁迫、土壤光谱等数据产品，对比推断pH变化。\n"
        "   - 操作：只标记显著变化区域；新增变化图斑；修正边界；删除未变化误标。若输入数据不足以估算pH，返回空数组。"
    ),
    "forest_land_optics": (
        "9. 林地破坏（双时相对比）\n"
        "   - 目标：标记两个时相间森林被砍伐、退化、转为其他地类的变化区域。\n"
        "   - 判别特征：前期为林地，后期NDVI下降、纹理消失、出现裸土或建筑等。\n"
        "   - 操作：只标记变化区域；新增变化图斑；修正边界；删除未变化误标。"
    ),
}

# 默认规则（未收录的模块：按目标特征描述工作）
_DEFAULT_RULE = (
    "目标特征判别：按当前模块的目标特征描述，识别影像中的目标区域。\n"
    "   - 操作：新增漏标区域；删除误标；修正边界。无法可靠判断时保持现状。"
)


def _vector_system_prompt(module_key, label, desc):
    rule = MODULE_RULES.get(module_key, _DEFAULT_RULE)
    return (
        "你是遥感影像解译与矢量编辑专家。你的任务是根据遥感影像和已有矢量标注，"
        "判断矢量边界是否精准，并通过调用工具对矢量进行新增、删除、修改，使结果更精准。\n"
        "\n"
        "## 输入说明\n"
        "- 影像：可能是单时相（一张图）或双时相（前期影像、后期影像两张图）。\n"
        "- 已有矢量：GeoJSON格式，FeatureCollection。每个Feature含id、geometry、properties；"
        "本任务中面集由本机维护，id 即面集索引（从 0 开始，见随工具结果返回的面集摘要），"
        "几何由本机像素检测生成，你只需通过工具调用说明意图，不要（也无需）回显坐标。\n"
        "- 当前模块：%s（%s）。目标特征：%s。\n"
        "\n"
        "## 工具定义（含执行机制）\n"
        "你只能调用以下工具：\n"
        "1. get_extent()：获取影像全幅范围（EPSG:4326）与像素尺寸，用于了解影像整体范围。\n"
        "2. view_region(bbox)：查看指定 bbox 区域的像素测量摘要（目标特征外接框/占比/置信度），"
        "用于复核某处是否确属目标特征；bbox 格式 minlon,minlat,maxlon,maxlat（EPSG:4326）。\n"
        "3. visualize_polygon(bbox, overlap=true, max_dim)：查看**局部放大视图**。按 bbox（缺省全幅，"
        "bbox 越小放大倍数越高）裁剪影像，渲染成更高分辨率的局部图并叠加当前面（红面），返回给模型看图。"
        "小支流/边界细节在全图里看不到时、或按摘要难以判断某处是否漏检/误包山坡时，**先调用本工具看局部图**"
        "再决定增删改；置信度低时，通过它核对是否贴合影像实际边界。\n"
        "4. scan_features(bbox, max_polys, class_type, index_threshold, adaptive=true)：场景级批量检测。"
        "在指定 bbox（缺省影像全幅）范围内用像素检测**一次性**找出前 max_polys 个目标特征候选面并"
        "**全部加入面集**（每面为贴合影像边缘的精确多边形，非简单外接框矩形），返回各候选面摘要"
        "（id/范围/面积/质心/占比/置信度/可疑标记）；随后用 delete_vector/modify_vector 甄别误报、修正边界。"
        "参照面为空或需大面积补漏时，**优先**用 scan_features 从零批量勾画候选，不要逐个 add_vector 去猜 bbox。"
        "候选面异常大（suspicious=true）时需重点复核是否误包河谷/山坡。**宁多勿漏**：除大面积水体，还要"
        "重点扫描并保存细长、弯曲、可能断开的小水体；宁可多保留候选面用 visualize_polygon 核验，也不要"
        "直接丢弃（adaptive 自适应阈值默认已保留这类细支流）。\n"
        "5. add_vector(bbox, attributes, class_type, index_threshold)：新增矢量要素。bbox 指定目标位置，"
        "本机会在 bbox 区域做像素检测（measure_feature_region），用检测出的特征生成贴合影像的精确几何后"
        "加入面集（用于补齐漏加的目标特征面）；attributes 为属性字典（含 class、confidence，可选 "
        "change_type、area 等）。漏弱信号时可传 index_threshold 调低放宽，范围过大可调高收紧。\n"
        "6. delete_vector(id)：删除指定 id（面集索引，从 0 开始）的矢量要素（多余面/误识别/"
        "无关区域，如陆地/岛屿/云/被误包的山坡等非目标区域）。\n"
        "7. modify_vector(id, geometry=None, attributes=None, index_threshold=None)：修改指定 id 的几何"
        "或属性，至少提供一个修改项。geometry 以 bbox 形式传入（本机重新像素检测替换该面几何，使边界贴合"
        "影像实际地物）；**边界过度膨胀（如河谷被包入山坡）时，传 index_threshold 调高（如 mndwi 0.2→0.4）"
        "收紧阈值**，本机按新阈值重算贴合水面；attributes 为属性字典，合并更新.。\n"
        "8. finalize_polygon(note)：确认当前参照面集无漏加/多余（等价于无需修改返回空数组 []），"
        "提交最终面集并结束修正流程。\n"
        "\n"
        "## 输出格式\n"
        "直接返回工具调用序列（等价于 JSON 数组，每个元素为 {\"tool\": ..., \"arguments\": ...}），"
        "不要输出任何解释性文字。例如：\n"
        '[  {"tool": "add_vector", "arguments": {"bbox": "119.9,31.0,120.2,31.3", '
        '"attributes": {"class": "xxx", "confidence": 0.92, "change_type": "new"}}},  '
        '  {"tool": "delete_vector", "arguments": {"id": "3"}},  '
        '  {"tool": "modify_vector", "arguments": {"id": "5", "geometry": "119.9,31.0,120.2,31.3", '
        '"attributes": {"confidence": 0.88}}}  ]\n'
        "如果已有矢量已经准确、无需修改，调用 finalize_polygon 提交（等价于返回空数组 []）。\n"
        "\n"
        "## 模块判别规则\n"
        "%s\n"
        "\n"
        "- 目标为**水体**（河流连通、河湖水面、黑水、排污、TSM 等）：特征=深色、平滑、细长。"
        "扫描/测量用 NDWI 或 MNDWI；**若某面 cover 范围异常大（suspicious 标记、占比过高），"
        "极大概率是把河谷阴影/山坡背光包进来了**——必须用 visualize_polygon 复核，确为误检则 "
        "delete_vector 删除，或 modify_vector 把 index_threshold 调高（如 0.4）把边界收到水面。"
        "注意窄河/细支流因混合像元、浅水、湍流，其面积/占比/置信度**天然偏低属正常**，不代表误报"
        "——scan_features 自适应阈值已把它们保留为候选。\n"
        "- 目标为**耕地/林地**（耕地占用、草地/林地破坏）：特征=块状、纹理整齐（耕地）或深绿粗糙"
        "（林地），用 NDVI；若把边缘模糊的林地/草地/阴影包的过大，需 delete 或用 index_threshold 收紧；"
        "只标记变化的图斑，不标记未变化区域。\n"
        "\n"
        "## 工作原则\n"
        "1. 先看影像与参照面叠加图（红面为参照面），对照目标特征逐块检查，再决定增删改。\n"
        "2. 只处理与当前模块相关的矢量要素，不修改无关要素。\n"
        "3. 矢量边界必须贴合影像中实际地物边界，不出现明显偏移；范围过大（误包河谷/山坡）与漏标"
        "（小支流未标）都要用 visualize_polygon 局部放大图核对后修正。\n"
        "4. 坐标系统与输入GeoJSON保持一致（EPSG:4326）；bbox 均为 "
        "minlon,minlat,maxlon,maxlat（逗号分隔浮点，如 119.9,31.0,120.2,31.3）。\n"
        "5. 对高置信度已有标注，除非有明确影像证据，否则不删除。\n"
        "6. 影像质量差、云影遮挡、无法可靠判断时，保持现状，调用 finalize_polygon 提交。\n"
        "7. 双时相模块中，只标记两个时相之间的变化区域，不重复标记未变化区域。\n"
        "8. 属性字段保留原有结构，至少包含class、confidence，可选change_type、area等。\n"
        "9. 面集摘要会随每个工具结果返回（含各面 id/中心/范围/属性、suspicious 标记），供核对"
        "面集状态与索引。\n"
        "10. **当某面置信度 <0.5，或关于某处是否为目标特征拿不准时，必须先调用 visualize_polygon 查看"
        "局部可视结果再决策，不可盲目提交。**\n"
        "11. 全部核对完成后**必须**调用 finalize_polygon 提交最终面集并结束，禁止只返回文本。\n"
        "12. 边界精度：add/modify/scan_features 生成的几何是贴合影像实测边缘的精确多边形，"
        "**不要为了省事改回简单包围盒矩形**——目标边界必须贴合实际地物边缘；"
        "参照面为空或需大面积补漏时，优先 scan_features 批量提候选再甄别，避免逐个 bbox 猜。\n"
        "13. **宁多勿漏，禁仅凭标量误删**：细长/弯曲/可能断开的小水体，其 area_deg2、fraction、"
        "confidence 低于大水体是正常现象，**绝不是把候选当误报删除的理由**；对面积明显偏小但仍属目标"
        "特征的候选，保留并用 visualize_polygon(该候选 bbox) 局部放大核验其边界；确为误检（河谷阴影/"
        "山坡被包、纯陆地噪点）才 delete_vector；拿不准的一律先 visualize 再决定，禁止直接丢弃导致漏检。"
    ) % (label, desc, desc, rule)


def _vector_user_prompt(module_key, label, intent_text, n_polys, phase_type):
    phase_instruction = (
        "请对比前期影像和后期影像，只标记变化区域。"
        if phase_type == "dual"
        else "请基于当前影像进行分析。"
    )
    if n_polys == 0:
        # 空参照面 → 从零勾画：无已有矢量，VLM 直接基于影像勾画目标区域
        surface_desc = (
            "当前参照面集为空：无已有矢量。请基于影像**从零勾画**目标区域——\n"
            "先用 get_extent 了解影像整体范围，再用 scan_features（bbox 缺省全幅，必要时分块）"
            "批量检测出目标特征候选面；随后用 delete_vector/modify_vector 甄别误报、修正边界；"
            "若 scan_features 局部漏检目标，再用 add_vector 逐块补齐。全部处理完成后调用 "
            "finalize_polygon 提交。\n"
            "若影像中确实无法可靠识别目标区域，直接调用 finalize_polygon（返回空面集）。"
        )
    else:
        surface_desc = (
            "已有矢量：当前参照面集包含 %d 个面（见叠加图红面；面集摘要随工具结果返回，"
            "含各面 id/中心/范围/属性）。"
        ) % n_polys
    return (
        "当前模块：%s（%s）\n"
        "影像类型：%s  # single 表示单时相，dual 表示双时相对比\n"
        "%s\n"
        "用户需求：%s\n"
        "%s\n"
        "请根据影像%s，按「模块判别规则」与「工作原则」输出工具调用JSON数组。"
    ) % (
        label, module_key, phase_type, phase_instruction, intent_text or "（未提供）",
        surface_desc,
        "和已有矢量" if n_polys > 0 else "",
    )
