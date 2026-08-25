<script setup>
import { ref, watch, computed } from 'vue'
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

async function settle(approved, modifyOnly = false) {
  if (submitting.value) return
  submitting.value = true
  try {
    // modifyOnly=true：用户只提交修改建议，不确认也不拒绝，子 agent 根据反馈重新规划
    // modifyOnly=false：正常确认/拒绝流程（可附带 feedback）
    await answerLeadConfirm(modifyOnly ? false : approved, feedback.value)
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

// ---- VLM 精修确认门：content.kind ∈ {vector_refine_confirm（对话精修）, refine_confirm（workflow confirm_refine 节点）}
// 时渲染原面/精修面对比 ----
const content = computed(() => store.leadConfirmPending?.content || null)
const isRefineConfirm = computed(() =>
  ['vector_refine_confirm', 'refine_confirm'].includes(content.value?.kind),
)
const confText = computed(() => {
  const c = content.value?.confidence
  return { high: '高', medium: '中', low: '低' }[c] || c || ''
})

// 是否有修改建议（用于控制"提交修改"按钮状态）
const hasFeedback = computed(() => feedback.value.trim().length > 0)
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

      <!-- R2 VLM 精修确认：原面 / 精修面 渲染图并排对比 -->
      <div class="refine-preview" v-if="isRefineConfirm">
        <div class="rv-item">
          <div class="rv-label">原参照面（{{ content.orig_count }} 面）</div>
          <img v-if="content.orig_render" class="rv-img" :src="content.orig_render" alt="原参照面" />
          <div v-else class="rv-empty">无预览</div>
        </div>
        <div class="rv-item">
          <div class="rv-label">精修面（{{ content.refined_count }} 面）</div>
          <img v-if="content.refined_render" class="rv-img" :src="content.refined_render" alt="精修面" />
          <div v-else class="rv-empty">无预览</div>
        </div>
      </div>
      <div class="rv-conf" v-if="isRefineConfirm && confText">置信度：{{ confText }}</div>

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
        <el-button
          size="default"
          type="warning"
          plain
          :disabled="submitting || !hasFeedback"
          @click="settle(false, true)"
        >
          提交修改
        </el-button>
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
.refine-preview { display: flex; gap: 10px; margin-bottom: 8px; }
.rv-item { flex: 1; min-width: 0; }
.rv-label { font-size: 12px; color: var(--ink-3); margin-bottom: 4px; }
.rv-img { width: 100%; border: 1px solid var(--line); border-radius: 6px; }
.rv-empty { height: 60px; display: flex; align-items: center; justify-content: center; color: var(--ink-3); font-size: 12px; border: 1px dashed var(--line); border-radius: 6px; }
.rv-conf { font-size: 12px; color: var(--ink-2); margin-bottom: 10px; }
.options { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.feedback-input { margin-bottom: 14px; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 8px; }
</style>
