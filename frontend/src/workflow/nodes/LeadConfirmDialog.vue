<script setup>
import { ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { store, answerLeadConfirm } from '../../store'

// 执行循环确认点弹窗：SSE agent_confirm_request 事件（store.leadConfirmPending）
// 用户在子 agent 执行过程中遇到决策点时作答；feedback 为修改建议（注入子 agent 上下文）
const feedback = ref('')
const submitting = ref(false)

watch(
  () => store.leadConfirmPending?.visible,
  (v) => {
    if (v) feedback.value = ''
  },
)

async function settle(approved) {
  if (submitting.value) return
  submitting.value = true
  try {
    // feedback 为修改建议：确认/拒绝均可附带，注入子 agent 上下文重新规划后续步骤
    await answerLeadConfirm(approved, feedback.value)
  } catch {
    // answerLeadConfirm 已弹错误；保持弹窗让用户重试
    submitting.value = false
    return
  }
  submitting.value = false
}

function onClose() {
  // 关闭弹窗视为拒绝（SSE 侧按拒绝 + notice 处理）
  store.leadConfirmPending.visible = false
}
</script>

<template>
  <el-dialog
    :model-value="!!store.leadConfirmPending?.visible"
    title="执行循环确认"
    width="440px"
    :close-on-click-modal="false"
    @close="onClose"
    append-to-body
  >
    <div class="lead-confirm-body">
      <div class="question">{{ store.leadConfirmPending?.question || '子智能体需要您确认' }}</div>
      <div class="options" v-if="store.leadConfirmPending?.options?.length">
        <el-tag v-for="(o, i) in store.leadConfirmPending.options" :key="i" size="small" effect="plain" class="opt-tag">
          {{ o }}
        </el-tag>
      </div>
      <el-input
        v-model="feedback"
        type="textarea"
        :rows="2"
        placeholder="修改建议（可选，如「西北角那片水体漏标了，加上」）"
        class="feedback-input"
        :disabled="submitting"
      />
      <div class="dialog-actions">
        <el-button size="default" :disabled="submitting" @click="settle(false)">拒绝</el-button>
        <el-button size="default" type="primary" :loading="submitting" @click="settle(true)">
          确认
        </el-button>
      </div>
    </div>
  </el-dialog>
</template>

<style scoped>
.lead-confirm-body { font-size: 13px; }
.question { font-size: 14px; color: var(--ink); line-height: 1.6; margin-bottom: 10px; }
.options { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.feedback-input { margin-bottom: 14px; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 8px; }
</style>
