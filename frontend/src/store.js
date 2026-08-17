import { reactive, computed } from 'vue'
import { ElMessage } from 'element-plus'
import {
  submitTask, fetchTask,
  listConversations, createConversation, getConversation,
  deleteConversation as deleteConversationApi, summarizeConversation,
  refineVector,
} from './api'
import { MODULES, getModule } from './modules'
import config from './config'

const HISTORY_KEY = 'ai_workflow_history'
const CONV_KEY = 'ai_workflow_conversation'
const REFINE_PREF_KEY = 'bbox_refine_enabled'

// VLM bbox 精修开关偏好（默认开启；localStorage 持久化，'1'/'0'，缺省 true）
function loadBboxRefinePref() {
  const v = localStorage.getItem(REFINE_PREF_KEY)
  return v === null ? true : v === '1'
}

function loadHistory() {
  try {
    return JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]')
  } catch {
    return []
  }
}

function saveHistory(list) {
  localStorage.setItem(HISTORY_KEY, JSON.stringify(list.slice(0, 20)))
}

function loadConvId() {
  const v = localStorage.getItem(CONV_KEY)
  const n = v ? Number(v) : null
  return n && n > 0 ? n : null
}

function saveConvId(id) {
  if (id) localStorage.setItem(CONV_KEY, String(id))
  else localStorage.removeItem(CONV_KEY)
}

function defaultParams(moduleKey) {
  const m = getModule(moduleKey)
  const p = {}
  for (const field of m.params) {
    if (field.default !== undefined) p[field.key] = field.default
  }
  return p
}

export const store = reactive({
  // ---- 节点状态: inactive / ready / running / done / failed ----
  nodeStatus: {
    chat: 'done',
    upload: 'inactive',
    algorithm: 'inactive',
    detect: 'preview',
    refine: 'ready',
    result: 'inactive',
  },

  // ---- 数据准备节点 ----
  uploadFiles: [],
  uploadVersion: 0,

  // ---- 算法区域精修（VLM 参照矢量面精修，开关默认开启）----
  vectorRefineEnabled: loadBboxRefinePref(),  // 沿用 localStorage 键 bbox_refine_enabled
  // 最近一次 parse 的 vector_refinement（skipped 也存，便于节点展示）
  vectorRefinement: null,
  // 自动精修进行中（参数+图像就绪后自动启动，去重/防抖）
  refiningRefine: false,
  // bbox 轻量校验结果（parse 响应 bbox_check）
  bboxCheck: null,
  // 本次精修是否已确认/放弃（已确认则执行不再弹框）
  refineConfirmed: false,
  // 确认用精修面时暂存的 GeoJSON FeatureCollection 字符串，submit 时透传 params.refine_vector
  refineVector: null,
  // 执行前确认弹窗状态（RefineConfirmDialog.vue 消费；askRefineDecision 设置，settle 回传决策）
  refinePending: { visible: false, ref: null, module: null, tifFile: null, province: null, areaName: null, resolve: null },

  // ---- 算法执行节点 ----
  moduleKey: 'water_auto',
  // 模块是否已被用户/大模型明确锁定（锁定后 parse 才把当前模块作为提示传入）
  moduleLocked: false,
  params: defaultParams('water_auto'),
  extraFiles: {},

  // ---- 阶段一：AI 参数解析结果（头节点参数卡片）----
  parseResult: null,

  // ---- 任务 ----
  task: null,
  polling: false,
  history: loadHistory(),

  // ---- AI 对话（头节点）----
  messages: [
    {
      role: 'ai',
      content: '你好，我是遥感影像智能检测工作流助手。可以帮你完成影像检测任务，例如：「帮我做叶绿素浓度反演」或「查询任务 3 的状态」。',
    },
  ],
  aiThinking: false,

  // ---- 对话记忆（长期记忆：MySQL 会话持久化）----
  conversationId: loadConvId(),
  conversations: [],
  contextPercent: 0,
  summary: '',
  summaryTriggered: false,

  // ---- computed 派生状态 ----
  currentModule: computed(() => getModule(store.moduleKey)),
  uploadReady: computed(() => store.uploadFiles.length > 0),
  algorithmReady: computed(() => store.uploadReady && !!store.moduleKey),
})

// ---------------- AI 动作执行 ----------------
export function runActions(actions) {
  if (!actions || !actions.length) return
  for (const act of actions) {
    if (act.type === 'setModule') {
      setModule(act.value)
      pushNode('algorithm')
      ElMessage.success(`已自动选择模块：${getModule(act.value)?.label || act.value}`)
    } else if (act.type === 'setParams') {
      Object.assign(store.params, act.value)
      ElMessage.success('已自动填充 AI 建议参数')
    } else if (act.type === 'hint') {
      ElMessage.info(act.value)
    }
  }
}

export function setModule(key) {
  if (!getModule(key)) return
  store.moduleKey = key
  store.moduleLocked = true
  store.params = defaultParams(key)
  store.extraFiles = {}
}

export function setParams(partial) {
  Object.assign(store.params, partial)
}

// 算法区域精修开关：写入偏好并同步 rail 状态（不主动清已有精修，避免误删）
export function setVectorRefineEnabled(val) {
  store.vectorRefineEnabled = val
  localStorage.setItem(REFINE_PREF_KEY, val ? '1' : '0')
  store.nodeStatus.refine = val ? 'ready' : 'inactive'
}

export function applyParseResult(result) {
  if (!result) return
  // kb / direct / search 等对话类结果不填充参数表单、不推算法/结果节点
  if (result.mode && result.mode !== 'parse') return
  if (result.module && getModule(result.module)) {
    setModule(result.module)
  }
  if (result.params) {
    Object.assign(store.params, result.params)
  }
  // 矢量面精修元数据 + bbox 轻量校验独立存，供新节点展示与执行前确认；每轮解析重置确认态
  store.vectorRefinement = result.vector_refinement || null
  store.bboxCheck = result.bbox_check || null
  store.refineVector = null
  store.refineConfirmed = false
  // 新一轮解析清掉可能残留的弹窗状态（避免 resolve 悬挂）
  if (store.refinePending?.visible) {
    store.refinePending.visible = false
    store.refinePending.resolve = null
  }
  pushNode('algorithm')
  pushNode('result')
  store.parseResult = result
  if (result.missing_fields?.length) {
    ElMessage.warning(`参数缺少：${result.missing_fields.join('、')}，可在表单中补充`)
  } else {
    ElMessage.success('已自动填充 AI 解析参数')
  }
}

export function clearParseResult() {
  store.parseResult = null
}

// ---------------- 对话记忆（长期记忆：会话管理）----------------
export async function ensureConversation() {
  if (store.conversationId) return store.conversationId
  const c = await createConversation('')
  store.conversationId = c.id
  saveConvId(c.id)
  return c.id
}

export async function loadConversations() {
  try {
    const d = await listConversations()
    store.conversations = d.results || []
  } catch {
    store.conversations = []
  }
}

export async function loadConversation(id) {
  const d = await getConversation(id)
  store.conversationId = d.id
  saveConvId(d.id)
  store.contextPercent = d.context_percent || 0
  store.summary = d.summary || ''
  store.summaryTriggered = false
  const msgs = (d.messages || []).map((m) => {
    if (m.role === 'system') return { role: 'system', content: m.content }
    if (m.role === 'assistant') return { role: 'ai', content: m.content, _data: m.data }
    return { role: 'user', content: m.content }
  })
  if (msgs.length) store.messages = msgs
  // 重建参数卡片：取最后一条带 module 的 assistant 消息
  store.parseResult = null
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i]._data && msgs[i]._data.module) {
      applyParseResult(msgs[i]._data)
      break
    }
  }
}

// 新会话：立即创建新 Conversation（id 递增）并切换到新 id，消息窗口清空；
// 历史会话列表保留不移除（可随时从下拉切换查看/继续）
export async function startNewConversation() {
  const c = await createConversation('')
  store.conversationId = c.id
  saveConvId(c.id)
  store.contextPercent = 0
  store.summary = ''
  store.summaryTriggered = false
  store.parseResult = null
  store.moduleLocked = false
  store.moduleKey = 'water_auto'
  store.params = defaultParams('water_auto')
  store.extraFiles = {}
  store.vectorRefinement = null
  store.bboxCheck = null
  store.refineVector = null
  store.refineConfirmed = false
  store.refinePending = { visible: false, ref: null, module: null, tifFile: null, province: null, areaName: null, resolve: null }
  store.messages = [
    {
      role: 'ai',
      content: '你好，我是遥感影像智能检测工作流助手。可以帮你完成影像检测任务，例如：「帮我做叶绿素浓度反演」或「查询任务 3 的状态」。',
    },
  ]
  await loadConversations() // 刷新历史会话列表（包含刚创建的新会话，不移除历史）
}

// 页面载入时恢复上次会话（长期记忆跨刷新），失败则清理并只列历史
export async function restoreConversation() {
  const saved = loadConvId()
  try {
    if (saved) await loadConversation(saved)
  } catch {
    saveConvId(null)
    store.conversationId = null
  } finally {
    await loadConversations()
  }
}

export async function manualSummarize() {
  if (!store.conversationId) return
  const r = await summarizeConversation(store.conversationId)
  store.contextPercent = r.context_percent ?? store.contextPercent
  store.summary = r.summary ?? store.summary
  if (r.summary_triggered) {
    store.summaryTriggered = true
    store.messages.push({ role: 'system', content: '已将当前对话手动压缩为摘要，原始消息仍在历史会话中。' })
  }
}

export async function removeConversation(id) {
  try {
    await deleteConversationApi(id)
  } catch {
    // 删除失败静默（会话可能已被清理）
  }
  if (store.conversationId === id) startNewConversation()
  await loadConversations()
}

function pushNode(name) {
  if (store.nodeStatus[name] === 'inactive') store.nodeStatus[name] = 'ready'
}

export function onFilesChanged(files) {
  store.uploadFiles = files
  store.nodeStatus.upload = files.length ? 'done' : 'inactive'
  pushNode('algorithm')
  pushNode('result')
}

export function onParamsFilled(valid) {
  store.nodeStatus.algorithm = valid ? 'ready' : 'inactive'
}

// ---------------- 任务提交与轮询 ----------------
// ---- 算法区域精修：自动启动（skill）----
// 参数（module/province/area_name）与 TIF 图像就绪后自动调 /bbox_refine 启动精修，
// 结果写入 store.vectorRefinement 走既有弹窗确认链路。去重/防抖：
// - 仅当尚无 vectorRefinement（parse 未产出）时触发，避免与对话解析双跑；
// - 800ms 防抖吸收参数编辑连发；refiningRefine 防并发；
// - 失败静默（节点空态即可，不阻断流程）。
let _refineDebounce = null
let _refineSeq = 0

export function maybeAutoRefine() {
  if (!store.vectorRefineEnabled) return
  if (!store.uploadReady) return
  if (!store.moduleLocked) return
  const province = store.params.province || store.params.areaname || store.params.name
  const areaName = store.params.area_name || store.params.areaname
  if (!province || !areaName) return
  if (store.vectorRefinement || store.refiningRefine) return

  const seq = ++_refineSeq
  if (_refineDebounce) clearTimeout(_refineDebounce)
  _refineDebounce = setTimeout(async () => {
    if (seq !== _refineSeq) return
    const tifFile = store.uploadFiles[0]?.raw || store.uploadFiles[0] || null
    if (!tifFile) return
    store.refiningRefine = true
    try {
      const fresh = await refineVector({ module: store.moduleKey, tifFile, province, areaName })
      if (fresh && !fresh.error) {
        store.vectorRefinement = fresh
        if (fresh.bbox_check) store.bboxCheck = fresh.bbox_check
        store.nodeStatus.refine = 'ready'
      }
    } catch (e) {
      console.warn('自动精修失败（静默）:', e)
    } finally {
      store.refiningRefine = false
    }
  }, 800)
}

// ---- 算法区域精修：执行前一律弹窗（由 RefineConfirmDialog.vue 渲染）----
// askRefineDecision：设置待确认状态并返回 Promise；对话框 settleRefineDecision 回传决策。
// 只要启用精修且本轮有 vector_refinement（无论 skipped/degraded/无变化），都必须弹窗展示并由用户决定，绝不静默。
export function askRefineDecision(ref, opts = {}) {
  const params = store.params || {}
  store.refinePending = {
    visible: true,
    ref,
    module: store.moduleKey,
    tifFile: store.uploadFiles[0]?.raw || store.uploadFiles[0] || null,
    province: opts.province || params.province || params.areaname || params.name || null,
    areaName: opts.areaName || params.area_name || null,
    resolve: null,
  }
  return new Promise((resolve) => {
    store.refinePending.resolve = resolve
  })
}

export function settleRefineDecision(decision, finalRef) {
  const p = store.refinePending
  if (!p) return
  p.visible = false
  p.ref = finalRef || p.ref
  const resolve = p.resolve
  p.resolve = null
  if (resolve) resolve({ decision, finalRef: p.ref })
}

export async function submit() {
  if (!store.uploadReady) return
  if (!store.moduleKey) return

  // ---- 算法区域精修门控：开关开启 + 本轮有精修结果 → 一律弹窗确认（含无变化/降级/跳过）----
  if (store.vectorRefineEnabled && store.uploadReady && store.vectorRefinement && !store.refineConfirmed) {
    if (store.refinePending?.visible) {
      // 弹窗已打开：避免二次调用覆盖 resolve 导致首个 submit 悬挂
      ElMessage.info('请在精修确认弹窗中完成操作')
      return
    }
    const ref = store.vectorRefinement
    const { decision, finalRef } = await askRefineDecision(ref)
    if (decision === 'cancelled') {
      ElMessage.info('已取消本次执行')
      return
    }
    const chosen = finalRef || ref
    if (decision === 'confirmed' && chosen.refined_polygons) {
      store.refineVector = chosen.refined_polygons
    } else if (decision === 'coarse') {
      store.refineVector = null  // 用原参照面（PG 查询产物）
    }
    store.refineConfirmed = true
    store.nodeStatus.refine = 'done'
  } else if (store.vectorRefineEnabled && store.uploadReady && !store.vectorRefinement && !store.parseResult) {
    // 开关开启 + 有 TIF + 本次会话未做过对话解析 → 提示先对话，不执行
    ElMessage.warning('请先在「AI 对话解析」节点描述需求，触发 VLM 矢量面精修后再执行')
    return
  }

  const items = store.uploadFiles
  const direct = []
  const refs = []
  for (const f of items) {
    const raw = f.raw || f
    const ref = f.__previewRef
    if (ref) refs.push(ref)
    else direct.push(raw)
  }
  const params = { ...store.params }
  // 任务级覆写：确认用精修面时透传 params.refine_vector（GeoJSON），算法 create_shp 后覆写
  if (store.refineVector) params.refine_vector = store.refineVector
  const module = store.moduleKey
  store.nodeStatus.algorithm = 'running'
  store.nodeStatus.result = 'running'
  store.task = { module, status: 'pending', task_id: null }
  try {
    const res = await submitTask(module, direct, params, store.extraFiles, refs)
    store.task = { module, ...res }
    saveHistory([
      { module, task_id: res.task_id, created_at: new Date().toLocaleString() },
      ...store.history,
    ])
    store.history = loadHistory()
    startPolling()
  } catch (e) {
    store.nodeStatus.algorithm = 'failed'
    store.nodeStatus.result = 'failed'
    store.task = { module, status: 'failed', error_message: e.message }
    ElMessage.error(e.message)
  }
}

export function startPolling() {
  stopPolling()
  store.polling = true
  const tick = async () => {
    if (!store.task?.task_id) return
    try {
      const t = await fetchTask(store.task.module, store.task.task_id)
      store.task = { ...store.task, ...t }
      if (t.status === 'success' || t.status === 'failed') {
        stopPolling()
        store.nodeStatus.result = t.status === 'success' ? 'done' : 'failed'
        store.nodeStatus.algorithm = 'done'
        if (t.status === 'success') ElMessage.success('任务执行完成')
        else ElMessage.error(t.error_message || '任务执行失败')
      }
    } catch (e) {
      stopPolling()
      store.nodeStatus.result = 'failed'
      ElMessage.error(e.message)
    }
  }
  tick()
  store.pollTimer = setInterval(tick, config.POLL_INTERVAL)
}

export function stopPolling() {
  store.polling = false
  if (store.pollTimer) {
    clearInterval(store.pollTimer)
    store.pollTimer = null
  }
}

export async function restoreTask(item) {
  stopPolling()
  try {
    const t = await fetchTask(item.module, item.task_id)
    store.task = { module: item.module, ...t }
    store.nodeStatus.result = t.status === 'success' ? 'done' : t.status === 'failed' ? 'failed' : 'running'
    if (t.status === 'pending' || t.status === 'processing') startPolling()
    ElMessage.success(`已恢复任务 ${item.task_id}`)
  } catch (e) {
    ElMessage.error(e.message)
  }
}

export function resetWorkflow() {
  stopPolling()
  store.uploadFiles = []
  store.extraFiles = {}
  store.params = defaultParams(store.moduleKey)
  store.parseResult = null
  store.moduleLocked = false
  store.task = null
  store.vectorRefinement = null
  store.bboxCheck = null
  store.refineVector = null
  store.refineConfirmed = false
  store.refinePending = { visible: false, ref: null, module: null, tifFile: null, province: null, areaName: null, resolve: null }
  store.nodeStatus = {
    chat: 'done', upload: 'inactive', algorithm: 'inactive', detect: 'preview', refine: 'ready', result: 'inactive',
  }
  store.uploadVersion++
}

export function clearHistory() {
  store.history = []
  localStorage.removeItem(HISTORY_KEY)
}

export { MODULES }
