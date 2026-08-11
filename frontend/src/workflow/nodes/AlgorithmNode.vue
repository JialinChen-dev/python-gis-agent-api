<script setup>
import { computed, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { MODULES, getModule } from '../../modules'
import { store, setModule, onParamsFilled } from '../../store'

defineProps({ step: { type: Number, required: true } })

const current = computed(() => store.currentModule)

const filled = computed(() => {
  const m = store.currentModule
  for (const p of m.params) {
    if (!p.required) continue
    const v = store.params[p.key]
    if (v === undefined || v === null || v === '') return false
  }
  return true
})

const fileCountOk = computed(() => {
  const m = store.currentModule
  const r = requiredFiles.value
  if (!r) return true
  const n = store.uploadFiles.length
  return n >= r.min && (r.max == null || n <= r.max)
})

const requiredFiles = computed(() => {
  const m = store.currentModule
  if (!m) return null
  if (m.key === 'vgt_des') {
    return store.params.algo === 'indextask' ? { min: 1, max: 1 } : { min: 2, max: 2 }
  }
  if (m.minFiles || m.maxFiles) return { min: m.minFiles || 1, max: m.maxFiles || null }
  return null
})

const ready = computed(() => store.uploadReady && filled.value && fileCountOk.value)

watch(ready, (v) => onParamsFilled(v), { immediate: true })

function onModuleChange(key) {
  setModule(key)
  onParamsFilled(filled.value)
}

function onFileParam(param, file) {
  if (!file) return
  store.extraFiles[param.key] = file.raw
  ElMessage.success(`已上传辅助文件：${file.name}`)
}

function onFileRemove(param) {
  delete store.extraFiles[param.key]
}

const running = computed(() => store.nodeStatus.algorithm === 'running' || store.nodeStatus.result === 'running')

const statusTone = computed(() => {
  if (running.value) return { type: 'warning', text: '执行中' }
  if (ready.value) return { type: 'success', text: '就绪' }
  return { type: 'info', text: '待配置' }
})
</script>

<template>
  <div class="algo-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: ready || running }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">算法执行</h3>
      <span class="node-flex"></span>
      <el-tag size="small" :type="statusTone.type" effect="plain">{{ statusTone.text }}</el-tag>
    </div>

    <el-form label-position="top" size="small" :disabled="running">
      <el-form-item label="算法模块">
        <el-select v-model="store.moduleKey" @change="onModuleChange" style="width: 100%">
          <el-option
            v-for="m in MODULES" :key="m.key" :value="m.key"
            :label="`${m.label}（${m.key}）`"
          />
        </el-select>
        <div class="module-desc" v-if="current">{{ current.desc }}</div>
        <div class="module-desc" v-if="requiredFiles && requiredFiles.min === requiredFiles.max">本模块需要恰好 {{ requiredFiles.min }} 个 TIF 影像</div>
        <div class="module-desc" v-else-if="requiredFiles">本模块至少需要 {{ requiredFiles.min }} 个 TIF 影像</div>
      </el-form-item>

      <el-form-item
        v-for="p in current.params" :key="p.key"
        :label="`${p.label}${p.required ? ' *' : ''}`"
      >
        <el-select
          v-if="p.type === 'select'"
          v-model="store.params[p.key]"
          :placeholder="`选择${p.label}`"
          style="width: 100%"
        >
          <el-option v-for="o in p.options" :key="o.value" :value="o.value" :label="o.label" />
        </el-select>

        <el-switch v-else-if="p.type === 'boolean'" v-model="store.params[p.key]" />

        <el-input-number
          v-else-if="p.type === 'number'"
          v-model="store.params[p.key]"
          :min="p.min" :max="p.max" style="width: 100%"
        />

        <el-upload
          v-else-if="p.type === 'file'"
          :auto-upload="false" :limit="1" :accept="p.accept"
          :on-change="(f, fl) => onFileParam(p, f)" :on-remove="() => onFileRemove(p)"
        >
          <el-button>选择文件</el-button>
        </el-upload>

        <el-input v-else v-model="store.params[p.key]" :placeholder="p.placeholder || p.label" />
        <div class="field-help" v-if="p.help">{{ p.help }}</div>
      </el-form-item>
    </el-form>
  </div>
</template>

<style scoped>
.module-desc { color: var(--ink-2); font-size: 12px; line-height: 1.5; margin-top: 6px; }
.field-help { color: var(--ink-3); font-size: 12px; line-height: 1.4; margin-top: 2px; }
:deep(.el-form-item) { margin-bottom: 16px; }
:deep(.el-form-item__label) { font-size: 12px; color: var(--ink-2); }
</style>
