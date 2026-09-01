"""任务工厂：创建 TaskResult + 保存输入文件 + bbox 规整 + 入队算法任务（plan §9.4 公共函数）。

从 `BaseViewSet.process`（apps/api/v1/common/views.py）抽出的公共逻辑，供
`process` 端点与 planner 的 `ExecuteAlgorithmTool` 共用。因 `tools/` 禁止反向依赖
`agents/`、可调 `apps/foundation/`（plan §2 分层规则），本模块落在 foundation 层。

`save_input_files` / `resolve_effective_bbox` / `coerce_bbox` / `init_task_stage`
同时供 api 层视图（BaseViewSet 与各模块 views 薄包装）复用，避免三份重复实现。
"""
import logging
import shutil
from importlib import import_module
from pathlib import Path

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)


def _default_enqueue(module_name, task_id, input_files, params):
    """默认入队：优先模块自有任务 `<module>_task`（与各模块 views.process 一致）。

    各模块算法 run() 签名各异（如 clip_connectfunc 为
    `run(tif_path, province, work_dir, bbox, refine_vector)`，非通用
    `run(input_paths, bbox, output_dir, output_name, **extra)`），通用
    `execute_algorithm` 硬编码 `input_paths` 会 TypeError。故先查模块自有任务
    （apps.services.<module>.tasks.<module>_task），找不到（新模块未建任务）才回退通用兜底。
    """
    try:
        mod = import_module(f"apps.services.{module_name}.tasks")
        fn = getattr(mod, f"{module_name}_task", None)
        if fn is not None:
            fn.delay(task_id=task_id, input_files=input_files, params=params)
            return
    except ImportError:
        pass
    from apps.foundation.tasks.execute import execute_algorithm

    execute_algorithm.delay(
        module_name=module_name, task_id=task_id,
        input_files=input_files, params=params,
    )


def init_task_stage(task):
    """任务创建时初始化阶段事件（工作流阶段展示用）。"""
    task.stage = "queued"
    task.progress = 0
    task.stage_log = [{
        "ts": timezone.now().isoformat(),
        "stage": "queued",
        "progress": 0,
        "message": "任务已提交",
    }]


def _safe_filename(name):
    """foundation 层安全文件名（与 api 层 sanitize_filename 同规则，供附件落盘用）。"""
    import re

    name = Path(str(name)).name
    name = name.replace("\x00", "")
    name = re.sub(r"[^\w\.\-]", "_", name)
    name = name.strip(".")
    max_len = getattr(settings, "MAX_FILENAME_LENGTH", 200)
    stem = Path(name).stem[:max_len]
    ext = Path(name).suffix
    return f"{stem}{ext}"


def _unique_dest(upload_dir, name, used):
    """目标文件名防覆盖：同批（upload/ref/附件）内同名自动追加序号后缀。

    只按本次调用的 `used` 集合判重——磁盘已有同名残留属历史任务产物（DB 回滚
    但磁盘不回滚），覆盖无害且避免误改名破坏端到端文件名约定。
    """
    if name in used:
        stem, ext = Path(name).stem, Path(name).suffix
        i = 1
        while f"{stem}_{i}{ext}" in used:
            i += 1
        name = f"{stem}_{i}{ext}"
    used.add(name)
    return upload_dir / name


def save_input_files(files, task_id, file_refs=None):
    """上传文件（UploadedFile）与 preview 落盘 ref 统一保存到任务 uploads 目录。

    另支持**已落盘路径字符串**（planner 执行注入的 TIF 路径）：复制进任务目录，
    与 input_files 统一生命周期。file_refs 为服务端 MEDIA_ROOT/preview/ 下已落盘
    路径（serializer 已做目录安全校验）。返回落盘路径列表。

    防覆盖：上传文件与 file_refs 同名时自动追加序号后缀（不同子目录同名 preview、
    upload 与 ref 同名等跨列表碰撞不互相覆盖）。字符串路径不存在时抛 ValueError
    （由 create_task_and_enqueue 转为任务 FAILED，不留 PENDING 僵尸任务）。
    """
    saved = []
    used = set()
    upload_dir = Path(settings.MEDIA_ROOT) / "uploads" / str(task_id)
    upload_dir.mkdir(parents=True, exist_ok=True)
    for f in files or []:
        if isinstance(f, str):
            # 已落盘路径（planner 执行注入）：复制进任务 uploads 目录统一生命周期
            src = Path(f)
            if not src.is_file():
                raise ValueError(f"输入文件不存在: {f}")
            dest = _unique_dest(upload_dir, src.name, used)
            shutil.copy2(src, dest)
            saved.append(str(dest))
            continue
        dest = _unique_dest(upload_dir, _safe_filename(f.name), used)
        with open(dest, "wb") as buf:
            for chunk in f.chunks(chunk_size=8 * 1024 * 1024):
                buf.write(chunk)
        saved.append(str(dest))
    for ref in file_refs or []:
        src = Path(ref)
        if not src.is_file():
            raise ValueError(f"file_refs 文件不存在: {ref}")
        dest = _unique_dest(upload_dir, src.name, used)
        shutil.copy2(src, dest)
        saved.append(str(dest))
    return saved


def save_attachment_files(attachments, task_id):
    """附属文件（如 black_water.water_shp）保存到任务 uploads 目录，返回 {field: 落盘路径}。

    供 BaseViewSet._process_params_and_attachments 钩子与 create_task_and_enqueue
    的 attachments 参数使用；文件名经 _safe_filename 净化并做防覆盖处理。
    """
    upload_dir = Path(settings.MEDIA_ROOT) / "uploads" / str(task_id)
    upload_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    used = set()
    for field, f in (attachments or {}).items():
        if f is None:
            continue
        dest = _unique_dest(upload_dir, _safe_filename(f.name), used)
        with open(dest, "wb") as buf:
            for chunk in f.chunks(chunk_size=8 * 1024 * 1024):
                buf.write(chunk)
        out[field] = str(dest)
    return out


def coerce_bbox(raw):
    """把字符串或列表形式的 bbox 规整为 4 个浮点数列表；不合法返回 None。"""
    if not raw:
        return None
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.split(",")]
    else:
        parts = list(raw)
    try:
        vals = [float(x) for x in parts]
    except (TypeError, ValueError):
        return None
    return vals if len(vals) == 4 else None


def resolve_effective_bbox(task, saved_files):
    """bbox 缺省时，用首个输入 TIF 的地理矩形范围（4326 列表）作为有效 bbox。

    使各算法模块的既有 bbox 裁剪逻辑自动生效，把计算范围钳制在 TIF 范围内。
    无论 bbox 以字符串还是列表提交，均统一规整为 [float, float, float, float]。
    """
    if task.params.get("bbox"):
        bbox = coerce_bbox(task.params["bbox"])
        if bbox:
            task.params["bbox"] = bbox
            task.save(update_fields=["params"])
        return task
    tif = next(
        (f for f in saved_files if str(f).lower().endswith((".tif", ".tiff"))), None
    )
    if tif:
        from apps.foundation.geo.raster import tif_bounds_4326
        bounds = tif_bounds_4326(tif)
        if bounds:
            task.params["bbox"] = bounds  # [minlon, minlat, maxlon, maxlat]
            task.save(update_fields=["params"])
        else:
            logger.warning(
                "TIF 读不到地理范围/CRS，跳过 bbox 注入与参照 ST_Intersects 过滤: %s", tif
            )
    return task


def create_task_and_enqueue(module_name, params, input_files=None, file_refs=None,
                            *, enqueue=None, extra_result_data=None, attachments=None):
    """创建 TaskResult + 保存输入文件 + bbox 规整 + 入队算法任务（公共函数）。

    - params：算法请求参数 dict（不含 input_files/file_refs 文件字段）；
    - input_files：UploadedFile 列表 或 已落盘路径字符串列表（planner 执行注入）；
    - file_refs：preview 落盘路径列表（免二次上传）；
    - attachments：{字段名: UploadedFile} 附属文件（如 black_water.water_shp），
      落盘到任务 uploads 目录后把路径注入 params[字段名]；
    - enqueue：可调用 `enqueue(module_name, task_id, input_files, params)`，
      缺省用 `_default_enqueue`：优先模块自有任务 `<module>_task`（与各模块
      views.process 一致，正确处理各自 run() 签名），找不到才回退通用
      `execute_algorithm.delay`（apps.foundation.tasks.execute）。
    - extra_result_data：**入队前**写入 result_data 的系统标记（如 `_lead_owned`），
      必须在 enqueue 前落库，保证 eager 模式下 SUCCESS 信号也能读到（防双通知路径竞态）。
    返回 task_id。

    状态机保证：输入文件保存失败或入队失败 → 任务置 FAILED（带错误信息）并抛出
    原异常，绝不返回「已提交」假象。
    """
    from apps.foundation.models import TaskResult

    rd = dict(extra_result_data or {})
    if rd:
        task = TaskResult.objects.create(
            module=module_name,
            status=TaskResult.Status.PENDING,
            params=dict(params or {}),
            result_data=rd,
        )
    else:
        task = TaskResult.objects.create(
            module=module_name,
            status=TaskResult.Status.PENDING,
            params=dict(params or {}),
        )
    init_task_stage(task)
    task.save(update_fields=["stage", "progress", "stage_log"])

    try:
        saved = save_input_files(input_files or [], task.id, file_refs or [])
        if attachments:
            saved_att = save_attachment_files(attachments, task.id)
            if saved_att:
                task.params = {**task.params, **saved_att}
                task.save(update_fields=["params"])
    except Exception:
        task.status = TaskResult.Status.FAILED
        task.error_message = "输入文件保存失败：" + "|".join(
            str(p) for p in (input_files or []) + list((file_refs or []))
        )
        task.save(update_fields=["status", "error_message"])
        raise
    task.input_files = saved
    task.save(update_fields=["input_files"])

    task = resolve_effective_bbox(task, saved)

    if enqueue is None:
        enqueue = _default_enqueue
    try:
        enqueue(
            module_name=module_name, task_id=task.id,
            input_files=saved, params=task.params,
        )
    except Exception:
        logger.exception("Failed to enqueue task %s", task.id)
        task.status = TaskResult.Status.FAILED
        task.error_message = "任务入队失败（队列暂不可用），请稍后重试"
        task.save(update_fields=["status", "error_message"])
        raise
    return task.id


def re_enqueue_task(task, params=None):
    """同任务重新入队（审核-重跑改造：不再创建子任务/无 parent 链）。

    更新 params（缺省沿用当前 task.params）、status→PENDING、refine_rounds+1、
    沿用既有 input_files（原图不复制——同任务目录存活，无 cleanup 删图风险）、
    复用模块自有任务入队逻辑（与 create_task_and_enqueue 同源）。
    返回 task；异常/入队失败返回 None（调用方转用户定夺，绝不抛）。
    """
    from apps.foundation.models import TaskResult

    try:
        task.params = dict(params or task.params or {})
        task.status = TaskResult.Status.PENDING
        task.error_message = ""
        task.refine_rounds = (task.refine_rounds or 0) + 1
        task.save(update_fields=["params", "status", "error_message", "refine_rounds"])
    except Exception:  # noqa: BLE001 —— 更新失败不抛，由调用方转用户
        logger.exception("re_enqueue_task 更新任务状态失败（task %s）", getattr(task, "id", None))
        return None
    try:
        _default_enqueue(task.module, task.id, task.input_files or [], task.params)
    except Exception:  # noqa: BLE001
        logger.exception("re_enqueue_task 入队失败（task %s）", getattr(task, "id", None))
        return None
    return task
