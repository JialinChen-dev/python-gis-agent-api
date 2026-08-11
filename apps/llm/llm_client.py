"""OpenAI 兼容聊天补全客户端（requests 实现，无 openai SDK 依赖）。

开发期接公网兼容 API（通义/DeepSeek/OpenAI），后续按红线#3 换本地 vLLM/Ollama
只需改 LLM_BASE_URL / LLM_MODEL，本文件不动。
"""
import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class LlmError(Exception):
    """大模型服务调用异常。"""


class LlmUnconfigured(LlmError):
    """未配置 LLM 服务地址。"""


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


def _chat(payload, *, timeout=None, api_key=None, base_url=None):
    """底层请求发送：构造 headers + POST + 状态码检查 + choices[0].message 解析。

    供文本 chat_completion 与视觉 vision_chat 复用。timeout 缺省用 settings.LLM_TIMEOUT；
    api_key/base_url 缺省用文本链路配置，视觉链路可传入独立的 LLM_VISION_*。
    任何失败抛 LlmError / LlmUnconfigured，不静默吞掉。
    """
    headers = {"Content-Type": "application/json"}
    key = api_key if api_key is not None else settings.LLM_API_KEY
    if key:
        headers["Authorization"] = f"Bearer {key}"

    try:
        resp = requests.post(
            _endpoint(base_url), json=payload, headers=headers,
            timeout=timeout or settings.LLM_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LlmError(f"请求 LLM 失败：{exc}")

    if resp.status_code >= 400:
        raise LlmError(f"LLM 接口返回 {resp.status_code}：{resp.text[:300]}")

    data = resp.json()
    try:
        return data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise LlmError(f"LLM 响应缺少 choices：{str(data)[:300]}")


def chat_completion(messages, *, tools=None, tool_choice=None, temperature=0.2, max_tokens=None):
    """调用 chat/completions，返回 choices[0].message（dict）。

    tools 存在时以 Function Calling 方式请求；模型可能返回 tool_calls。
    """
    payload = {
        "model": settings.LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens or settings.LLM_MAX_TOKENS,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice or "auto"
    return _chat(payload)
