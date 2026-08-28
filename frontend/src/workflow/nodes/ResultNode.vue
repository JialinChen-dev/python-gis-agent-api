<script setup>
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { store, submit, restoreTask, resetWorkflow, clearHistory, refreshTask, stopPolling, openReportDialog } from '../../store'
import { submitTaskReview, fetchReviewEvidence, generateReport } from '../../api'

defineProps({ step: { type: Number, required: true } })

const task = computed(() => store.task)

const statusMeta = {
  pending: { text: '排队中', type: 'warning' },
  processing: { text: '处理中', type: 'warning' },
  success: { text: '已完成', type: 'success' },
  failed: { text: '失败', type: 'danger' },
  pending_review: { text: '待人工复核', type: 'warning' },
  reviewed: { text: '审核通过', type: 'success' },
  rejected: { text: '已驳回', type: 'danger' },
}

const resultFiles = computed(() => Object.entries(task.value?.result_files || {}))

// ---- 审核-反思-重跑闭环展示（plan §10）----
const reviewData = computed(() => task.value?.review_data || {})
const reviewTriggers = computed(() => reviewData.value.triggers || [])
const reviewSuggestions = computed(() => reviewData.value.suggestions || [])
const reviewPendingReason = computed(() => reviewData.value.pending_review_reason || '')
const rerunChildId = computed(() => reviewData.value.rerun_child_id || null)

// 人工复核弹窗
const reviewDialog = ref(false)
const reviewBusy = ref(false)
const reviewDecision = ref('approve')
const reviewFeedback = ref('')
const reviewCorrected = ref('')
const evidenceImg = ref('')
const evidenceLoading = ref(false)

async function openReviewDialog() {
  reviewDecision.value = 'approve'
  reviewFeedback.value = ''
  reviewCorrected.value = ''
  reviewDialog.value = true
  await loadEvidence()
}

async function loadEvidence() {
  if (!task.value) return
  evidenceLoading.value = true
  evidenceImg.value = ''
  try {
    const res = await fetchReviewEvidence(store.task.module, task.value.task_id)
    evidenceImg.value = res.image || ''
  } catch {
    evidenceImg.value = ''
  } finally {
    evidenceLoading.value = false
  }
}

async function submitReview() {
  if (!task.value) return
  reviewBusy.value = true
  let correctedParams
  if (reviewDecision.value === 'reject' && reviewCorrected.value.trim()) {
    try {
      correctedParams = JSON.parse(reviewCorrected.value)
    } catch {
      ElMessage.error('修正参数必须是合法 JSON 对象')
      reviewBusy.value = false
      return
    }
  }
  try {
    await submitTaskReview(store.task.module, task.value.task_id, {
      decision: reviewDecision.value,
      correctedParams,
      feedback: reviewFeedback.value || '',
    })
    reviewDialog.value = false
    ElMessage.success(reviewDecision.value === 'approve' ? '已通过复核' : '已驳回')
    await refreshTask()
  } catch (e) {
    ElMessage.error(e.message)
  } finally {
    reviewBusy.value = false
  }
}

async function followRerun() {
  if (!rerunChildId.value) return
  stopPolling()
  await restoreTask({ module: store.task.module, task_id: rerunChildId.value })
}

// 展示用：审核结论摘要
const reviewVerdictText = computed(() => {
  const v = reviewData.value.verdict
  if (!v) return ''
  return {
    pass: '通过',
    rejected: '未通过（硬错误）',
    not_meet: '未达标',
    pending_review: '待人工',
  }[v] || v
})

function onClearHistory() {
  clearHistory()
  ElMessage.success('已清空任务历史')
}

// ---- AI 报告（plan §13：四段式 summary/spatial_desc/confidence/appendix/sections）----
// report_ready 事件的权威落点是 store.report（report_ready 会写 store.report + 轮询时若终态
// 结果数据被 pending_review 空对象覆盖，task.result_data.report 可能丢失）。故优先 store.report，
// 回退 task.result_data.report（普通 process 任务无 report_ready，靠轮询/手动生成落 task）。
const report = computed(() => store.report || task.value?.result_data?.report || null)

const reportSections = computed(() => (report.value?.sections || []).filter((s) => s?.heading))
const reportAppendix = computed(() => (report.value?.appendix || []).filter((s) => s?.title))

const reportGenerating = ref(false)
const reportRegenerable = computed(() => {
  const s = task.value?.status
  return s === 'reviewed' || s === 'success'
})

async function onGenerateReport() {
  if (!task.value || reportGenerating.value) return
  reportGenerating.value = true
  try {
    await generateReport(task.value.task_id)
    ElMessage.success('报告已生成')
    await refreshTask()
  } catch (e) {
    ElMessage.error(e.message || '报告生成失败')
  } finally {
    reportGenerating.value = false
  }
}

// 追问跳转到对话节点：写入 store.pendingQuestion，AiChatNode watch 后发送（report_qa 意图）
const questionInput = ref('')
function onAskQuestion() {
  const text = questionInput.value.trim()
  if (!text || !task.value) return
  store.pendingQuestion = text
  questionInput.value = ''
  ElMessage.success('已跳转到 AI 对话节点提问')
}

// 下载报告：把四段式 result_data.report 序列化成 Markdown 文本，浏览器端触发下载（无需后端）。
// 报告已随任务详情拉到前端，纯前端导出。
function onDownloadReport() {
  const r = report.value
  if (!r || !task.value) {
    ElMessage.info('暂无报告可下载')
    return
  }
  const lines = []
  const push = (t) => { if (t) lines.push(String(t).trim()) }
  push(`# ${task.value.module || ''} 任务报告 #${task.value.task_id}`)
  push('')
  push(`> 任务状态：${statusMeta[task.value.status]?.text || task.value.status}`)
  if (r.generated_at) push(`> 生成时间：${r.generated_at}`)
  push('')
  push('## 结论')
  push(r.summary || '')
  push('')
  if (r.spatial_desc) { push('## 空间分布'); push(r.spatial_desc); push('') }
  if (r.confidence) { push('## 置信度'); push(r.confidence); push('') }
  ;(r.sections || []).forEach((s) => {
    if (s?.heading) { push(`## ${s.heading}`); push(s.content || ''); push('') }
  })
  if ((r.appendix || []).length) {
    push('## 附表')
    r.appendix.forEach((a) => {
      if (a?.title) { push(`### ${a.title}`); push(a.content || ''); push('') }
    })
  }
  const name = `${task.value.module}-task-${task.value.task_id}-report.md`
  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = name
  document.body.appendChild(a); a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
  ElMessage.success('报告已下载')
}
</script>

<template>
  <div class="result-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: !!task }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">结果输出</h3>
      <span class="node-flex"></span>
      <el-tag size="small" v-if="task" :type="statusMeta[task.status]?.type" effect="plain">
        {{ statusMeta[task.status]?.text }}
      </el-tag>
      <el-tag size="small" type="info" effect="plain" v-else>待执行</el-tag>
    </div>

    <div class="result-actions">
      <el-button
        type="primary" size="large"
        :loading="task?.status === 'pending' || task?.status === 'processing'"
        :disabled="store.nodeStatus.algorithm !== 'ready' && !task"
        @click="submit"
      >
        {{ task ? '重新执行' : '开始执行' }}
      </el-button>
      <el-button v-if="task" @click="resetWorkflow">重置工作流</el-button>
      <span class="hint" v-if="store.nodeStatus.algorithm === 'running'">任务已提交，自动轮询中…</span>
    </div>

    <el-progress
      v-if="task && (task.status === 'pending' || task.status === 'processing')"
      :percentage="task.status === 'processing' ? 60 : 30"
      :indeterminate="true" :duration="1.5"
      :show-text="false" style="margin-bottom: 12px"
    />

    <el-alert
      v-if="task?.status === 'failed'"
      :title="task.error_message || '任务执行失败'" type="error" :closable="false" show-icon
      style="margin-bottom: 12px"
    />

    <!-- 审核闭环状态（plan §10）：结论/触发项/建议/重跑链 -->
    <div v-if="task && Object.keys(reviewData).length" class="review-panel">
      <el-divider content-position="left">AI 审核</el-divider>
      <div class="review-meta">
        <el-tag size="small" type="info" effect="plain">第 {{ reviewData.round ?? task.refine_rounds ?? 0 }} 轮</el-tag>
        <el-tag v-if="reviewVerdictText" size="small" :type="reviewData.verdict === 'pass' ? 'success' : 'danger'" effect="plain">
          结论：{{ reviewVerdictText }}
        </el-tag>
        <el-tag v-if="reviewData.degraded" size="small" type="warning" effect="plain">降级路径</el-tag>
        <el-tag v-if="task.refine_rounds" size="small" effect="plain">重跑轮次 {{ task.refine_rounds }}</el-tag>
      </div>
      <p v-if="reviewData.reason" class="review-reason">{{ reviewData.reason }}</p>
      <p v-if="reviewPendingReason" class="review-reason warn">{{ reviewPendingReason }}</p>
      <p v-if="reviewData.conclusion" class="review-reason ok">{{ reviewData.conclusion }}</p>

      <div v-if="reviewTriggers.length" class="review-list">
        <div v-for="(tr, i) in reviewTriggers" :key="i" class="review-item">
          <el-tag size="small" :type="tr.severity === 'hard' ? 'danger' : 'warning'" effect="plain">
            {{ tr.rule_id }} · {{ tr.severity }}
          </el-tag>
          <span class="review-item-name">{{ tr.name }}</span>
          <span v-if="tr.evidence?.description" class="review-item-ev">{{ tr.evidence.description }}</span>
        </div>
      </div>

      <div v-if="reviewSuggestions.length" class="review-list">
        <div v-for="(s, i) in reviewSuggestions" :key="'s' + i" class="review-item suggest">
          <el-tag size="small" type="info" effect="plain">{{ s.action }}</el-tag>
          <span class="review-item-name">{{ s.target || 'region' }}<template v-if="s.value != null"> = {{ s.value }}</template></span>
          <span v-if="s.confidence" class="review-item-ev">置信 {{ s.confidence }}</span>
        </div>
      </div>

      <div class="review-actions">
        <el-button v-if="task.status === 'pending_review'" type="primary" size="small" @click="openReviewDialog">
          人工复核
        </el-button>
        <el-button v-if="rerunChildId" size="small" @click="followRerun">
          查看第 {{ (reviewData.round ?? 0) + 1 }} 轮重跑结果 #{{ rerunChildId }}
        </el-button>
      </div>
    </div>

    <!-- AI 报告（plan §13）：四段式 + 重新生成 + 追问 -->
    <div v-if="task" class="report-panel">
      <el-divider content-position="left">AI 报告</el-divider>
      <template v-if="report">
        <div class="report-summary">{{ report.summary || '' }}</div>
        <div v-if="report.spatial_desc" class="report-block">
          <div class="report-label">空间分布</div>
          <div class="report-text">{{ report.spatial_desc }}</div>
        </div>
        <div v-if="report.confidence" class="report-block">
          <div class="report-label">置信度</div>
          <div class="report-text">{{ report.confidence }}</div>
        </div>
        <div v-for="(s, i) in reportSections" :key="'s' + i" class="report-block">
          <div class="report-label">{{ s.heading }}</div>
          <div class="report-text">{{ s.content }}</div>
        </div>
        <div v-if="reportAppendix.length" class="report-block">
          <div class="report-label">附表</div>
          <div v-for="(a, i) in reportAppendix" :key="'a' + i" class="report-appendix">
            <div class="report-app-title">{{ a.title }}</div>
            <pre class="report-app-content">{{ a.content }}</pre>
          </div>
        </div>
        <div v-if="report.generated_at" class="report-time">生成于 {{ report.generated_at }}</div>
      </template>
      <div v-else class="report-empty">
        该任务暂未生成报告。终态任务（审核通过/成功）会自动生成，也可点击下方按钮手动生成。
      </div>
      <div class="report-actions">
        <el-button
          size="small" type="primary" plain
          :loading="reportGenerating" :disabled="!reportRegenerable"
          @click="onGenerateReport"
        >{{ report ? '重新生成' : '生成报告' }}</el-button>
        <el-button size="small" :disabled="!report" @click="onDownloadReport">下载报告</el-button>
        <el-button size="small" :disabled="!report" @click="openReportDialog">查看完整报告</el-button>
        <el-input
          v-model="questionInput" size="small" class="report-q-input"
          placeholder="追问：如「为什么北岸浓度高？」（跳转到 AI 对话）"
          @keyup.enter="onAskQuestion"
        />
        <el-button size="small" :disabled="!questionInput.trim()" @click="onAskQuestion">追问</el-button>
      </div>
    </div>

    <template v-if="task">
      <el-divider content-position="left">下载结果</el-divider>
      <div class="file-links">
        <el-link
          v-for="[name, url] in resultFiles" :key="name"
          :href="url" target="_blank" :underline="false" type="primary"
        >
          <span class="dl-glyph" aria-hidden="true">↓</span>{{ name }}
        </el-link>
        <span v-if="!resultFiles.length" class="file-empty">任务无下载文件</span>
      </div>
    </template>

    <div v-if="store.history.length" class="history-head">
      <el-divider content-position="left">本地任务历史</el-divider>
      <el-button size="small" text type="danger" @click="onClearHistory">清空</el-button>
    </div>
    <div class="history">
      <el-tag
        v-for="(h, i) in store.history" :key="i" class="history-item"
        type="info" effect="plain" @click="restoreTask(h)"
      >
        #{{ h.task_id }} · {{ h.module }} · {{ h.created_at }}
      </el-tag>
    </div>

    <!-- 人工复核弹窗（UX7：带证据图 + 触发项/建议 + approve/reject/修正参数） -->
    <el-dialog v-model="reviewDialog" title="人工复核" width="640px" :close-on-click-modal="false">
      <div class="review-dlg">
        <div class="evidence-box">
          <img v-if="evidenceImg" :src="evidenceImg" alt="审核证据图（结果面叠加）" class="evidence-img" />
          <span v-else-if="evidenceLoading" class="evidence-empty">证据图加载中…</span>
          <span v-else class="evidence-empty">无法生成证据图（任务无输入影像）</span>
        </div>
        <div v-if="reviewPendingReason" class="review-reason warn">{{ reviewPendingReason }}</div>
        <div v-if="reviewTriggers.length" class="review-list">
          <div v-for="(tr, i) in reviewTriggers" :key="i" class="review-item">
            <el-tag size="small" :type="tr.severity === 'hard' ? 'danger' : 'warning'" effect="plain">{{ tr.rule_id }}</el-tag>
            <span class="review-item-name">{{ tr.name }}</span>
          </div>
        </div>
        <el-radio-group v-model="reviewDecision" style="margin: 8px 0">
          <el-radio value="approve">通过（接受当前结果）</el-radio>
          <el-radio value="reject">驳回</el-radio>
        </el-radio-group>
        <el-input
          v-if="reviewDecision === 'reject'" v-model="reviewCorrected"
          type="textarea" :rows="3" placeholder='修正参数（JSON 对象，可选），如 {"min_polygon": 800}；留空则仅驳回不重跑'
          class="review-input"
        />
        <el-input v-model="reviewFeedback" placeholder="复核意见（可选）" class="review-input" />
      </div>
      <template #footer>
        <el-button @click="reviewDialog = false">取消</el-button>
        <el-button type="primary" :loading="reviewBusy" @click="submitReview">提交</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.result-actions { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.hint { color: var(--ink-3); font-size: 12px; }
.file-links { display: flex; flex-wrap: wrap; gap: 14px; }
.dl-glyph { font-family: var(--mono); margin-right: 4px; }
.file-empty { color: var(--ink-3); font-size: 12px; }
.history-head { display: flex; align-items: center; gap: 8px; }
.history-head :deep(.el-divider) { flex: 1; margin: 14px 0 4px; }
.history { display: flex; flex-wrap: wrap; gap: 8px; }
.history-item { cursor: pointer; }
:deep(.el-divider__text) { font-size: 12px; color: var(--ink-3); }
:deep(.el-divider--horizontal) { border-color: var(--line-2); }

/* 审核闭环展示 */
.review-panel { margin-bottom: 4px; }
.review-meta { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 6px; }
.review-reason { margin: 4px 0; font-size: 12px; color: var(--ink-2); }
.review-reason.warn { color: #b7791f; }
.review-reason.ok { color: var(--pine, #3e8e7e); }
.review-list { display: flex; flex-direction: column; gap: 4px; margin: 6px 0; max-height: 160px; overflow: auto; }
.review-item { display: flex; align-items: center; gap: 8px; font-size: 12px; }
.review-item.suggest { opacity: .92; }
.review-item-name { color: var(--ink-2); }
.review-item-ev { color: var(--ink-3); font-size: 11px; }
.review-actions { display: flex; gap: 8px; margin-top: 8px; }

/* 人工复核弹窗 */
.review-dlg { display: flex; flex-direction: column; gap: 8px; }
.evidence-box {
  border: 1px solid var(--line-2); border-radius: 6px; overflow: hidden;
  background: var(--surface-2); min-height: 120px;
  display: flex; align-items: center; justify-content: center;
}
.evidence-img { max-width: 100%; max-height: 320px; display: block; }
.evidence-empty { color: var(--ink-3); font-size: 12px; }
.review-input { margin-top: 4px; }

/* AI 报告（plan §13） */
.report-panel { margin-bottom: 4px; }
.report-summary { font-size: 13px; font-weight: 600; color: var(--ink); line-height: 1.6; }
.report-block { margin-top: 8px; }
.report-label { font-size: 12px; color: var(--ink-3); margin-bottom: 2px; }
.report-text { font-size: 13px; color: var(--ink-2); line-height: 1.7; word-break: break-word; }
.report-appendix { margin-top: 6px; }
.report-app-title { font-size: 12px; color: var(--ink-2); }
.report-app-content {
  margin: 4px 0 0; padding: 8px 10px;
  background: var(--surface-2); border: 1px solid var(--line-2); border-radius: 6px;
  font-family: var(--mono); font-size: 11px; color: var(--ink-2);
  white-space: pre-wrap; word-break: break-word; overflow: auto; max-height: 200px;
}
.report-time { margin-top: 8px; font-size: 11px; color: var(--ink-3); }
.report-empty { font-size: 12px; color: var(--ink-3); }
.report-actions { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.report-q-input { flex: 1; min-width: 0; }
</style>
