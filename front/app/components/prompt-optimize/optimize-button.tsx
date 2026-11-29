'use client'

import React from 'react'
import { Tooltip } from 'antd'
import Iconfont from '@/app/components/base/iconFont'
import { usePermitContext } from '@/shared/hooks/permit-context'

type Props = {
  onClick: () => void
  /** 原提示词为空时不允许优化 */
  disabled?: boolean
  className?: string
  style?: React.CSSProperties
}

/** 「AI 优化」入口按钮: 改写优化当前已有内容(区别于从零生成的「AI 生成」) */
const PromptOptimizeButton: React.FC<Props> = ({ onClick, disabled = false, className, style }) => {
  const { statusAi } = usePermitContext()

  if (!statusAi)
    return null

  const isDisabled = disabled
  return (
    <Tooltip title={isDisabled ? '请先输入提示词内容后再优化' : 'AI 优化(改写当前提示词)'}>
      <Iconfont
        type="icon-AIshengcheng1"
        className={className}
        style={{
          color: isDisabled ? '#ccc' : '#0E9F8C',
          fontSize: 16,
          cursor: isDisabled ? 'not-allowed' : 'pointer',
          ...style,
        }}
        onClick={() => {
          if (!isDisabled)
            onClick()
        }}
      />
    </Tooltip>
  )
}

export default PromptOptimizeButton
