import type { Fetcher } from 'swr'
import { get, post, ssePost } from './base'
import type { IOnData, IOnError, IOnFinish } from './base'
import type { BaseResponse, PromptAIResponse } from '@/core/data/common'

export const getValidateStatu: Fetcher<BaseResponse, { url: string }> = ({ url }) =>
  get<BaseResponse>(url)

export const getPromptDetail: Fetcher<BaseResponse, { url: string }> = ({ url }) =>
  get<BaseResponse>(url)

export const createCodeAI = ({ url, body }: { url: string; body: Record<string, any> }, otherOptions?: any) => {
  return post(url, { body }, { customTimeout: 1000 * 60 * 5, ...otherOptions }) as Promise<BaseResponse & { message: string }>
}

// ai提示词
export const createPromptAI: Fetcher<PromptAIResponse, { body: Record<string, any> }> = ({ body }) => {
  return post('/apps/workflows/prompt_assistant', { body }, { customTimeout: 1000 * 60 * 5 }) as Promise<PromptAIResponse>
}

// ai优化提示词(SSE 流式)
// onError(msg, code): code 为 'system_model_not_set' 等错误码, 用于前端区分引导
// onFinish(data): data = { prompt: 完整优化结果, explanation: 优化说明 }
export const createPromptOptimizeStream: (
  { body }: { body: Record<string, any> },
  options: {
    onData?: IOnData
    onFinish?: IOnFinish
    onError?: IOnError
    getAbortController?: (abortController: AbortController) => void
  },
) => void = ({ body }, options) => {
  return ssePost('/apps/workflows/prompt_optimize/stream', { body }, options)
}

export const deletePrompt: Fetcher<BaseResponse, { url: string; body: any }> = ({ url, body }) => {
  return post<BaseResponse>(url, { body })
}

export const createPrompt: Fetcher<BaseResponse & { data: string }, { url: string; body: Record<string, any> }> = ({ url, body }) => {
  return post(url, { body }, { customTimeout: 1000 * 60 * 5 }) as Promise<BaseResponse & { data: string }>
}

export const getAdjustList: Fetcher<BaseResponse, { url: string; body: any }> = ({ url, body }) => {
  return post<BaseResponse>(url, { body })
}

export const getPromptList: Fetcher<BaseResponse, { url: string; options: { params?: { page: string; per_page: string } } }> = ({ url, options }) =>
  get<BaseResponse>(url, options)
