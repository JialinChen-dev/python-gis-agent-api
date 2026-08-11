export default {
  // 是否启用阶段一智能参数提取（走后端 /api/v1/llm/parse，由后端转发 LLM）。
  // 后端未配置 LLM_BASE_URL 时，前端自动降级为本地 mock 引擎
  LLM_PARSE_ENABLED: true,
  // 旧字段（保留用于模式标签展示）
  AI_API_BASE: '',
  AI_API_KEY: '',
  AI_MODEL: 'remote-model',
  // 任务状态轮询间隔（毫秒）
  POLL_INTERVAL: 2000,
}
