/**
 * 模型思考能力元数据推导的单元测试
 * 源文件位置: front/infrastructure/utils/thinking-meta.ts
 * 规则与后端 parts/models_hub/model_list.py get_model_thinking_meta 保持一致
 */
import { getThinkingMeta } from '@/infrastructure/utils/thinking-meta'

describe('getThinkingMeta', () => {
  it('Qwen3 系列可开关, 键名 enable_thinking', () => {
    for (const name of ['Qwen/Qwen3-14B', 'Qwen3-32B-AWQ', 'qwen3-14b', 'Qwen/Qwen3-235B-A22B']) {
      expect(getThinkingMeta(name)).toEqual({
        type: 'toggle',
        kwarg: 'enable_thinking',
        parser: 'qwen3',
        default: true,
      })
    }
  })

  it('QwQ / DeepSeek-R1 系列思考不可关', () => {
    expect(getThinkingMeta('Qwen/QwQ-32B').type).toBe('always')
    expect(getThinkingMeta('QwQ-32B-AWQ').type).toBe('always')
    expect(getThinkingMeta('deepseek-ai/DeepSeek-R1-Distill-Qwen-7B').type).toBe('always')
    expect(getThinkingMeta('Qwen/QwQ-32B').kwarg).toBeNull()
  })

  it('DeepSeek-V3.x 可开关, 键名是 thinking', () => {
    expect(getThinkingMeta('DeepSeek-V3.1')).toMatchObject({ type: 'toggle', kwarg: 'thinking', default: false })
    expect(getThinkingMeta('deepseek-ai/DeepSeek-V3.2').type).toBe('toggle')
    expect(getThinkingMeta('deepseek-ai/DeepSeek-V3').type).toBe('none')
  })

  it('不思考的模型返回 none', () => {
    for (const name of ['deepseek-chat', 'Qwen/Qwen2.5-72B-Instruct', 'Qwen1.5-110B-Chat', '', null, undefined]) {
      expect(getThinkingMeta(name)).toEqual({ type: 'none', kwarg: null, parser: null, default: null })
    }
  })

  it('向量 / 重排 / 多模态模型不会被 qwen3 前缀规则误判', () => {
    for (const name of [
      'Qwen/Qwen3-Embedding-8B',
      'Qwen/Qwen3-Reranker-0.6B',
      'Qwen/Qwen3-VL-8B-Instruct',
      'Qwen/Qwen3-Omni-30B-A3B-Instruct',
      'Qwen/Qwen3-Coder-480B-A35B-Instruct',
    ]) {
      expect(getThinkingMeta(name).type).toBe('none')
    }
  })
})
