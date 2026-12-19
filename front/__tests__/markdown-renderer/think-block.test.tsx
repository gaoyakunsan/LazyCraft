/**
 * 思考段解析与折叠展示的单元测试
 * 源文件位置: front/app/components/base/markdown-renderer/think-block.tsx
 */
import React from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import '@testing-library/jest-dom'
import { splitThinkSegments } from '@/app/components/base/markdown-renderer/think-block'

// react-markdown 及其插件是纯 ESM 包, 本项目的 jest 环境不转译 node_modules。
// 这里只验证"思考段如何被切分、正文拿到了什么文本", markdown 语法本身交给 react-markdown。
jest.mock('react-markdown', () => ({
  __esModule: true,
  default: ({ children }: { children: React.ReactNode }) => <div data-testid='md'>{children}</div>,
}))
jest.mock('remark-gfm', () => () => {})
jest.mock('remark-breaks', () => () => {})
jest.mock('remark-math', () => () => {})
jest.mock('rehype-katex', () => () => {})

describe('splitThinkSegments', () => {
  it('无 think 标签时返回原文单段', () => {
    expect(splitThinkSegments('plain answer')).toEqual([{ type: 'text', content: 'plain answer' }])
    expect(splitThinkSegments('')).toEqual([{ type: 'text', content: '' }])
  })

  it('思考段与正文分开, 支持前后都有正文', () => {
    expect(splitThinkSegments('intro <think>abc</think> tail')).toEqual([
      { type: 'text', content: 'intro ' },
      { type: 'think', content: 'abc' },
      { type: 'text', content: ' tail' },
    ])
  })

  it('支持多段 think 块(逐段配对)', () => {
    expect(splitThinkSegments('<think>t1</think>a<think>t2</think>b')).toEqual([
      { type: 'think', content: 't1' },
      { type: 'text', content: 'a' },
      { type: 'think', content: 't2' },
      { type: 'text', content: 'b' },
    ])
  })

  it('未闭合的 think 段视为思考中', () => {
    expect(splitThinkSegments('<think>still thinking')).toEqual([
      { type: 'think', content: 'still thinking', open: true },
    ])
  })

  it('流式生成中扣住末尾的半截标签, 流结束后完整显示', () => {
    expect(splitThinkSegments('text <thi', { streaming: true })).toEqual([{ type: 'text', content: 'text ' }])
    expect(splitThinkSegments('text <thi')).toEqual([{ type: 'text', content: 'text <thi' }])
    expect(splitThinkSegments('a<b', { streaming: true })).toEqual([{ type: 'text', content: 'a<b' }])
    // 思考段里被截断的闭合标签同样扣住
    expect(splitThinkSegments('x<think>y</thi', { streaming: true })).toEqual([
      { type: 'text', content: 'x' },
      { type: 'think', content: 'y', open: true },
    ])
  })

  it('只有闭合标签时, 闭合之前的内容视为思考', () => {
    expect(splitThinkSegments('reasoning</think>answer')).toEqual([
      { type: 'think', content: 'reasoning' },
      { type: 'text', content: 'answer' },
    ])
  })

  it('丢掉空的已闭合思考段, 保留进行中的思考段', () => {
    expect(splitThinkSegments('<think></think>body')).toEqual([{ type: 'text', content: 'body' }])
    expect(splitThinkSegments('<think>', { streaming: true })).toEqual([
      { type: 'think', content: '', open: true },
    ])
  })
})

describe('MarkdownRenderer 的思考折叠', () => {
  it('思考段折叠成可展开的块, 正文原样交给 markdown 渲染', async () => {
    const { default: MarkdownRenderer } = await import('@/app/components/base/markdown-renderer')
    const { container } = render(<MarkdownRenderer content={'<think>让我想想</think>**你好**'} />)
    const toggle = screen.getByRole('button', { name: /思考过程/ })
    expect(toggle).toBeInTheDocument()
    // 默认收起: 只有一行预览, 没有思考正文
    expect(container.querySelector('.thinkContent')).toBeNull()
    expect(screen.getByTestId('md')).toHaveTextContent('**你好**')

    fireEvent.click(toggle)
    expect(container.querySelector('.thinkContent')).toHaveTextContent('让我想想')
  })

  it('思考中默认展开, 按钮显示"思考中…"', async () => {
    const { default: MarkdownRenderer } = await import('@/app/components/base/markdown-renderer')
    const { container } = render(<MarkdownRenderer content={'<think>推理片段'} streaming />)
    expect(screen.getByRole('button', { name: /思考中/ })).toBeInTheDocument()
    expect(container.querySelector('.thinkContent')).toHaveTextContent('推理片段')
  })

  it('被 HTML 转义的 think 标签也能识别', async () => {
    const { default: MarkdownRenderer } = await import('@/app/components/base/markdown-renderer')
    render(<MarkdownRenderer content={'&lt;think&gt;escaped reasoning&lt;/think&gt;visible'} />)
    expect(screen.getByRole('button', { name: /思考过程/ })).toBeInTheDocument()
    expect(screen.getByTestId('md')).toHaveTextContent('visible')
  })

  it('分段不会误删段落边缘的引号', async () => {
    const { default: MarkdownRenderer } = await import('@/app/components/base/markdown-renderer')
    render(<MarkdownRenderer content={'He said "hi"<think>x</think>done'} />)
    expect(screen.getAllByTestId('md').map(node => node.textContent)).toEqual(['He said "hi"', 'done'])
  })
})
