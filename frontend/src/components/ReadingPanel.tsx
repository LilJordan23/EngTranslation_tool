import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
  type WheelEvent as ReactWheelEvent,
} from 'react'

import { errorMessage, isAbortError } from '../api/client'
import { getReading } from '../api/jobs'
import type { Job, MindMapNode, ReadingResult } from '../api/types'
import { useViewStore } from '../stores/viewStore'

export type ReadingView = 'summary' | 'close' | 'mind'

const CITATION_SPLIT = /(\[\[(?:b\d+:\d+|p\d+)\]\])/
const BLOCK_CITATION = /^\[\[b(\d+):(\d+)\]\]$/
const PAGE_CITATION = /^\[\[p(\d+)\]\]$/

function pageRanges(pages: number[]): string {
  const sorted = [...pages].sort((a, b) => a - b)
  if (sorted.length === 0) return ''
  const parts: string[] = []
  let start = sorted[0]
  let previous = sorted[0]
  for (const page of sorted.slice(1)) {
    if (page === previous + 1) {
      previous = page
      continue
    }
    parts.push(start === previous ? `${start}` : `${start}–${previous}`)
    start = page
    previous = page
  }
  parts.push(start === previous ? `${start}` : `${start}–${previous}`)
  return `第 ${parts.join('、')} 页`
}

function CitationText({
  text,
  onJumpToBlock,
  interactive = true,
}: {
  text: string
  onJumpToBlock: ((blockId: string) => void) | null
  interactive?: boolean
}) {
  const setPage = useViewStore((state) => state.setPage)
  const pageCount = useViewStore((state) => state.pageCount)
  const parts: ReactNode[] = text.split(CITATION_SPLIT).map((part, index) => {
    const block = BLOCK_CITATION.exec(part)
    if (block) {
      const page = Number(block[1]) + 1
      const nth = Number(block[2]) + 1
      const blockId = `${block[1]}:${block[2]}`
      if (!interactive) {
        return <span key={index}>{` P${page}·#${nth} `}</span>
      }
      return (
        <button
          type="button"
          className="chip chip-jump reading-citation"
          key={index}
          disabled={!onJumpToBlock}
          title={onJumpToBlock ? `跳到第 ${page} 页第 ${nth} 块` : '版面尚未加载'}
          onClick={() => onJumpToBlock?.(blockId)}
        >
          P{page}·#{nth}
        </button>
      )
    }
    const page = PAGE_CITATION.exec(part)
    if (!page) return <span key={index}>{part}</span>
    const pageNumber = Number(page[1])
    if (!interactive) {
      return <span key={index}>{` P${pageNumber} `}</span>
    }
    return (
      <button
        type="button"
        className="chip chip-jump reading-citation"
        key={index}
        disabled={pageNumber < 1 || pageNumber > pageCount}
        title={pageNumber >= 1 && pageNumber <= pageCount ? `跳到第 ${pageNumber} 页` : '版面尚未加载'}
        onClick={() => setPage(pageNumber)}
      >
        P{pageNumber}
      </button>
    )
  })
  return <>{parts}</>
}

function ReadingList({
  items,
  onJumpToBlock,
  variant = 'plain',
}: {
  items: string[]
  onJumpToBlock: ((blockId: string) => void) | null
  variant?: 'plain' | 'findings' | 'contributions' | 'limitations'
}) {
  if (items.length === 0) return <p className="muted reading-empty">材料里没有提取到这一项。</p>
  return (
    <ul className={`reading-list reading-list-${variant}`}>
      {items.map((item, index) => (
        <li key={`${index}-${item.slice(0, 24)}`}>
          <CitationText text={item} onJumpToBlock={onJumpToBlock} />
        </li>
      ))}
    </ul>
  )
}

function countMindNodes(root: MindMapNode): number {
  return 1 + root.children.reduce((count, child) => count + countMindNodes(child), 0)
}

function blockLabel(blockId: string): string {
  const match = /^(\d+):(\d+)$/.exec(blockId)
  if (!match) return blockId
  return `P${Number(match[1]) + 1}·#${Number(match[2]) + 1}`
}

function countDescendants(node: MindMapNode): number {
  return node.children.reduce((count, child) => count + 1 + countDescendants(child), 0)
}

function countVisibleMindNodes(root: MindMapNode, collapsed: ReadonlySet<string>): number {
  function walk(node: MindMapNode, key: string): number {
    if (collapsed.has(key)) return 1
    return 1 + node.children.reduce(
      (count, child, index) => count + walk(child, `${key}/${index}`),
      0,
    )
  }
  return walk(root, 'root')
}

function mindText(value: string): string {
  return value.replace(/\[\[(?:b\d+:\d+|p\d+)\]\]/g, '').replace(/\s+/g, ' ').trim()
}

/** Only the root node and first-level topics are expanded on the first screen; each branch is expanded as needed to avoid narrow columns being shrunk to the point of being unreadable. */
function collapsedToThemes(root: MindMapNode): Set<string> {
  const keys = new Set<string>()

  function walk(node: MindMapNode, key: string, depth: number) {
    if (depth > 0 && node.children.length > 0) keys.add(key)
    node.children.forEach((child, index) => walk(child, `${key}/${index}`, depth + 1))
  }

  walk(root, 'root', 0)
  return keys
}

interface MindNodeViewProps {
  node: MindMapNode
  nodeKey: string
  depth: number
  branch: number
  collapsed: ReadonlySet<string>
  onToggle: (key: string) => void
  onJumpToBlock: ((blockId: string) => void) | null
}

function MindNodeView({
  node,
  nodeKey,
  depth,
  branch,
  collapsed,
  onToggle,
  onJumpToBlock,
}: MindNodeViewProps) {
  const label = mindText(node.label) || '未命名主题'
  const detail = mindText(node.detail ?? '')
  const hasChildren = node.children.length > 0
  const isCollapsed = collapsed.has(nodeKey)
  const jumpable = Boolean(node.block_id && onJumpToBlock)
  const hiddenCount = countDescendants(node)
  const mainTitle = jumpable
    ? `跳到 ${blockLabel(node.block_id)}`
    : node.block_id
      ? '版面尚未加载'
      : undefined
  const mainContent = (
    <>
      <span className="mind-tree-heading">
        {depth === 1 ? (
          <span className="mind-tree-index">{String(branch).padStart(2, '0')}</span>
        ) : null}
        <strong>{label}</strong>
        {node.block_id ? (
          <small className="mind-tree-source">{blockLabel(node.block_id)}</small>
        ) : null}
      </span>
      {detail ? <span className="mind-tree-detail">{detail}</span> : null}
    </>
  )

  return (
    <div
      className={`mind-tree-node${depth === 0 ? ' is-root' : ''}${depth === 1 ? ' is-chapter' : ''}${hasChildren ? ' has-children' : ''}`}
      data-depth={Math.min(depth, 3)}
      data-branch={branch}
    >
      <div className="mind-tree-row">
        {jumpable ? (
          <button
            type="button"
            className="mind-tree-main is-jumpable"
            title={mainTitle}
            onClick={() => onJumpToBlock?.(node.block_id)}
          >
            {mainContent}
          </button>
        ) : (
          <div className="mind-tree-main" title={mainTitle}>
            {mainContent}
          </div>
        )}
        {hasChildren ? (
          <button
            type="button"
            className="mind-tree-toggle"
            aria-label={isCollapsed ? '展开分支' : '收起分支'}
            aria-expanded={!isCollapsed}
            title={isCollapsed ? `展开 ${hiddenCount} 个后代节点` : '收起分支'}
            onClick={() => onToggle(nodeKey)}
          >
            <span aria-hidden="true">{isCollapsed ? '+' : '−'}</span>
            {isCollapsed ? <small>{hiddenCount}</small> : null}
          </button>
        ) : null}
      </div>
      {hasChildren && !isCollapsed ? (
        <div className="mind-tree-children">
          {node.children.map((child, index) => (
            <MindNodeView
              key={`${nodeKey}/${index}`}
              node={child}
              nodeKey={`${nodeKey}/${index}`}
              depth={depth + 1}
              branch={depth === 0 ? index + 1 : branch}
              collapsed={collapsed}
              onToggle={onToggle}
              onJumpToBlock={onJumpToBlock}
            />
          ))}
        </div>
      ) : null}
    </div>
  )
}

function MindMap({
  root,
  onJumpToBlock,
}: {
  root: MindMapNode
  onJumpToBlock: ((blockId: string) => void) | null
}) {
  const [collapsed, setCollapsed] = useState<Set<string>>(() => collapsedToThemes(root))
  const [zoom, setZoom] = useState(1)
  const [pan, setPan] = useState({ x: 0, y: 0 })
  const [dragging, setDragging] = useState(false)
  const viewportRef = useRef<HTMLDivElement | null>(null)
  const dragRef = useRef<{
    pointerId: number
    startX: number
    startY: number
    originX: number
    originY: number
  } | null>(null)
  const totalNodes = countMindNodes(root)
  const visibleNodes = countVisibleMindNodes(root, collapsed)
  const hasBranches = root.children.length > 0

  useEffect(() => {
    setCollapsed(collapsedToThemes(root))
    setZoom(1)
    setPan({ x: 0, y: 0 })
  }, [root])

  function toggleBranch(key: string) {
    setCollapsed((current) => {
      const next = new Set(current)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  function resetCanvas() {
    setZoom(1)
    setPan({ x: 0, y: 0 })
  }

  function resetView(next: Set<string>) {
    setCollapsed(next)
    window.requestAnimationFrame(() => {
      resetCanvas()
    })
  }

  function changeZoom(next: number, center?: { x: number; y: number }) {
    const clamped = Math.min(2.4, Math.max(0.45, next))
    const viewport = viewportRef.current
    if (!viewport || !center) {
      setZoom(clamped)
      return
    }
    const worldX = (center.x - pan.x) / zoom
    const worldY = (center.y - pan.y) / zoom
    setPan({
      x: center.x - worldX * clamped,
      y: center.y - worldY * clamped,
    })
    setZoom(clamped)
  }

  function handleWheel(event: ReactWheelEvent<HTMLDivElement>) {
    event.preventDefault()
    const rect = event.currentTarget.getBoundingClientRect()
    const center = {
      x: event.clientX - rect.left,
      y: event.clientY - rect.top,
    }
    const scale = Math.exp(-event.deltaY * 0.0015)
    changeZoom(zoom * scale, center)
  }

  function handlePointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0 || (event.target as Element).closest('button')) return
    event.currentTarget.setPointerCapture(event.pointerId)
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originX: pan.x,
      originY: pan.y,
    }
    setDragging(true)
  }

  function handlePointerMove(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = dragRef.current
    if (!drag || drag.pointerId !== event.pointerId) return
    setPan({
      x: drag.originX + event.clientX - drag.startX,
      y: drag.originY + event.clientY - drag.startY,
    })
  }

  function stopDragging(event: ReactPointerEvent<HTMLDivElement>) {
    if (dragRef.current?.pointerId !== event.pointerId) return
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    dragRef.current = null
    setDragging(false)
  }

  return (
    <div className="mind-map">
      <div className="mind-map-toolbar">
        <div className="mind-map-title">
          <span className="mind-map-kicker">论文结构脑图</span>
          <strong>
            {root.children.length} 个章节 · {visibleNodes}/{totalNodes} 个节点
          </strong>
        </div>
        <div className="mind-map-actions">
          <button
            type="button"
            className="mind-map-action"
            disabled={!hasBranches}
            onClick={() => resetView(collapsedToThemes(root))}
          >
            只看章节
          </button>
          <button
            type="button"
            className="mind-map-action"
            disabled={!hasBranches}
            onClick={() => resetView(new Set())}
          >
            展开全部
          </button>
          <button
            type="button"
            className="mind-map-action"
            disabled={!hasBranches}
            onClick={() => resetView(new Set(['root']))}
          >
            收起全部
          </button>
          <button
            type="button"
            className="mind-map-action mind-map-zoom-button"
            aria-label="缩小脑图"
            title="缩小"
            onClick={() => changeZoom(zoom / 1.2)}
          >
            −
          </button>
          <span className="mind-map-zoom-value">{Math.round(zoom * 100)}%</span>
          <button
            type="button"
            className="mind-map-action mind-map-zoom-button"
            aria-label="放大脑图"
            title="放大"
            onClick={() => changeZoom(zoom * 1.2)}
          >
            +
          </button>
          <button
            type="button"
            className="mind-map-action"
            onClick={resetCanvas}
          >
            重置视图
          </button>
        </div>
      </div>

      <div
        className={`mind-map-viewport${dragging ? ' is-dragging' : ''}`}
        ref={viewportRef}
        onWheel={handleWheel}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={stopDragging}
        onPointerCancel={stopDragging}
      >
        <div
          className="mind-map-stage"
          style={{ transform: `translate3d(${pan.x}px, ${pan.y}px, 0) scale(${zoom})` }}
        >
          <div className="mind-map-tree">
            <MindNodeView
              node={root}
              nodeKey="root"
              depth={0}
              branch={0}
              collapsed={collapsed}
              onToggle={toggleBranch}
              onJumpToBlock={onJumpToBlock}
            />
          </div>
        </div>
      </div>
    </div>
  )
}

export function ReadingPanel({
  job,
  view,
  onJumpToBlock,
}: {
  job: Job | null
  view: ReadingView
  onJumpToBlock: ((blockId: string) => void) | null
}) {
  const jobId = job?.job_id ?? null
  const [result, setResult] = useState<ReadingResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [retry, setRetry] = useState(0)

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (!jobId) return
      const payload = await getReading(jobId, signal)
      if (!signal?.aborted) setResult(payload)
    },
    [jobId],
  )

  useEffect(() => {
    setResult(null)
    setError(null)
    setLoading(false)
    if (!jobId) return
    const controller = new AbortController()
    setLoading(true)
    load(controller.signal)
      .catch((cause: unknown) => {
        if (!isAbortError(cause) && !controller.signal.aborted) {
          setError(errorMessage(cause))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [jobId, load, retry])

  const retryLabel =
    error && jobId
      ? '重新生成阅读'
      : '重试'

  if (!jobId) {
    return (
      <section className="reading-shell panel">
        <p className="muted">先选择一个任务。</p>
      </section>
    )
  }

  return (
    <div className="reading-shell">
      {loading ? <p className="muted reading-status">正在通读论文并整理结构化结果…</p> : null}
      {error ? (
        <div className="alert alert-error reading-status">
          <p>{error}</p>
          <button type="button" className="btn btn-ghost" onClick={() => setRetry((value) => value + 1)}>
            {retryLabel}
          </button>
        </div>
      ) : null}

      <section className="reading-view reading-summary" hidden={view !== 'summary'}>
        {result ? (
          <div className="summary-dashboard">
            <div className="reading-overview">
              <div>
                <span className="reading-kicker">论文速览</span>
              </div>
              <div className="reading-overview-metrics" aria-label="阅读结果概览">
                <span>{result.close_reading.length} 个章节</span>
                <span>{countMindNodes(result.mind_map)} 个脑图节点</span>
              </div>
            </div>

            <article className="reading-conclusion">
              <span className="reading-conclusion-mark">01</span>
              <div>
                <h3 className="reading-label">核心结论</h3>
                <p className="reading-one-line">
                  <CitationText text={result.summary.one_line} onJumpToBlock={onJumpToBlock} />
                </p>
              </div>
            </article>

            <div className="reading-essentials">
              <article className="reading-essential">
                <div className="reading-essential-head">
                  <span className="reading-essential-mark" aria-hidden="true" />
                  <h3 className="reading-label">研究问题</h3>
                </div>
                <p className="reading-copy">
                  <CitationText text={result.summary.problem} onJumpToBlock={onJumpToBlock} />
                </p>
              </article>
              <article className="reading-essential">
                <div className="reading-essential-head">
                  <span className="reading-essential-mark" aria-hidden="true" />
                  <h3 className="reading-label">方法路径</h3>
                </div>
                <p className="reading-copy">
                  <CitationText text={result.summary.method} onJumpToBlock={onJumpToBlock} />
                </p>
              </article>
            </div>

            <section className="reading-block reading-block-findings">
              <div className="reading-block-head">
                <div>
                  <span className="reading-block-index">02</span>
                  <h3 className="reading-label">关键发现</h3>
                </div>
                <span className="reading-count">{result.summary.results.length}</span>
              </div>
              <ReadingList items={result.summary.results} onJumpToBlock={onJumpToBlock} variant="findings" />
            </section>

            <section className="reading-block reading-block-contributions">
              <div className="reading-block-head">
                <div>
                  <span className="reading-block-index">03</span>
                  <h3 className="reading-label">研究贡献</h3>
                </div>
                <span className="reading-count">{result.summary.contributions.length}</span>
              </div>
              <ReadingList
                items={result.summary.contributions}
                onJumpToBlock={onJumpToBlock}
                variant="contributions"
              />
            </section>

            <section className="reading-block reading-block-limitations">
              <div className="reading-block-head">
                <div>
                  <span className="reading-block-index">04</span>
                  <h3 className="reading-label">局限与边界</h3>
                </div>
                <span className="reading-count">{result.summary.limitations.length}</span>
              </div>
              <ReadingList
                items={result.summary.limitations}
                onJumpToBlock={onJumpToBlock}
                variant="limitations"
              />
            </section>
          </div>
        ) : !loading && !error ? (
          <p className="muted">还没有生成论文总结。</p>
        ) : null}
      </section>

      <section className="reading-view reading-close" hidden={view !== 'close'}>
        <div className="close-reading-scroll">
          {result?.close_reading.length ? (
            <>
              <div className="reading-overview close-reading-overview">
                <div>
                  <span className="reading-kicker">逐节研读</span>
                  <strong>沿着论文论证顺序展开</strong>
                </div>
                <span className="reading-overview-count">{result.close_reading.length} 节</span>
              </div>
              <ol className="close-reading-list">
                {result.close_reading.map((section, index) => (
                  <li className="close-reading-item" key={`${index}-${section.section}`}>
                    <span className="close-reading-index">{String(index + 1).padStart(2, '0')}</span>
                    <div className="close-reading-body">
                      <div className="close-reading-head">
                        <h3 className="reading-label">{section.section}</h3>
                        {section.page > 0 ? <span className="muted reading-page">P{section.page}</span> : null}
                      </div>
                      {section.block_ids.length ? (
                        <div className="close-reading-blocks">
                          {section.block_ids.map((blockId) => (
                            <button
                              type="button"
                              className="chip chip-jump"
                              key={blockId}
                              disabled={!onJumpToBlock}
                              onClick={() => onJumpToBlock?.(blockId)}
                            >
                              {blockLabel(blockId)}
                            </button>
                          ))}
                        </div>
                      ) : null}
                      <ReadingList items={section.points} onJumpToBlock={onJumpToBlock} />
                    </div>
                  </li>
                ))}
              </ol>
            </>
          ) : !loading && !error ? (
            <p className="muted">还没有生成分节精读。</p>
          ) : null}
        </div>
      </section>

      <section className="reading-view reading-mind" hidden={view !== 'mind'}>
        {result ? (
          <MindMap
            key={result.job_id}
            root={result.mind_map}
            onJumpToBlock={onJumpToBlock}
          />
        ) : !loading && !error ? (
          <p className="muted">还没有生成论文脑图。</p>
        ) : null}
      </section>

      {result ? (
        <details className="reading-meta">
          <summary>
            {result.cached ? '已读取本地阅读缓存' : `由 ${result.model} 生成`}
            {result.truncated ? ' · 材料有截断' : ''}
          </summary>
          {result.visual_pages.length > 0 ? (
            <p className="muted">已分析原始页面：{pageRanges(result.visual_pages)}</p>
          ) : null}
          {result.material_warnings.map((warning, index) => (
            <p className="muted" key={`${index}-${warning}`}>{warning}</p>
          ))}
          {result.invalid_citations ? (
            <p className="muted">有 {result.invalid_citations} 处引用不在本次材料中，已标为待核对。</p>
          ) : null}
          <p className="muted">
            token {result.prompt_tokens + result.completion_tokens}
            {result.cached ? ' · 本次未新增模型费用' : ` · 估算 ¥${result.cost_estimate}`}
          </p>
          <details className="chat-evidence">
            <summary>本次使用的原文材料（{result.sources.length} 段）</summary>
            {result.sources.map((source) => (
              <div key={source.block_id}>
                <button
                  type="button"
                  className="chip chip-jump"
                  disabled={!onJumpToBlock}
                  onClick={() => onJumpToBlock?.(source.block_id)}
                >
                  第 {source.page} 页
                </button>
                <p>{source.text}</p>
              </div>
            ))}
          </details>
        </details>
      ) : null}
    </div>
  )
}
