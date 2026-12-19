// 模型思考能力元数据: 与后端 parts/models_hub/model_list.py get_model_thinking_meta 保持一致
// (两处规则必须同步修改)
// type: none=不思考 / toggle=可开关 / always=思考不可关(如 DeepSeek-R1、QwQ)
export type ThinkingMeta = {
  type: 'none' | 'toggle' | 'always'
  kwarg: string | null
  parser: string | null
  default: boolean | null
}

const NONE_META: ThinkingMeta = { type: 'none', kwarg: null, parser: null, default: null }

const EXPLICIT: Record<string, ThinkingMeta> = {
  'Qwen/Qwen3-14B': { type: 'toggle', kwarg: 'enable_thinking', parser: 'qwen3', default: true },
  'Qwen3-32B': { type: 'toggle', kwarg: 'enable_thinking', parser: 'qwen3', default: true },
  'Qwen3-32B-AWQ': { type: 'toggle', kwarg: 'enable_thinking', parser: 'qwen3', default: true },
  'QwQ-32B': { type: 'always', kwarg: null, parser: 'qwen3', default: true },
  'QwQ-32B-AWQ': { type: 'always', kwarg: null, parser: 'qwen3', default: true },
}

// 名称里带这些片段的不是对话 LLM(向量/重排/多模态生成/语音/代码模型), 没有思考能力。
// 必须先于模型族规则判断: 否则 "Qwen/Qwen3-Embedding-8B" 会被 qwen3 规则误判成可开关
const NON_CHAT_MODEL_TOKENS = ['embedding', 'reranker', 'embed', 'vl', 'omni', 'coder', 'tts', 'asr', 'audio', 'speech']

// 按模型名推导思考能力元数据。名称匹配不区分大小写(平台内置清单首字母大写, 自建模型大小写不定)
export const getThinkingMeta = (modelName?: string | null): ThinkingMeta => {
  if (!modelName)
    return { ...NONE_META }
  const lowered = String(modelName).trim().toLowerCase()
  const basename = lowered.split('/').pop() || ''
  if (NON_CHAT_MODEL_TOKENS.some(token => basename.includes(token)))
    return { ...NONE_META }

  for (const key of Object.keys(EXPLICIT)) {
    const name = key.toLowerCase()
    if (lowered === name || lowered.endsWith(`/${name}`) || lowered.includes(name))
      return { ...EXPLICIT[key] }
  }
  if (lowered.includes('qwen3'))
    return { type: 'toggle', kwarg: 'enable_thinking', parser: 'qwen3', default: true }
  if (basename.startsWith('qwq'))
    return { type: 'always', kwarg: null, parser: 'qwen3', default: true }
  if (basename.startsWith('deepseek-r1')) // 含 R1-Distill-*
    return { type: 'always', kwarg: null, parser: 'deepseek_r1', default: true }
  if (basename.startsWith('deepseek-v3.1') || basename.startsWith('deepseek-v3.2'))
    return { type: 'toggle', kwarg: 'thinking', parser: 'deepseek_r1', default: false }
  return { ...NONE_META }
}
