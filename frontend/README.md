# AI 智能检测工作流前端 Demo

基于 **Vue 3 + Vite + Element Plus** 的单页工作流 Demo，对接后端 Django DRF 遥感算法 API（`D:\桌面\api-v2`）。

## 架构

整个页面是一条 **Agentic Workflow 流水线**，AI 对话作为工作流**头节点**：

```
[🤖 AI 对话·头节点] ←→ [📁 数据准备] → [🧮 算法执行] → [🔍 AI 智能检测·预留] → [📊 结果输出]
```

- 左侧：AI 对话面板（意图解析 → 自动配置下游节点参数，模拟 agentic 工具调用）
- 右侧：节点流水线（上传 → 动态参数表单 → 占位 AI 检测节点 → 结果渲染/下载）

## 启动

### 1. 后端（Django，端口 8000）

```powershell
cd D:\桌面\api-v2
python manage.py runserver --settings config.settings
```

### 2. 前端（Vite，端口 5173）

```powershell
cd D:\桌面\api-v2\frontend
npm install
npm run dev
```

访问 http://localhost:5173 （`/api` 已由 Vite 代理转发到 :8000，无需处理 CORS）

## 功能

| 节点 | 说明 |
|------|------|
| 🤖 AI 对话（头节点） | 关键词意图解析（如「帮我做叶绿素浓度反演」→ 自动选择模块并填充参数），支持「查询任务 N 的状态」实时拉取后端数据 |
| 📁 数据准备 | 多文件 TIF 上传（`input_files`），上传后激活下游节点 |
| 🧮 算法执行 | 11 个模块动态表单（bbox / output_name 通用参数 + 各模块专属参数），AI 建议自动填入 |
| 🔍 AI 智能检测 | 预留占位：参数智能推荐 / 中间结果质检 / 异常预警 / 结果解读（规划中） |
| 📊 结果输出 | 提交任务 → 2s 轮询 → PNG 预览 / GeoJSON 概要 / 结果文件下载，本地任务历史可恢复 |

## 接入真实 LLM（AI 对话）

编辑 `src/config.js`：

```js
AI_API_BASE: 'https://your-llm-service',  // 留空 = 本地 mock；填写后自动切换
AI_API_KEY: 'sk-xxx',
AI_MODEL: 'gpt-4o-mini',
```

请求格式为 OpenAI 风格：`POST {AI_API_BASE}/v1/chat/completions`。

AI 智能检测节点的服务地址在页面上「接口配置（预留）」区配置（localStorage 持久化）。

## 目录结构

```
src/
├── config.js          # AI_API_BASE / 轮询间隔 等配置
├── api.js             # process 提交 / task_status 查询封装
├── modules.js         # 11 个算法模块元数据（动态表单）
├── store.js           # 工作流状态机（节点状态 / 任务 / 轮询）
├── mock/chat.js       # AI 意图解析 mock 引擎
└── workflow/
    ├── AiWorkflow.vue # 主页面：左右布局 + 节点链
    └── nodes/         # 5 个可插拔节点组件
```

后续新增 AI 节点只需在 `nodes/` 添加组件并插入 `AiWorkflow.vue` 流水线。

## 构建

```powershell
npm run build   # 产物输出到 dist/
```
