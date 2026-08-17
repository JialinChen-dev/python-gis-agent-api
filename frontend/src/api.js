import { ElMessage } from 'element-plus'

async function request(url, options) {
  const res = await fetch(url, options)
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    throw new Error(data.error || data.detail || `请求失败 (${res.status})`)
  }
  return data
}

export function checkHealth(module) {
  return request(`/api/v1/${module}/health/`)
}

export async function submitTask(module, files, params, extraFiles = {}, fileRefs = []) {
  const form = new FormData()
  for (const f of files) form.append('input_files', f)
  for (const r of fileRefs) form.append('file_refs', r)
  for (const [k, v] of Object.entries(extraFiles)) {
    if (v) form.append(k, v)
  }
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '') continue
    if (typeof v === 'boolean') form.append(k, v ? 'true' : 'false')
    else if (Array.isArray(v)) v.forEach((item) => form.append(k, item))
    else form.append(k, String(v))
  }
  const data = await request(`/api/v1/${module}/process`, { method: 'POST', body: form })
  return data
}

// 大图即时缩略图：上传单个 TIF，服务端降采样返回 JPEG（不依赖任务，供提交前预览）
export async function uploadPreview(module, file) {
  const form = new FormData()
  form.append('file', file)
  const data = await request(`/api/v1/${module}/preview`, { method: 'POST', body: form })
  return data
}

export function fetchTask(module, taskId) {
  return request(`/api/v1/${module}/tasks/${taskId}`)
}

// 参照候选字典：GET /api/v1/llm/ref_candidates?module=leg_ena（module 可选，空则全量）
// 返回数据库参照库实际存在的省份/区域候选 {provinces, names, pairs}，供表单下拉级联
export function fetchRefCandidates(module) {
  const qs = module ? `?module=${encodeURIComponent(module)}` : ''
  return request(`/api/v1/llm/ref_candidates${qs}`)
}

// VLM 参照矢量面精修专用端点：上传 TIF + 模块/区域 + 可选补充指令，重跑精修
// 执行前确认弹窗"补充指令重新精修"调用此端点，返回 refine_vector 完整结果
export function refineVector({ module, tifFile, province, areaName, refPolygons, instruction }) {
  const form = new FormData()
  form.append('module', module)
  form.append('tif_file', tifFile)
  if (province) form.append('province', province)
  if (areaName) form.append('area_name', areaName)
  if (refPolygons) form.append('ref_polygons', refPolygons)
  if (instruction?.trim()) form.append('instruction', instruction)
  return request('/api/v1/llm/bbox_refine', { method: 'POST', body: form })
}

// 阶段一：大模型智能参数提取（apps.llm.parse）
// multipart 上传：附带 tif_file 时后端触发 VLM bbox 精修（解析出粗 bbox 后）
// signal：AbortController.signal，用于点击「停止」时中止请求
export function parseParams({ module, message, history, files, conversationId, tifFile, signal }) {
  const form = new FormData()
  if (module) form.append('module', module)
  form.append('message', message)
  if (history?.length) form.append('history', JSON.stringify(history))
  if (files?.length) form.append('files', JSON.stringify(files))
  if (conversationId != null) form.append('conversation_id', String(conversationId))
  if (tifFile) form.append('tif_file', tifFile)
  return request('/api/v1/llm/parse', { method: 'POST', body: form, signal })
}

// 停止当前对话：写入后端 Redis 取消令牌，正在执行的 parse 链路轮询命中即中断
export function cancelParse({ conversationId }) {
  return request('/api/v1/llm/cancel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ conversation_id: conversationId }),
  })
}

// ---- 对话记忆（长期记忆：会话 CRUD / 手动摘要）----
export function listConversations() {
  return request('/api/v1/llm/conversations')
}

export function createConversation(title) {
  return request('/api/v1/llm/conversations', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: title || '' }),
  })
}

export function getConversation(id) {
  return request(`/api/v1/llm/conversations/${id}`)
}

export function deleteConversation(id) {
  return request(`/api/v1/llm/conversations/${id}`, { method: 'DELETE' })
}

export function summarizeConversation(id) {
  return request(`/api/v1/llm/conversations/${id}/summarize`, { method: 'POST' })
}
