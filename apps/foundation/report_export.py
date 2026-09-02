# -*- coding: utf-8 -*-
"""Word(.docx) 报告落盘导出（plan §13 报告 Agent 交付扩展）。

把 `result_data["report"]` 的四段式 JSON 渲染成 .docx 字节流并写盘：
- 标题 + 元信息 + 四段结论 + sections 小节 + appendix 附表（Word 表格）+ 结果渲染图；
- 结果图复用 `geo/raster.render_thumbnail`（TIF 缩略图）/ PNG 直读，图片大小有界；
- 单张图失败仅跳过，不阻断整份报告（§13 熔断：报告 JSON 永远不受影响）。

惰性 import python-docx：环境缺依赖时 `build_report_docx_bytes` 返回 None，
调用方（tasks/report.py）优雅降级跳过 result_files 注入。
"""
import logging
import os
from io import BytesIO

logger = logging.getLogger(__name__)

# result_files 中可嵌入 docx 的影像扩展名
_SUPPORTED_IMG_EXT = (".tif", ".tiff", ".png")
# 单图大小上限（与 models.to_dict 的渲染守卫一致，防超大文件撑爆内存/docx）
_MAX_IMG_BYTES = 50 * 1024 * 1024
# 渲染图最长边（与 to_dict render_thumbnail 一致，控制 docx 体积与加载开销）
_RENDER_MAX_SIDE = 1024
# 图片宽度（英寸）
_IMG_WIDTH_INCHES = 5.5


def build_report_docx_bytes(report, task):
    """把 report JSON dict + 任务结果渲染图渲染成 .docx 字节流。

    report 为规范化后的四段式结构（`agents/report/agent.py:_generate` 产出），
    task 为 `TaskResult` 实例（读 module/id/status/result_files）。
    缺 python-docx 或渲染异常返回 None（熔断，调用方忽略即可）。
    """
    try:
        from docx import Document
        from docx.oxml.ns import qn
        from docx.shared import Inches, Pt
    except ImportError:
        logger.warning("python-docx 未安装，Word 报告落盘跳过")
        return None

    report = report or {}
    doc = Document()

    # 中文排版：Normal 样式统一宋体（含 eastAsia 字体映射，否则 Word 可能用默认西文体）
    _setup_chinese_font(doc, qn, Pt)

    _add_title(doc, task)
    _add_metadata(doc, task, report)
    _add_paragraph_section(doc, "一、结论", report.get("summary"))
    _add_paragraph_section(doc, "二、空间描述", report.get("spatial_desc"))
    _add_paragraph_section(doc, "三、置信度", report.get("confidence"))

    # 详细小节
    sections = report.get("sections") or []
    if sections:
        doc.add_heading("四、详细小节", level=1)
        for sec in sections:
            if not isinstance(sec, dict):
                continue
            heading = _to_text(sec.get("heading"))
            content = _to_text(sec.get("content"))
            if heading:
                doc.add_heading(heading, level=2)
            if content:
                doc.add_paragraph(content)

    # 结果渲染图
    img_paths = list(_iter_image_paths(task))
    if img_paths:
        doc.add_heading("五、结果影像", level=1)
        for key, path in img_paths:
            img_bytes = _read_image_bytes(path)
            if not img_bytes:
                logger.warning("报告 docx 跳过不可渲染图：%s", path)
                continue
            try:
                doc.add_picture(BytesIO(img_bytes), width=Inches(_IMG_WIDTH_INCHES))
                doc.add_paragraph(f"图：{key}")
            except Exception:  # noqa: BLE001 —— 单图失败仅跳过，不阻断整份报告
                logger.warning("报告 docx 嵌入图片失败（跳过）：%s", path, exc_info=True)

    # 附表
    appendix = report.get("appendix") or []
    if appendix:
        doc.add_heading("六、附表", level=1)
        for item in appendix:
            if not isinstance(item, dict):
                continue
            title = _to_text(item.get("title"))
            content = _to_text(item.get("content"))
            if title:
                doc.add_heading(title, level=2)
            if content:
                _add_content_table(doc, content)

    # 视觉描述（VLM 归因，可选）
    visual_desc = _to_text(report.get("visual_desc"))
    if visual_desc:
        doc.add_heading("七、视觉描述", level=1)
        doc.add_paragraph(visual_desc)

    generated_at = _to_text(report.get("generated_at"))
    if generated_at:
        p = doc.add_paragraph()
        run = p.add_run(f"生成时间：{generated_at}")
        run.italic = True

    buf = BytesIO()
    try:
        doc.save(buf)
    except Exception:  # noqa: BLE001 —— 渲染异常熔断
        logger.exception("报告 docx 序列化失败")
        return None
    return buf.getvalue()


def render_report_docx(report, task, out_path):
    """构建 docx 并写盘到 out_path；成功返回 True，失败/降级返回 False。"""
    data = build_report_docx_bytes(report, task)
    if not data:
        return False
    try:
        out_path = os.fspath(out_path)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "wb") as f:
            f.write(data)
        return True
    except Exception:  # noqa: BLE001 —— 写盘失败熔断
        logger.exception("报告 docx 写盘失败：%s", out_path)
        return False


# ---------------- 内部实现 ----------------
def _setup_chinese_font(doc, qn, Pt):
    style = doc.styles["Normal"]
    style.font.name = "宋体"
    style.font.size = Pt(10.5)
    # eastAsia 字体映射（python-docx 仅设 font.name 不会写 w:eastAsia）
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:eastAsia"), "宋体")


def _add_title(doc, task):
    title = f"{task.module} 任务报告 #{task.id}"
    doc.add_heading(title, level=0)


def _add_metadata(doc, task, report):
    rows = [
        ("任务编号", str(task.id)),
        ("算法模块", task.module),
        ("任务状态", task.status),
    ]
    if report.get("generated_at"):
        rows.append(("生成时间", _to_text(report.get("generated_at"))))
    table = doc.add_table(rows=len(rows), cols=2)
    table.style = "Light Grid Accent 1"
    for i, (k, v) in enumerate(rows):
        table.cell(i, 0).text = k
        table.cell(i, 1).text = v
    doc.add_paragraph()


def _add_paragraph_section(doc, heading, content):
    content = _to_text(content)
    if not content:
        return
    doc.add_heading(heading, level=1)
    doc.add_paragraph(content)


def _add_content_table(doc, content):
    """把附表 content 字符串按行/制表符拆成 Word 表格。"""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if not lines:
        doc.add_paragraph(content)
        return
    rows = [_split_row(ln) for ln in lines]
    max_cols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=max_cols)
    table.style = "Table Grid"
    for i, row in enumerate(rows):
        for j in range(max_cols):
            table.cell(i, j).text = row[j] if j < len(row) else ""
    doc.add_paragraph()


def _split_row(line):
    """优先按制表符拆列；无制表符按两个及以上空格；都没有则整行单列。"""
    if "\t" in line:
        return [c.strip() for c in line.split("\t")]
    parts = [p.strip() for p in line.split("  ") if p.strip()]
    return parts or [line]


def _iter_image_paths(task):
    for key, path in (task.result_files or {}).items():
        if not isinstance(path, str):
            continue
        if not path.lower().endswith(_SUPPORTED_IMG_EXT):
            continue
        if not os.path.exists(path):
            continue
        yield key, path


def _read_image_bytes(path):
    """返回可嵌入 docx 的图片字节；TIF 走 render_thumbnail，PNG 直读，失败/超限返回 None。"""
    try:
        size = os.path.getsize(path)
        if size >= _MAX_IMG_BYTES:
            logger.warning("报告 docx 跳过超大图：%s (%d bytes)", path, size)
            return None
        if path.lower().endswith((".tif", ".tiff")):
            from apps.foundation.geo.raster import render_thumbnail
            return render_thumbnail(path, max_dim=_RENDER_MAX_SIDE)
        with open(path, "rb") as f:
            return f.read()
    except Exception:  # noqa: BLE001
        logger.warning("报告 docx 读取图片失败（跳过）：%s", path, exc_info=True)
        return None


def _to_text(value):
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return str(value).strip()
