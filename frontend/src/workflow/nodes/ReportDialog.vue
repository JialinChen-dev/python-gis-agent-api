<script setup>
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { store, closeReportDialog } from '../../store'

// 大报告弹窗（plan §13 交付展示）：单栏、舒适宽度（不占全屏）、底部可下载。
// 由内联面板的醒目「查看完整报告」按钮打开（Q2=C：报告就绪只自动展开内联，不抢焦）。
const visible = computed({
  get: () => store.reportDialogVisible,
  set: (v) => { if (!v) closeReportDialog() },
})
const report = computed(() => store.report)
const task = computed(() => store.task)
const reportSections = computed(() => (report.value?.sections || []).filter((s) => s?.heading))
const reportAppendix = computed(() => (report.value?.appendix || []).filter((s) => s?.title))

const statusText = computed(() => task.value?.status || '')

// 下载报告（Markdown 导出，纯前端）：与 ResultNode/AiChatNode 同源，保证弹窗内下载一致
function onDownloadReport() {
  const r = report.value
  if (!r) { ElMessage.info('暂无报告可下载'); return }
  const lines = []
  const push = (t) => { if (t) lines.push(String(t).trim()) }
  push(`# ${task.value?.module || ''} 任务报告 #${task.value?.task_id}`)
  push('')
  if (statusText.value) push(`> 任务状态：${statusText.value}`)
  if (r.generated_at) push(`> 生成时间：${r.generated_at}`)
  push('')
  push('## 结论'); push(r.summary || ''); push('')
  if (r.spatial_desc) { push('## 空间分布'); push(r.spatial_desc); push('') }
  if (r.confidence) { push('## 置信度'); push(r.confidence); push('') }
  ;(r.sections || []).forEach((s) => { if (s?.heading) { push(`## ${s.heading}`); push(s.content || ''); push('') } })
  if ((r.appendix || []).length) {
    push('## 附表')
    r.appendix.forEach((a) => { if (a?.title) { push(`### ${a.title}`); push(a.content || ''); push('') } })
  }
  const name = `${task.value?.module || 'task'}-task-${task.value?.task_id}-report.md`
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
  <!-- 大报告弹窗：单栏舒适宽度 ~840px，内区可滚动，底部固定操作条 -->
  <el-dialog
    :model-value="visible" title="AI 报告" width="840px"
    top="6vh" class="report-dialog" :close-on-click-modal="true" @update:model-value="visible = $event"
  >
    <div class="report-dialog__body">
      <template v-if="report">
        <div class="rd-head">
          <span class="rd-title">任务报告 #{{ task?.task_id }} · {{ task?.module }}</span>
          <span v-if="report.generated_at" class="rd-time">生成于 {{ report.generated_at }}</span>
        </div>
        <el-divider />
        <section class="rd-section">
          <h4 class="rd-label">结论</h4>
          <p class="rd-text">{{ report.summary || '' }}</p>
        </section>
        <section v-if="report.spatial_desc" class="rd-section">
          <h4 class="rd-label">空间分布</h4>
          <p class="rd-text">{{ report.spatial_desc }}</p>
        </section>
        <section v-if="report.confidence" class="rd-section">
          <h4 class="rd-label">置信度</h4>
          <p class="rd-text">{{ report.confidence }}</p>
        </section>
        <section v-for="(s, i) in reportSections" :key="'s' + i" class="rd-section">
          <h4 class="rd-label">{{ s.heading }}</h4>
          <p class="rd-text">{{ s.content }}</p>
        </section>
        <section v-if="reportAppendix.length" class="rd-section">
          <h4 class="rd-label">附表</h4>
          <div v-for="(a, i) in reportAppendix" :key="'a' + i" class="rd-appendix">
            <div class="rd-app-title">{{ a.title }}</div>
            <pre class="rd-app-content">{{ a.content }}</pre>
          </div>
        </section>
      </template>
      <div v-else class="rd-empty">暂无报告内容。</div>
    </div>
    <template #footer>
      <el-button @click="closeReportDialog">关闭</el-button>
      <el-button type="primary" :disabled="!report" @click="onDownloadReport">下载报告</el-button>
    </template>
  </el-dialog>
</template>

<style scoped>
.report-dialog :deep(.el-dialog__body) { padding: 16px 24px; }
.report-dialog__body {
  max-height: 68vh; overflow-y: auto; padding-right: 4px;
}
.rd-head { display: flex; align-items: center; gap: 12px; }
.rd-title { font-weight: 600; font-size: 14px; color: var(--ink); }
.rd-time { margin-left: auto; font-size: 12px; color: var(--ink-3); }
.rd-section { margin-top: 4px; }
.rd-label { margin: 10px 0 4px; font-size: 13px; color: var(--ink-2); }
.rd-text { margin: 0; font-size: 13.5px; color: var(--ink-2); line-height: 1.8; word-break: break-word; white-space: pre-wrap; }
.rd-appendix { margin-top: 8px; }
.rd-app-title { font-size: 12.5px; color: var(--ink-2); }
.rd-app-content {
  margin: 4px 0 0; padding: 10px 12px;
  background: var(--surface-2); border: 1px solid var(--line-2); border-radius: 6px;
  font-family: var(--mono); font-size: 12px; color: var(--ink-2);
  white-space: pre-wrap; word-break: break-word; overflow: auto; max-height: 220px;
}
.rd-empty { color: var(--ink-3); font-size: 13px; padding: 20px 0; text-align: center; }
</style>