"""阶段零主编排：数据质量预检 + 智能大气校正选型（两段式人机确认）。

红线（方案 §5 + 用户要求）：**所有降级必须经用户同意**。
任一降级点（VLM 失败 / 大气校正占位 / 影像目录无匹配）不静默降级，而是：
  第一段  → 返回 need_decision 待确认列表 + provisional（假设全部同意的预览结果）
  第二段  → 带 decisions=[{decision_id, consent}] 重跑；同意→应用降级并记 degradations；
           拒绝→抛 DecisionAborted → 返回 verdict="aborted" 中断进程；
           未提供→该降级点重回 need_decision。
"""
import base64
import logging

from django.conf import settings

from apps.foundation.geo.raster import render_thumbnail
from apps.foundation.geo.tiff_meta import read_tif_metadata

from .atmos import run_correction
from .recommend import available as recommend_available
from .recommend import recommend_alternative
from .rules import select_atm_corrector
from .vision import decide_verdict, run_precheck_vision

logger = logging.getLogger(__name__)

_VLM_QUESTION = "视觉质量模型调用失败，是否跳过视觉质检并继续？"
_ATMOS_QUESTION = "大气校正执行器（6S/FLAASH/ACOLITE）未接入，是否跳过实际校正、仅返回选型参数？"
_RECOMMEND_QUESTION = "影像目录中未检索到同区域可用影像，是否跳过替代影像推荐？"


class DecisionAborted(Exception):
    """用户拒绝降级，进程中断。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _normalize_decisions(decisions):
    """[{decision_id, consent}] → {decision_id: bool}。

    仅接受字面 bool True 为同意（字符串 "false" 等一律视为未提供），
    与 serializer 层的 bool 校验叠加，双保险。
    """
    out = {}
    for d in decisions or []:
        if isinstance(d, dict) and d.get("decision_id"):
            out[str(d["decision_id"])] = d.get("consent") is True
    return out


class _DecisionCollector:
    """降级三态决策收集器。

    resolve() 三态：同意 → apply_degraded() 应用降级并记 degradations，返回 True（可定稿）；
    拒绝 → 抛 DecisionAborted；未提供 → 记 need_decision，返回 False（只可构建 provisional）。
    """

    def __init__(self, decisions=None):
        self.decisions = decisions or {}
        self.need_decision = []
        self.degradations = []

    def resolve(self, decision_id, *, type_, question, apply_degraded):
        consent = self.decisions.get(decision_id)
        if consent is False:
            raise DecisionAborted(f"用户拒绝降级：{question}")
        # 同意或未提供时都应用降级值（provisional 与最终结果共用同一构建路径）；
        # finalized 标志区分「已同意」与「待确认」，供降级文案使用
        apply_degraded(finalized=consent is True)
        if consent is True:
            self.degradations.append(
                {"decision_id": decision_id, "type": type_, "consented": True}
            )
            return True
        self.need_decision.append({
            "decision_id": decision_id,
            "type": type_,
            "question": question,
            "options": [
                {"value": True, "label": "同意降级"},
                {"value": False, "label": "拒绝并中断"},
            ],
        })
        return False


def run_precheck(tif_path, *, location=None, bbox=None, include_thumbnail=True,
                 with_recommend=False, decisions=None) -> dict:
    """阶段零主编排（同步两段式）。tif_path 为已落盘的临时文件。

    decisions: [{decision_id, consent}]（第二段用户答复，可空）。
    返回：
      - {"error", "status_code": 400}  ← TIF 无效（客户端文件问题，非 AI 故障）
      - {"final": False, "need_decision", "provisional"}  ← 待用户确认降级
      - {"final": True, "verdict": "aborted", "reason"}    ← 用户拒绝降级，进程中断
      - {"final": True, ...}                               ← 最终结果

    两段式语义（文档与前端约定一致）：provisional 仅为「假设全部同意」的预览；
    第二段带 decisions **整体重跑**，最终结果以第二段为准。若第二段重跑出现
    新的降级点（如 VLM 偶发失败），该点重回 need_decision 再问一次；若某降级点
    不再触发（如 VLM 恢复/输出漂移），对应 decisions 被忽略——结果只会更好，不中断。
    """
    collector = _DecisionCollector(_normalize_decisions(decisions))
    try:
        meta = read_tif_metadata(tif_path)
    except Exception:  # noqa: BLE001
        meta = None
    if meta is None:
        return {
            "error": "无法读取 TIF 元数据，文件可能不是有效的 GeoTIFF",
            "status_code": 400,
        }

    finalizable = True
    try:
        # ---- 视觉预检：512px 缩略图 + VLM ----
        thumb_bytes = render_thumbnail(tif_path, max_dim=settings.PRECHECK_MAX_IMAGE_SIDE)
        quality = _visual_quality(thumb_bytes, meta)
        if quality.get("degraded"):
            def _apply_vision_degraded(finalized=False):
                # 待确认时保留原始失败原因；定稿（用户同意）才改文案
                if finalized:
                    quality["reason"] = "视觉质检已跳过（用户同意降级）"

            finalizable &= collector.resolve(
                "vlm_failed", type_="visual_check_skip",
                question=_VLM_QUESTION, apply_degraded=_apply_vision_degraded,
            )
        verdict = "pass_with_flag" if quality.get("degraded") else decide_verdict(quality)

        # ---- 大气校正选型 + 可插拔执行（占位 → 询问）----
        atm_decision = select_atm_corrector(meta, location)
        exec_result = run_correction(atm_decision["corrector"], meta, atm_decision["params"])
        if exec_result["status"] == "not_configured":
            def _apply_atmos_skip(finalized=False):
                # 待确认时保持 status="not_configured" 与原始「未接入」文案
                if finalized:
                    exec_result["status"] = "skipped_by_user"
                    exec_result["message"] = (
                        "大气校正执行器未接入，用户同意跳过实际校正，仅返回选型参数"
                    )

            finalizable &= collector.resolve(
                "atmos_not_configured", type_="atmos_skip",
                question=_ATMOS_QUESTION, apply_degraded=_apply_atmos_skip,
            )

        # ---- 替代影像推荐（reject 或显式要求时）----
        recs = None
        if verdict == "reject" or with_recommend:
            effective_bbox = meta.get("bounds_4326") or bbox
            recs = _recommend(effective_bbox)
            if recs.get("degraded"):
                def _apply_rec_skip(finalized=False):
                    # 待确认时保留原始降级 note；定稿（用户同意）才改文案
                    if finalized:
                        recs["note"] = "用户同意跳过替代影像推荐"

                finalizable &= collector.resolve(
                    "recommend_unavailable", type_="recommendation_skip",
                    question=_RECOMMEND_QUESTION, apply_degraded=_apply_rec_skip,
                )
    except DecisionAborted as exc:
        # 进程已中断，不携带任何「已同意降级」标记，避免误导
        return {
            "final": True,
            "verdict": "aborted",
            "reason": f"{exc.reason}，进程中断",
        }

    thumbnail = None
    if include_thumbnail and thumb_bytes is not None:
        thumbnail = {
            "mime": "image/jpeg",
            "base64": base64.b64encode(thumb_bytes).decode("ascii"),
        }

    result = {
        "verdict": verdict,
        "quality": {
            "cloud_pct": quality.get("cloud_pct"),
            "stripe_score": quality.get("stripe_score"),
            "reason": quality.get("reason") or "",
            "degraded": bool(quality.get("degraded")),
        },
        "metadata": meta,
        "thumbnail": thumbnail,
        "atmospheric": {"decision": atm_decision, "execution": exec_result},
        "recommendations": recs,
    }
    if collector.degradations:
        result["degradations"] = collector.degradations
    result["suggested_actions"] = _build_actions(verdict, quality, exec_result, recs)

    if not finalizable:
        return {"final": False, "need_decision": collector.need_decision, "provisional": result}
    result["final"] = True
    return result


def _visual_quality(thumb_bytes, meta) -> dict:
    """生成缩略图并跑 VLM；缩略图失败直接视为视觉降级。"""
    if thumb_bytes is None:
        return {
            "cloud_pct": None, "stripe_score": None,
            "reason": "缩略图生成失败，跳过视觉质检", "degraded": True,
        }
    b64 = base64.b64encode(thumb_bytes).decode("ascii")
    return run_precheck_vision(b64, meta)


def _recommend(bbox_4326) -> dict:
    """影像目录推荐（兜底：异常也降级为空，由调用方转询问）。

    按云量阈值过滤替代影像（当前影像因云量超阈值被判 reject，推荐同区域低云量替代）。
    """
    try:
        return recommend_alternative(
            bbox_4326,
            cloud_threshold=settings.PRECHECK_CLOUD_THRESHOLD,
        )
    except Exception:  # noqa: BLE001
        logger.exception("recommend_alternative 异常，降级为空")
        return {
            "provider": "catalog", "configured": recommend_available(),
            "degraded": True, "note": "影像目录推荐异常，已降级", "items": [],
        }


def _build_actions(verdict, quality, exec_result, recs) -> list:
    """中文操作建议（供前端对话框展示）。"""
    actions = []
    cloud = quality.get("cloud_pct")
    if verdict == "reject":
        actions.append(f"影像云量 {cloud}% 超过阈值，建议更换时相或区域")
        if recs and recs.get("items"):
            actions.append(f"已检索到 {len(recs['items'])} 期替代影像，可考虑使用")
    if verdict == "pass_with_flag":
        actions.append(quality.get("reason") or "影像存在条带或质检信息不完整，建议复核")
    status = exec_result.get("status")
    if status == "not_configured":
        actions.append("大气校正执行器未接入，当前仅返回选型参数")
    elif status == "skipped_by_user":
        actions.append("大气校正未实际执行（用户同意跳过），仅返回选型参数")
    return actions
