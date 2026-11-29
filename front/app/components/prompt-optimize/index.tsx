'use client'

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Alert, Button, Input, Modal, Spin } from 'antd'
import { createPromptOptimizeStream } from '@/infrastructure/api/prompt'

export type PromptOptimizeModalProps = {
  open: boolean
  /** 优化目标: system=系统角色指令, user=用户输入模板 */
  promptType: 'system' | 'user'
  /** 节点类型上下文: OnlineLLM | VQA | Prompt(提示词库) */
  nodeKind?: string
  /** 待优化的提示词原文 */
  originalPrompt: string
  onClose: () => void
  /** 用户采纳优化结果时回调(不会自动修改原文) */
  onAdopt: (text: string) => void
}

type Phase = 'streaming' | 'done' | 'error'

/** 提取 {变量} 占位符集合 */
const extractVariables = (text: string): Set<string> => {
  const result = new Set<string>()
  const pattern = /\{([^{}\n]+)\}/g
  let match: RegExpExecArray | null
  while ((match = pattern.exec(text || '')) !== null)
    result.add(match[1].trim())

  return result
}

/** 提示词 AI 优化弹窗: 流式展示优化结果, 用户可微调后采纳或放弃 */
const PromptOptimizeModal: React.FC<PromptOptimizeModalProps> = ({
  open,
  promptType,
  nodeKind,
  originalPrompt,
  onClose,
  onAdopt,
}) => {
  const abortRef = useRef<AbortController | null>(null)
  const [phase, setPhase] = useState<Phase>('streaming')
  const [streamText, setStreamText] = useState('')
  const [resultText, setResultText] = useState('')
  const [explanation, setExplanation] = useState('')
  const [errorMsg, setErrorMsg] = useState('')
  const [errorCode, setErrorCode] = useState('')
  const [instruction, setInstruction] = useState('')
  const [genCount, setGenCount] = useState(0)
  const [adopting, setAdopting] = useState(false)

  const stopStream = useCallback(() => {
    abortRef.current?.abort()
    abortRef.current = null
  }, [])

  const startGenerate = useCallback((userInstruction: string) => {
    stopStream()
    setPhase('streaming')
    setStreamText('')
    setResultText('')
    setExplanation('')
    setErrorMsg('')
    setErrorCode('')

    const controller = new AbortController()
    abortRef.current = controller

    createPromptOptimizeStream(
      {
        body: {
          prompt: originalPrompt,
          prompt_type: promptType,
          node_kind: nodeKind || 'Prompt',
          instruction: userInstruction,
        },
      },
      {
        onData: (chunk) => {
          if (chunk)
            setStreamText(prev => prev + chunk)
        },
        onFinish: (payload) => {
          // ssePost 的 onFinish 收到的是完整事件对象 {event:'finish', data:{prompt, explanation}}
          const d = payload?.data || payload || {}
          setResultText(d.prompt || '')
          setExplanation(d.explanation || '')
          setPhase('done')
        },
        onError: (msg: string, code?: string) => {
          setErrorMsg(msg || '优化失败')
          setErrorCode(code || '')
          setPhase('error')
        },
        getAbortController: (c) => {
          if (controller.signal.aborted)
            c.abort()
          else
            abortRef.current = c
        },
      },
    )
  }, [originalPrompt, promptType, nodeKind, stopStream])

  // 弹窗打开时自动开始优化; 关闭时中断请求
  useEffect(() => {
    if (open) {
      setInstruction('')
      setGenCount(c => c + 1)
    }
    else {
      stopStream()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  // genCount 变化触发(重新)生成; 首次打开时 instruction 为空
  useEffect(() => {
    if (open && genCount > 0)
      startGenerate(instruction)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [genCount])

  useEffect(() => stopStream, [stopStream])

  // 变量占位符软校验: 优化结果缺失/新增变量时警告(允许仍采纳)
  const variableWarning = useMemo(() => {
    if (phase !== 'done')
      return ''
    const before = extractVariables(originalPrompt)
    const after = extractVariables(resultText)
    const missing = [...before].filter(v => !after.has(v))
    const added = [...after].filter(v => !before.has(v))
    if (missing.length === 0 && added.length === 0)
      return ''
    const parts = []
    if (missing.length > 0)
      parts.push(`缺失变量: {${missing.join('} {')}}`)
    if (added.length > 0)
      parts.push(`新增变量: {${added.join('} {')}}`)
    return `优化结果的变量占位符与原文不一致(${parts.join(';')}),采纳后相关变量引用可能失效,请检查。`
  }, [phase, originalPrompt, resultText])

  const displayText = phase === 'done' ? resultText : streamText

  const handleAdopt = () => {
    setAdopting(true)
    try {
      onAdopt(resultText.trim())
      onClose()
    }
    finally {
      setAdopting(false)
    }
  }

  const isSystem = promptType === 'system'
  const typeLabel = isSystem ? '系统角色指令' : '用户输入模板'

  return (
    <Modal
      open={open}
      title={<span>AI 优化提示词 · {typeLabel}</span>}
      onCancel={() => {
        if (phase === 'streaming')
          stopStream()
        onClose()
      }}
      width={720}
      destroyOnClose
      footer={
        <div className="flex items-center justify-between">
          <div>
            {phase === 'streaming' && (
              <Button onClick={() => { stopStream(); setPhase('error'); setErrorMsg('已手动停止') }}>停止生成</Button>
            )}
            {phase !== 'streaming' && (
              <Button onClick={() => setGenCount(c => c + 1)}>重新生成</Button>
            )}
          </div>
          <div className="space-x-2">
            <Button onClick={onClose}>放弃</Button>
            <Button
              type="primary"
              disabled={phase !== 'done' || !resultText.trim()}
              loading={adopting}
              onClick={handleAdopt}
            >
              采纳
            </Button>
          </div>
        </div>
      }
    >
      {/* 原提示词 */}
      <div className="mb-3">
        <div className="mb-1 text-sm font-medium text-gray-700">当前提示词</div>
        <Input.TextArea
          value={originalPrompt}
          readOnly
          autoSize={{ minRows: 2, maxRows: 5 }}
          className="bg-gray-50 text-gray-500"
        />
      </div>

      {/* 附加优化要求(仅生成前可填) */}
      {phase === 'streaming' && streamText === '' && (
        <div className="mb-3">
          <div className="mb-1 text-sm font-medium text-gray-700">优化要求(可选)</div>
          <Input
            placeholder="如:更简洁 / 增加输出 JSON 的要求"
            value={instruction}
            onChange={e => setInstruction(e.target.value)}
            onPressEnter={() => setGenCount(c => c + 1)}
          />
        </div>
      )}

      {/* 未配置系统模型的引导 */}
      {errorCode === 'system_model_not_set' && (
        <Alert
          className="mb-3"
          type="warning"
          showIcon
          message="尚未配置 AI 优化使用的系统模型"
          description="请联系管理员在工作空间管理 → 用户组管理的 AI 能力配置中,为「提示词智能优化」选择模型。管理员可点击下方「重新生成」前的配置入口前往设置。"
        />
      )}

      {/* 请求失败 */}
      {phase === 'error' && errorCode !== 'system_model_not_set' && (
        <Alert className="mb-3" type="error" showIcon message={errorMsg || '优化失败,请重试'} />
      )}

      {/* 优化结果 */}
      <div>
        <div className="mb-1 text-sm font-medium text-gray-700">
          优化结果
          {phase === 'streaming' && <Spin size="small" className="ml-2" />}
        </div>
        {phase === 'done'
          ? (
            <Input.TextArea
              value={resultText}
              onChange={e => setResultText(e.target.value)}
              autoSize={{ minRows: 6, maxRows: 14 }}
              placeholder="优化结果"
            />
          )
          : (
            <div
              className="rounded-md border border-gray-200 p-3 text-sm whitespace-pre-wrap break-words"
              style={{ minHeight: 120, maxHeight: 320, overflowY: 'auto' }}
            >
              {displayText}
              {phase === 'streaming' && <span className="animate-pulse">▌</span>}
            </div>
          )}
      </div>

      {/* 优化说明(折叠展示) */}
      {phase === 'done' && explanation && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-gray-500 select-none">查看优化说明</summary>
          <div className="mt-1 rounded-md bg-gray-50 p-2 text-xs text-gray-600 whitespace-pre-wrap">{explanation}</div>
        </details>
      )}

      {/* 变量占位符软校验警告 */}
      {variableWarning && (
        <Alert className="mt-2" type="warning" showIcon message={variableWarning} />
      )}
    </Modal>
  )
}

export default PromptOptimizeModal
