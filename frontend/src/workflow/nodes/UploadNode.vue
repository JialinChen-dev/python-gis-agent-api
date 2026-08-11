<script setup>
import { ElMessage } from 'element-plus'
import { store, onFilesChanged } from '../../store'

defineProps({ step: { type: Number, required: true } })

const accept = '.tif,.tiff'

function beforeUpload(file) {
  const ok = /\.(tif|tiff)$/i.test(file.name)
  if (!ok) ElMessage.warning('仅支持 TIF/TIFF 影像文件')
  return ok
}

function handleChange(uploadFile, uploadFiles) {
  onFilesChanged(uploadFiles)
}

function handleRemove(uploadFile, uploadFiles) {
  onFilesChanged(uploadFiles)
}

function handleExceed() {
  ElMessage.warning('单个任务最多上传 20 个文件')
}
</script>

<template>
  <div class="upload-node">
    <div class="node-bar">
      <span class="node-index" :class="{ active: store.uploadReady }">{{ step < 10 ? '0' + step : step }}</span>
      <h3 class="node-title">数据准备</h3>
      <span class="node-flex"></span>
      <el-tag v-if="store.uploadReady" size="small" type="success" effect="plain">{{ store.uploadFiles.length }} 个文件</el-tag>
      <el-tag v-else size="small" type="info" effect="plain">等待影像</el-tag>
    </div>

    <el-upload
      :key="store.uploadVersion"
      drag multiple :auto-upload="false" :accept="accept"
      :before-upload="beforeUpload" :on-change="handleChange" :on-remove="handleRemove"
      :on-exceed="handleExceed" :limit="20" :file-list="store.uploadFiles"
    >
      <div class="upload-hint">
        <svg class="upload-mark" viewBox="0 0 48 48" fill="none" aria-hidden="true">
          <rect x="3" y="7" width="42" height="34" rx="2" stroke="currentColor" stroke-width="1.6" />
          <path d="M4 31l12-11 10 9 8-7 10 9" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" />
          <circle cx="33" cy="16" r="3.2" stroke="currentColor" stroke-width="1.6" />
        </svg>
        <div class="upload-text">将 TIF 影像拖入此处，或点击选择</div>
        <div class="upload-sub">支持 .tif / .tiff，可多选 · 上传后自动激活后续节点</div>
      </div>
    </el-upload>
  </div>
</template>

<style scoped>
.upload-hint {
  padding: 28px 12px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.upload-mark { width: 44px; height: 44px; color: var(--ink-3); }
.upload-text { font-size: 13px; font-weight: 600; color: var(--ink); }
.upload-sub { font-size: 12px; color: var(--ink-3); }

:deep(.el-upload-dragger) {
  background: transparent;
  border: 1px dashed var(--line);
  border-radius: 8px;
  transition: border-color .25s ease, background-color .25s ease;
}
:deep(.el-upload-dragger:hover) {
  border-color: var(--pine);
  background: rgba(30, 84, 69, .03);
}
</style>
