<script setup>
import { ref } from 'vue'
import { ElMessage } from 'element-plus'
import { store } from '../../store'

defineProps({ step: { type: Number, required: true } })

const capabilities = [
  { name: '参数智能推荐', desc: '根据影像特征自动建议算法参数' },
  { name: '中间结果质检', desc: '在算法节点间校验输出质量' },
  { name: '异常预警', desc: '执行异常自动检测与告警' },
  { name: '结果解读', desc: '用自然语言总结检测结果' },
]

const cfg = ref({
  apiBase: localStorage.getItem('ai_detect_api') || '',
})

function saveCfg() {
  localStorage.setItem('ai_detect_api', cfg.value.apiBase)
  ElMessage.success('已保存 AI 节点配置（预留）')
}
</script>

<template>
  <div class="detect-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: store?.nodeStatus?.detect === 'preview' }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">AI 智能检测</h3>
      <span class="node-flex"></span>
      <el-tag size="small" type="info" effect="plain">规划中 · 预留节点</el-tag>
    </div>

    <div class="cap-grid">
      <div v-for="c in capabilities" :key="c.name" class="cap-card">
        <div class="cap-name">{{ c.name }}</div>
        <div class="cap-desc">{{ c.desc }}</div>
        <el-tag size="small" type="warning" effect="plain">规划中</el-tag>
      </div>
    </div>

    <el-divider content-position="left">接口配置（预留）</el-divider>
    <div class="cfg-row">
      <el-input v-model="cfg.apiBase" placeholder="AI 节点服务地址（如 http://localhost:8080/ai/detect）" style="max-width: 420px" />
      <el-button type="primary" plain @click="saveCfg">保存配置</el-button>
    </div>
  </div>
</template>

<style scoped>
.cap-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
/* 虚线框 = 制图学「未定稿」约定，呼应本节点为预留能力 */
.cap-card {
  border: 1px dashed var(--line);
  border-radius: 8px;
  padding: 12px;
  text-align: center;
  background: transparent;
}
.cap-name { font-size: 13px; font-weight: 600; margin-bottom: 4px; }
.cap-desc { color: var(--ink-2); font-size: 12px; line-height: 1.5; margin-bottom: 8px; }
.cfg-row { display: flex; gap: 8px; }
:deep(.el-divider__text) { font-size: 12px; color: var(--ink-3); }
:deep(.el-divider--horizontal) { border-color: var(--line-2); }
</style>
