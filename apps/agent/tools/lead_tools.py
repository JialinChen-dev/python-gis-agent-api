"""Lead 主 Agent 直属工具集（plan §12.4）：query_task / http_request。

- `query_task`：查任务状态/结果文件/review 审核证据（Lead 感知环节用，§12.6 ④）；
- `http_request`：**通用 HTTP 请求工具**——向 URL 发请求（GET/POST 等）、接收响应
  并整理成用户可读结果；超时（LEAD_HTTP_TIMEOUT）与响应大小（LEAD_HTTP_MAX_SIZE）
  限制，**SSRF 防线**：仅公网目标（拒绝内网/环回/元数据地址），可选域名白名单
  `LEAD_HTTP_ALLOWED_HOSTS`，写方法默认禁用（`LEAD_HTTP_ALLOW_WRITE` 开启）；
- `delegate_to_agent` / `request_user_confirm`：复用 `orchestrator_tools.py`（装配方
  从 AGENTS 注册表派生目录/权限注入）；
- `execute_algorithm`：从 planner 收归 Lead 直属（§12.4），定义仍在 `plan_tools.py`
  （工具实现与感知层无关），`allowed_agents=("lead",)` 由 lead 装配注册。

分层规则（plan §2）：`tools/` 可调 `util/`、`apps/foundation/`，禁止反向依赖 `agents/`。
tif_path 等敏感路径一律从 ctx 取（LLM 不需知道服务器路径）。
"""
import logging

from django.conf import settings

from .base import Tool

logger = logging.getLogger(__name__)


class QueryTaskTool(Tool):
    """查任务状态/结果文件/review 审核证据（Lead 感知环节用，§12.6 ④ perceive）。"""

    name = "query_task"
    allowed_agents = ("lead",)

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "查询指定算法任务的状态（pending/processing/success/failed/审核态）、"
                "结果文件列表与 review 审核摘要（verdict/triggers/score/suggestions/conclusion）。"
                "Lead 在执行后感知结果、判断是否收敛时调用；也用于首轮携带历史任务上下文。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {
                        "type": "integer",
                        "description": "算法任务 ID",
                    },
                },
                "required": ["task_id"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        from apps.foundation.models import TaskResult

        task_id = args.get("task_id")
        if task_id is None:
            return {"error": "缺少 task_id"}
        try:
            task = TaskResult.objects.get(pk=task_id)
        except TaskResult.DoesNotExist:
            return {"error": f"任务 {task_id} 不存在"}
        except Exception as exc:  # noqa: BLE001 —— DB 不可用降级
            logger.warning("query_task 查询失败（任务 %s）: %s", task_id, exc)
            return {"error": "任务查询失败（数据库暂不可用）"}

        return {
            "task_id": task.id,
            "status": task.status,
            "module": task.module,
            "result_files": list(task.result_files or []),
            # review 审核摘要（感知证据，§12.6 ④）：lead 决策全程纯文本，不重复看图
            "review_data": _review_summary(task),
            "refine_rounds": getattr(task, "refine_rounds", None),
            "conclusion": (task.result_data or {}).get("conclusion"),
        }


def _review_summary(task):
    """review_data 提炼为纯文本感知摘要（verdict/triggers/score/suggestions/conclusion）。"""
    rd = getattr(task, "review_data", None) or {}
    if not isinstance(rd, dict) or not rd.get("verdict"):
        return None
    return {
        "verdict": rd.get("verdict"),
        "round": rd.get("round"),
        "score": rd.get("score"),
        "score_delta": rd.get("score_delta"),
        "trend": rd.get("trend"),
        "triggers": [
            {"rule_id": t.get("rule_id"), "severity": t.get("severity"),
             "evidence": t.get("evidence")}
            for t in (rd.get("triggers") or [])
        ][:10],
        "suggestions": [
            {
                "target": s.get("target"), "action": s.get("action"),
                "value": s.get("value"), "source": s.get("source"),
            }
            for s in (rd.get("suggestions") or [])
        ][:10],
        "conclusion": (task.result_data or {}).get("conclusion"),
    }


class HttpRequestTool(Tool):
    """通用 HTTP 请求工具（Lead 直属，§12.4）：向 URL 发请求并整理成用户可读结果。

    限制：
    - 超时（LEAD_HTTP_TIMEOUT，默认 30s）与响应大小（LEAD_HTTP_MAX_SIZE，默认 1MB）；
    - **SSRF 防线**（foundation.netguard）：仅允许公网 http/https 目标，拒绝内网/
      环回/链路本地/云元数据地址（防提示注入诱导访问内网服务）；
    - 可选域名白名单 `LEAD_HTTP_ALLOWED_HOSTS`（非空时仅允许列表内主机）；
    - 写方法（POST/PUT/PATCH/DELETE）默认禁用，需显式 `LEAD_HTTP_ALLOW_WRITE=True`
      开启（默认仅 GET/HEAD，写操作须单独审批）。
    """

    name = "http_request"
    allowed_agents = ("lead",)

    METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
    WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

    def __init__(self):
        super().__init__(
            name=self.name,
            description=(
                "向指定 URL 发起 HTTP 请求并返回响应内容（整理为用户可读结果）。"
                "可用于对接外部 API/数据源。支持 GET/POST/PUT/PATCH/DELETE/HEAD；"
                "GET 走 query 参数，其它方法经 JSON body。响应过大会截断。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "完整请求 URL（http/https）",
                    },
                    "method": {
                        "type": "string",
                        "enum": list(self.METHODS),
                        "description": "HTTP 方法，默认 GET",
                    },
                    "query": {
                        "type": "object",
                        "description": "GET 查询参数 dict",
                    },
                    "body": {
                        "type": "object",
                        "description": "POST/PUT/PATCH/DELETE 的 JSON body",
                    },
                    "headers": {
                        "type": "object",
                        "description": "附加请求头（可选）",
                    },
                },
                "required": ["url"],
            },
            allowed_agents=self.allowed_agents,
        )

    def run(self, args, ctx):
        import json as _json

        import requests

        from apps.foundation.netguard import validate_public_url

        url = str(args.get("url") or "").strip()
        try:
            validate_public_url(url)
        except ValueError as exc:
            return {"error": f"url 不允许：{exc}"}
        allowed_hosts = [h.lower() for h in (getattr(settings, "LEAD_HTTP_ALLOWED_HOSTS", None) or [])]
        if allowed_hosts:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
            if host not in allowed_hosts:
                return {"error": f"目标主机不在白名单内：{host}"}
        method = str(args.get("method") or "GET").upper()
        if method not in self.METHODS:
            return {"error": f"不支持的 HTTP 方法 {method}"}
        if method in self.WRITE_METHODS and not getattr(settings, "LEAD_HTTP_ALLOW_WRITE", False):
            return {"error": f"写方法 {method} 默认禁用（LEAD_HTTP_ALLOW_WRITE=True 可开启）"}
        timeout = int(getattr(settings, "LEAD_HTTP_TIMEOUT", 30) or 30)
        max_size = int(getattr(settings, "LEAD_HTTP_MAX_SIZE", 1024 * 1024) or 1024 * 1024)
        headers = {"User-Agent": "agent-lead/1.0"}
        headers.update({k: str(v) for k, v in (args.get("headers") or {}).items()})
        params = args.get("query") or {}
        json_body = args.get("body")

        kwargs = {
            "timeout": timeout,
            "headers": headers,
        }
        if method == "GET":
            kwargs["params"] = params
        else:
            kwargs["json"] = json_body
        try:
            resp = requests.request(method, url, **kwargs)
        except requests.RequestException as exc:
            logger.warning("http_request 失败: %s", exc)
            return {"error": f"HTTP 请求失败：{exc}"}

        # 大小限制：响应过大截断，绝不异常爆炸
        content = resp.content[:max_size]
        text = content.decode(resp.encoding or "utf-8", errors="replace")
        if len(content) >= max_size:
            text += f"\n…（响应超过 {max_size} 字节，已截断）"

        summary = {
            "status_code": resp.status_code,
            "url": url,
            "method": method,
        }
        if resp.status_code >= 400:
            summary.update({"error": f"HTTP {resp.status_code} {resp.reason}",
                            "body": text[:2000]})
        else:
            # 尝试解析 JSON 结构化返回，否则给文本摘录
            try:
                data = _json.loads(resp.content[:max_size] or b"null")
                summary["data"] = data
            except (ValueError, TypeError):
                summary["body"] = text[:4000]
        return summary


__all__ = ["QueryTaskTool", "HttpRequestTool"]