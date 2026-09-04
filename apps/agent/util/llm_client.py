"""OpenAI 兼容聊天补全客户端（requests 实现，无 openai SDK 依赖）。

开发期接公网兼容 API（通义/DeepSeek/OpenAI），后续按红线#3 换本地 vLLM/Ollama
只需改 LLM_BASE_URL / LLM_MODEL，本文件不动。
"""
import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class LlmError(Exception):
    """大模型服务调用异常。"""


class LlmUnconfigured(LlmError):
    """未配置 LLM 服务地址。"""


class LlmCancelled(LlmError):
    """用户点击「停止」取消本轮对话（cancel_check 命中）。"""


def _should_disable_thinking(model):
    """是否对当前文本模型关 thinking：仅配置开启且模型名以 qwen 开头时注入 enable_thinking=false。

    与视觉链路 vision.py:_should_disable_thinking 对齐：qwen3 系列默认思考会输出
    reasoning_content 抢占 max_tokens 预算并显著拉长单次调用耗时（实测 60-70%）。
    非 qwen 模型（本地 vLLM/其它兼容服务）不注入，避免兼容服务因未知字段报错。
    """
    return bool(
        getattr(settings, "LLM_DISABLE_THINKING", True)
        and model
        and str(model).lower().startswith("qwen")
    )


def _endpoint(base_url=None) -> str:
    base = (base_url or settings.LLM_BASE_URL or "").rstrip("/")
    if not base:
        raise LlmUnconfigured("LLM 未配置：请设置 LLM_BASE_URL / LLM_API_KEY")
    # 兼容三种 base_url 形态：
    #   "https://xxx.com/v1"（OpenAI/dashscope 惯例，已含 /v1）
    #   "https://xxx.com"（裸域名，需补 /v1）
    #   "https://xxx.com/v1/chat/completions"（已是完整路径）
    if base.endswith("/chat/completions"):
        return base
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def _chat(payload, *, timeout=None, api_key=None, base_url=None, cancel_check=None):
    """底层请求发送：构造 headers + POST + 状态码检查 + choices[0].message 解析。

    供文本 chat_completion 与视觉 vision_chat 复用。timeout 缺省用 settings.LLM_TIMEOUT；
    api_key/base_url 缺省用文本链路配置，视觉链路可传入独立的 LLM_VISION_*。
    cancel_check：可选回调（如用户点击「停止」后置位的取消令牌），传入时改为
    stream=True 读取响应体、边读边轮询（每次迭代检查），命中抛 LlmCancelled，
    让取消在响应到达前生效而非等完整个 LLM 超时。
    任何失败抛 LlmError / LlmUnconfigured，不静默吞掉。
    """
    headers = {"Content-Type": "application/json"}
    key = api_key if api_key is not None else settings.LLM_API_KEY
    if key:
        headers["Authorization"] = f"Bearer {key}"

    if cancel_check is not None:
        try:
            if cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
        except LlmCancelled:
            raise

    post_kwargs = {
        "timeout": timeout or settings.LLM_TIMEOUT,
        # 直连 LLM 服务，不走系统代理：部分机器系统代理（如本地抓包/加速
        # 软件）会返回自身证书导致 SSL 验证失败（unable to get local issuer）
        "proxies": {"http": None, "https": None},
    }
    if cancel_check is not None:
        # 需要取消轮询时才启用流式读取（边读边检查），保持无取消场景行为不变
        post_kwargs["stream"] = True
    # 公网瞬态超时（Read timed out / connect）重试：重上下文 agentic 调用常命中，
    # 数次小抖动多数能自愈，显著降低编排降级到 parse 的概率。每次重试前再查取消令牌。
    attempts = max(1, int(getattr(settings, "LLM_TIMEOUT_RETRIES", 0)))
    _t0 = time.time()
    resp = None
    last_exc = None
    for attempt in range(attempts):
        if cancel_check is not None:
            try:
                if cancel_check():
                    raise LlmCancelled("用户已停止本轮对话")
            except LlmCancelled:
                raise
        try:
            resp = requests.post(
                _endpoint(base_url), json=payload, headers=headers, **post_kwargs,
            )
        except requests.RequestException as exc:
            last_exc = exc
            resp = None
            logger.warning(
                "LLM 请求异常（第 %d/%d 次）model=%s err=%s",
                attempt + 1, attempts, payload.get("model"), exc,
            )
            if attempt + 1 < attempts:
                time.sleep(0.5 + attempt * 0.5)  # 0.5s / 1.0s … 小退避
            continue
        if resp.status_code == 429 and attempt + 1 < attempts:
            # 限流（limit_requests）：瞬态，退避重试而非立即熔断降级
            # （多 agent 并发触发 QPM 限额的典型场景：勾画/编排/审核连发）
            _wait = 2.0 * (attempt + 1) + 1.0
            logger.warning(
                "LLM 限流 429（第 %d/%d 次）model=%s，退避 %ss 后重试",
                attempt + 1, attempts, payload.get("model"), _wait,
            )
            resp.close()
            resp = None
            time.sleep(_wait)
            continue
        break
    if resp is None:
        if last_exc is not None:
            raise LlmError(f"请求 LLM 失败：{last_exc}")
        raise LlmError("请求 LLM 失败：重试次数耗尽（含限流退避）")
    try:
        if cancel_check is not None:
            chunks = []
            for chunk in resp.iter_content(chunk_size=8192):
                if cancel_check():
                    raise LlmCancelled("用户已停止本轮对话")
                chunks.append(chunk)
            # 循环结束后再查一次：单块/末块响应在最后一块落地后、解析前仍需可取消
            if cancel_check():
                raise LlmCancelled("用户已停止本轮对话")
            resp._content = b"".join(chunks)

        if resp.status_code >= 400:
            logger.warning(
                "LLM 响应错误 model=%s status=%s body=%s",
                payload.get("model"), resp.status_code, resp.text[:200],
            )
            raise LlmError(f"LLM 接口返回 {resp.status_code}：{resp.text[:300]}")

        data = resp.json()
    finally:
        resp.close()

    logger.info(
        "LLM 调用 model=%s tools=%s 耗时=%dms",
        payload.get("model"), bool(payload.get("tools")), int((time.time() - _t0) * 1000),
    )

    try:
        return data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise LlmError(f"LLM 响应缺少 choices：{str(data)[:300]}")


def chat_completion(messages, *, tools=None, tool_choice=None, temperature=0.2, max_tokens=None,
                    cancel_check=None, model=None):
    """调用 chat/completions，返回 choices[0].message（dict）。

    tools 存在时以 Function Calling 方式请求；模型可能返回 tool_calls。
    cancel_check：可选取消回调（详见 _chat）。
    model：可选模型覆盖（如 Lead 编排用 AGENT_ORCHESTRATOR_MODEL，见 plan §8.7）；
    缺省用 settings.LLM_MODEL。
    """
    payload = {
        "model": model or settings.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens or settings.LLM_MAX_TOKENS,
    }
    if _should_disable_thinking(payload["model"]):
        # DashScope compatible-mode 顶层字段；避免 qwen3 思考模式耗尽输出预算/拉长耗时
        payload["enable_thinking"] = False
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice or "auto"
    return _chat(payload, cancel_check=cancel_check)
