import { MODULES, getModule } from '../modules'
import { fetchTask } from '../api'

// ---------------- 本地 mock 意图解析引擎 ----------------
// 返回 { reply: string, actions: [{type, value}...] }
// actions 由 store.runActions 执行，驱动下游节点自动配置（模拟 agentic 工具调用）

const ALGO_ALIAS = {
  '叶绿素': 'CHI', '叶绿素浓度': 'CHI',
  '悬浮固体': 'TSS', '悬浮泥沙': 'TSS', 'tss': 'TSS',
  '透明度': 'SD', 'sd': 'SD',
  '水华': 'WBI', 'wbi': 'WBI',
  '浊度': 'ZD', 'zd': 'ZD',
  '黄藻': 'HUANG', 'huang': 'HUANG',
}

const MODULE_KEYWORDS = {
  '水质': 'water_auto', '反演': 'water_auto', '水质反演': 'water_auto',
  '黑臭': 'black_water', '黑臭水体': 'black_water',
  '水面侵占': 'leg_ena', '侵占水面': 'leg_ena',
  '耕地侵占': 'leg_occupy_land', '占用耕地': 'leg_occupy_land', '违法占地': 'leg_occupy_land',
  '悬浮泥沙': 'leg_tsm', '非法排污': 'leg_tsm', '排污': 'leg_tsm',
  '大气': 'atmos_trace', '污染轨迹': 'atmos_trace',
  '林地': 'forest_land_optics', '光学变化': 'forest_land_optics', '森林': 'forest_land_optics',
  '植被退化': 'vgt_des', '沙漠化': 'vgt_des', '荒漠化': 'vgt_des',
  '连通域': 'clip_connectfunc', '河流': 'clip_connectfunc',
  '土壤': 'est_ph', 'ph': 'est_ph', '土壤ph': 'est_ph',
  '海域': 'sea_ea', '海洋': 'sea_ea',
}

function buildModuleReply(module) {
  const params = module.params.filter((p) => p.required).map((p) => p.label).join('、')
  let fileDesc = '一个'
  if (module.key === 'vgt_des') fileDesc = '2 个（indextask 单时相模式 1 个）'
  else if (module.minFiles) fileDesc = `至少 ${module.minFiles} 个`
  return [
    `已为你选择「${module.label}」${module.icon}，接下来请按顺序完成：`,
    `1. 在上传节点添加 ${fileDesc} TIF 影像`,
    `2. 检查右侧参数表单${params ? `（注意必填项：${params}）` : ''}，可自行调整`,
    `3. 点击「开始执行」提交任务`,
    module.desc ? `\n该模块能力：${module.desc}` : '',
  ].filter(Boolean).join('\n')
}

function parseTaskQuery(text) {
  const m = text.match(/任务\s*[:：#]?\s*(\d+)/i)
  if (!m) return null
  return m[1]
}

export async function mockReply(text, context) {
  const t = text.trim()
  const lower = t.toLowerCase()

  // 1. 查询任务状态
  if (/(任务|进度|状态|查询)/.test(t) && /\d/.test(t)) {
    const taskId = parseTaskQuery(t)
    if (taskId) {
      const module = context.moduleKey
      try {
        const task = await fetchTask(module, taskId)
        const statusText = { pending: '排队中', processing: '处理中', success: '已完成', failed: '失败' }[task.status] || task.status
        const files = task.result_files ? Object.keys(task.result_files).join('、') : '无'
        return {
          reply: `任务 ${taskId}（${module}）：状态 **${statusText}**\n结果文件：${files}`,
          actions: [{ type: 'hint', value: `已查询任务 ${taskId}，状态：${statusText}` }],
        }
      } catch (e) {
        return { reply: `查询任务 ${taskId} 失败：${e.message}`, actions: [] }
      }
    }
  }

  // 2. 模块 + 算法意图（如"帮我做叶绿素浓度反演"）
  let targetModule = null
  let hitKeyword = null
  for (const [kw, mk] of Object.entries(MODULE_KEYWORDS)) {
    if (t.includes(kw)) { targetModule = mk; hitKeyword = kw; break }
  }
  if (targetModule) {
    const module = getModule(targetModule)
    const actions = [{ type: 'setModule', value: module.key }]
    if (targetModule === 'water_auto') {
      for (const [alias, code] of Object.entries(ALGO_ALIAS)) {
        if (t.includes(alias)) { actions.push({ type: 'setParams', value: { algo: code } }); break }
      }
    }
    if (targetModule === 'vgt_des' && t.includes('双时相')) {
      actions.push({ type: 'setParams', value: { algo: 'runtask' } })
    }
    if (targetModule === 'forest_land_optics') {
      if (t.includes('单时相') || t.includes('rl')) actions.push({ type: 'setParams', value: { judgefunction: 'once' } })
      else actions.push({ type: 'setParams', value: { judgefunction: 'twice' } })
    }
    return { reply: buildModuleReply(module), actions }
  }

  // 3. 通用关键词帮助
  if (/(帮助|help|怎么用|教程|指南)/.test(t)) {
    return {
      reply: '我可以：\n- 描述需求自动配置算法模块（如「帮我做水华识别」）\n- 查询任务状态（如「查询任务 12 的状态」）\n- 介绍工作流各节点能力\n\n支持的模块：' + MODULES.map((m) => `${m.label}(${m.key})`).join('、'),
      actions: [],
    }
  }
  if (/节点/.test(t)) {
    return {
      reply: '当前工作流节点：\n01 AI 对话（头节点）→ 02 数据准备 → 03 算法执行 → 04 AI 智能检测（规划中）→ 05 结果输出\nAI 智能检测节点未来将嵌入各算法节点之间，提供参数智能推荐、中间结果质检、异常预警与结果解读。',
      actions: [],
    }
  }
  if (/(你好|hi|hello|嗨|在吗)/.test(lower)) {
    return { reply: '你好！告诉我你想做的遥感检测任务即可，例如：「帮我检测这个区域的黑臭水体」。', actions: [] }
  }
  if (/(ai|智能检测)/.test(t)) {
    return {
      reply: 'AI 智能检测模块规划能力：\n- 参数智能推荐：根据影像特征自动建议算法参数\n- 中间结果质检：节点间自动校验输出质量\n- 异常预警：执行异常自动告警\n- 结果解读：自然语言总结检测结果\n该节点尚未启用，当前为演示占位。',
      actions: [],
    }
  }
  if (/上传|文件|tif|影像/.test(t)) {
    return { reply: '请在「数据准备」节点拖拽上传 TIF 影像（可多选），上传后「算法执行」节点会自动激活。', actions: [{ type: 'hint', value: '请先上传 TIF 影像文件' }] }
  }

  // 4. 兜底
  return {
    reply: '我理解你想执行遥感检测任务。你可以试试：\n- 「帮我做叶绿素浓度反演」\n- 「帮我识别黑臭水体」\n- 「查询任务 5 的状态」\n- 「介绍一下工作流节点」',
    actions: [],
  }
}
