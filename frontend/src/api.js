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

// 任务输入文件的 4326 地理范围 + 像素尺寸（供 ResultViewer 把 bbox/精修面叠加到任务缩略图上，
// 无需依赖上传时 __preview 的 bounds——旧任务/上传预览失败时也能补上）
export function fetchTaskBounds(module, taskId, name) {
  return request(`/api/v1/${module}/tasks/${taskId}/preview?bounds=1&file=${encodeURIComponent(name)}`)
}

// ---- 审核-反思-重跑闭环（plan §10.9）----
// 人工复核：POST /api/v1/{module}/tasks/{id}/review（approve / reject + 修正参数重跑）
export function submitTaskReview(module, taskId, { decision, correctedParams, feedback }) {
  return request(`/api/v1/${module}/tasks/${taskId}/review`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      decision,
      corrected_params: correctedParams || undefined,
      feedback: feedback || undefined,
    }),
  })
}

// 审核证据图：GET /api/v1/{module}/tasks/{id}/review_evidence（原图 + 结果面叠加，现渲染）
export function fetchReviewEvidence(module, taskId) {
  return request(`/api/v1/${module}/tasks/${taskId}/review_evidence`)
}

// 手动重审：POST /api/v1/llm/review（同步跑一次审核，不自动重跑）
export function triggerReview(taskId) {
  return request('/api/v1/llm/review', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: taskId }),
  })
}

// 手动生成/重新生成报告：POST /api/v1/llm/report（同步跑一次，幂等覆盖 result_data.report）
export function generateReport(taskId) {
  return request('/api/v1/llm/report', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ task_id: taskId }),
  })
}

// 报告 Word(.docx) 下载：后端报告生成时已把 .docx 路径写入 result_files（复用
// /tasks/<id>/download 端点自动产出的下载 URL）。找到 .docx 键并打开；无则返回 false
//（Word 未生成，调用方提示或回退 markdown）。
export function downloadReportFile(task) {
  const docxKey = Object.keys(task?.result_files || {}).find((k) => String(k).toLowerCase().endsWith('.docx'))
  if (docxKey && task.result_files[docxKey]) {
    window.open(task.result_files[docxKey], '_blank')
    return true
  }
  return false
}

// 报告 Word 未落盘时的兜底：纯前端把四段式 result_data.report 序列化成 Markdown 导出
// （后端 python-docx 缺失 / 报告降级时保证下载入口始终可用，与 downloadReportFile 配对）。
// 三处下载入口（ResultNode/ReportDialog/AiChatNode）共用，避免各持一份实现。
export function downloadReportMarkdown(task, report) {
  const lines = []
  const push = (s) => { if (s) lines.push(String(s).trim()) }
  push(`# ${task?.module || ''} 任务报告 #${task?.task_id}`)
  push('')
  if (task?.status) push(`> 任务状态：${task.status}`)
  if (report?.generated_at) push(`> 生成时间：${report.generated_at}`)
  push('')
  push('## 结论'); push(report?.summary || ''); push('')
  if (report?.spatial_desc) { push('## 空间分布'); push(report.spatial_desc); push('') }
  if (report?.confidence) { push('## 置信度'); push(report.confidence); push('') }
  ;(report?.sections || []).forEach((s) => {
    if (s?.heading) { push(`## ${s.heading}`); push(s.content || ''); push('') }
  })
  if ((report?.appendix || []).length) {
    push('## 附表')
    report.appendix.forEach((a) => {
      if (a?.title) { push(`### ${a.title}`); push(a.content || ''); push('') }
    })
  }
  const name = `${task?.module || 'task'}-task-${task?.task_id}-report.md`
  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = name
  document.body.appendChild(a); a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  ElMessage.success('报告已下载')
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
// approvedPlan：Lead 计划确认后重发（跳过计划段直接执行）
// approvedWorkflow：WorkflowTool 通用流水线计划确认后重发（R1，mode=plan_workflow 时带
//   {workflow_id, inputs} 重发 → 后端真正启动流水线返回 run_id）
export function parseParams({ module, message, history, files, conversationId, tifFile, tifRef, tifFiles, tifRefs, signal, approvedPlan, approvedWorkflow }) {
  const form = new FormData()
  if (module) form.append('module', module)
  form.append('message', message)
  if (history?.length) form.append('history', JSON.stringify(history))
  if (files?.length) form.append('files', JSON.stringify(files))
  if (conversationId != null) form.append('conversation_id', String(conversationId))
  if (tifFile) form.append('tif_file', tifFile)
  if (tifRef) form.append('tif_ref', tifRef)
  // 全量时相（双时相/多时相）：tif_files 多同名、tif_refs JSON 数组
  for (const f of tifFiles || []) if (f) form.append('tif_files', f)
  if (tifRefs?.length) form.append('tif_refs', JSON.stringify(tifRefs))
  if (approvedPlan) form.append('approved_plan', JSON.stringify(approvedPlan))
  if (approvedWorkflow) form.append('approved_workflow', JSON.stringify(approvedWorkflow))
  return request('/api/v1/llm/parse', { method: 'POST', body: form, signal })
}

// 停止当前对话：写入后端 Redis 取消令牌，正在执行的 parse 链路轮询命中即中断
// scope：round=停本轮（默认），loop=停执行循环（已完成子 agent 结果保留）
export function cancelParse({ conversationId, scope = 'round' }) {
  return request('/api/v1/llm/cancel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ conversation_id: conversationId, scope }),
  })
}

// ---- Lead 执行循环（SSE）----
// POST /api/v1/llm/stream：按已确认计划连续委派子 agent，返回 SSE 事件流
// 事件：plan / agent_started / agent_finished / agent_confirm_request / agent_trace / done
// workflowRunId：WorkflowTool 模式（可选）——提供时后端走流水线执行（事件含 workflow_started）
// onEvent：每收到一个事件回调 {event, ...payload}；signal 用于「停止」中止
export async function streamExecution({ conversationId, plan, workflowRunId, message, tifFile, tifRef, tifFiles, tifRefs, signal, onEvent }) {
  const form = new FormData()
  form.append('conversation_id', String(conversationId))
  if (plan) form.append('plan', JSON.stringify(plan))
  if (workflowRunId) form.append('workflow_run_id', workflowRunId)
  if (message) form.append('message', message)
  if (tifFile) form.append('tif_file', tifFile)
  if (tifRef) form.append('tif_ref', tifRef)
  for (const f of tifFiles || []) if (f) form.append('tif_files', f)
  if (tifRefs?.length) form.append('tif_refs', JSON.stringify(tifRefs))
  const res = await fetch('/api/v1/llm/stream', { method: 'POST', body: form, signal })
  if (!res.ok) {
    const data = await res.json().catch(() => ({}))
    throw new Error(data.error || data.detail || `执行循环失败 (${res.status})`)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let idx
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const chunk = buffer.slice(0, idx)
      buffer = buffer.slice(idx + 2)
      const dataLine = chunk.split('\n').find((l) => l.startsWith('data: '))
      if (dataLine) {
        try {
          onEvent(JSON.parse(dataLine.slice(6)))
        } catch { /* 忽略单条坏事件 */ }
      }
    }
  }
  return { done: true }
}

// 确认点上行：POST /api/v1/llm/confirm（body confirm_id + approved + 可选 feedback）
// SSE 执行循环中子 agent 触发 request_user_confirm 时，用户在弹窗作答后调用
export function confirmPoint({ confirmId, approved = true, feedback = '' }) {
  return request('/api/v1/llm/confirm', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm_id: confirmId, approved, feedback: feedback || undefined }),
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
