<script setup>
import { computed } from 'vue'
import { ElMessage } from 'element-plus'
import { store, submit, restoreTask, resetWorkflow, clearHistory } from '../../store'

defineProps({ step: { type: Number, required: true } })

const task = computed(() => store.task)

const statusMeta = {
  pending: { text: '排队中', type: 'warning' },
  processing: { text: '处理中', type: 'warning' },
  success: { text: '已完成', type: 'success' },
  failed: { text: '失败', type: 'danger' },
}

const resultFiles = computed(() => Object.entries(task.value?.result_files || {}))

function onClearHistory() {
  clearHistory()
  ElMessage.success('已清空任务历史')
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
</style>