'use client'
import React, { useEffect, useMemo, useState } from 'react'
import styles from './index.module.scss'

export type ThinkSegment = { type: 'think' | 'text'; content: string; open?: boolean }

const OPEN_TAG = '<think>'
const CLOSE_TAG = '</think>'

// 流式输出末尾可能是半截标签(<thi / </thin): 正在生成时先扣住不渲染, 否则会在正文里闪现。
// 返回需要扣住的字符数; 流结束后(streaming=false)不扣, 保证最终内容完整。
const partialTagLength = (text: string): number => {
  const max = Math.min(text.length, CLOSE_TAG.length - 1)
  for (let len = max; len > 0; len--) {
    const tail = text.slice(text.length - len)
    if (OPEN_TAG.startsWith(tail) || CLOSE_TAG.startsWith(tail))
      return len
  }
  return 0
}

// 把 <think>...</think> 思考段解析成分段序列。
// 健壮性要求(业界事故教训):
// 1. 支持多段 think 块(逐段配对, 不只处理第一段);
// 2. 流式未闭合的 <think> 视为思考中(open), 正文不闪现半截标签;
// 3. 只有闭合标签、没有开标签的输出(部分模型模板预置了 <think>), 闭合之前的内容视为思考;
// 4. 无 think 标签时返回原文单段, 零开销。
export const splitThinkSegments = (
  content: string,
  options: { streaming?: boolean } = {},
): ThinkSegment[] => {
  if (!content || (!content.includes(OPEN_TAG) && !content.includes(CLOSE_TAG))) {
    // 还没出现完整标签: 流式时扣住末尾可能的半截开标签
    const hold = options.streaming ? partialTagLength(content) : 0
    return [{ type: 'text', content: hold ? content.slice(0, content.length - hold) : content }]
  }

  const segments: ThinkSegment[] = []
  let rest = content
  while (rest) {
    const openIdx = rest.indexOf(OPEN_TAG)
    if (openIdx === -1) {
      const orphanCloseIdx = rest.indexOf(CLOSE_TAG)
      if (orphanCloseIdx === -1) {
        segments.push({ type: 'text', content: rest })
        break
      }
      segments.push({ type: 'think', content: rest.slice(0, orphanCloseIdx) })
      rest = rest.slice(orphanCloseIdx + CLOSE_TAG.length)
      continue
    }
    if (openIdx > 0)
      segments.push({ type: 'text', content: rest.slice(0, openIdx) })
    rest = rest.slice(openIdx + OPEN_TAG.length)
    const closeIdx = rest.indexOf(CLOSE_TAG)
    if (closeIdx === -1) {
      segments.push({ type: 'think', content: rest, open: true })
      break
    }
    segments.push({ type: 'think', content: rest.slice(0, closeIdx) })
    rest = rest.slice(closeIdx + CLOSE_TAG.length)
  }

  if (options.streaming) {
    const last = segments[segments.length - 1]
    const hold = last ? partialTagLength(last.content) : 0
    if (hold > 0)
      segments[segments.length - 1] = { ...last, content: last.content.slice(0, last.content.length - hold) }
  }
  // 丢掉空的文本段和空的已闭合思考段; 进行中的思考段(即使还没内容)保留, 用来显示"思考中…"
  return segments.filter(segment => segment.open || segment.content)
}

type ThinkBlockProps = {
  content: string
  running?: boolean
}

// 思考内容折叠块: 思考中展开, 完成后收起; 用户手动展开/收起后以用户操作为准。
// 用户操作只在当前这段思考内有效, 下一段思考开始(running 由 false 变 true)时回到默认。
const ThinkBlock: React.FC<ThinkBlockProps> = ({ content, running = false }) => {
  const [userCollapsed, setUserCollapsed] = useState<boolean | null>(null)
  const collapsed = userCollapsed === null ? !running : userCollapsed

  useEffect(() => {
    if (running)
      setUserCollapsed(null)
  }, [running])

  const preview = useMemo(() => {
    const trimmed = (content || '').trim().replace(/\s+/g, ' ')
    return trimmed.length > 60 ? `${trimmed.slice(0, 60)}…` : trimmed
  }, [content])

  return (
    <div className={styles.thinkBlock} data-running={running}>
      <button
        type='button'
        className={styles.thinkToggle}
        onClick={() => setUserCollapsed(!collapsed)}
      >
        <span className={styles.thinkToggleIcon}>{collapsed ? '▸' : '▾'}</span>
        {running ? '思考中…' : '思考过程'}
        {!running && collapsed && preview && <span className={styles.thinkPreview}>{preview}</span>}
      </button>
      {!collapsed && (
        <div className={styles.thinkContent}>{content}</div>
      )}
    </div>
  )
}

export default ThinkBlock
