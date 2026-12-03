/**
 * App Shell: Left (Upload + Task List) / Center (Reading Area) / Right (Progress + Statistics + Block Details).
 *
 * Only arrangement is done here, no business logic is included:
 * - Task facts come from `documentStore` (driven by SSE), view state comes from `viewStore`;
 * - Use `listJobs` once on the first screen to complete the historical tasks before refreshing;
 * - Automatically switches to polling when SSE is unavailable (the browser does not support it, or the agent continues to disconnect, forcing SSE to degraded).
 * Use the enabled switch to switch the two hooks, and call the Hook without conditions.
 */

import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'

import { errorMessage, isAbortError } from './api/client'
import { blockAction, getJob, listJobs } from './api/jobs'
import {
  isSuccess,
  type Block,
  type BlockAction,
  type FocusMode,
  type Job,
  type JobStats,
} from './api/types'
import { AnnotationPanel } from './components/AnnotationPanel'
import { BlockDetail } from './components/BlockDetail'
import { ColumnSplitter } from './components/ColumnSplitter'
import { GlossaryPanel } from './components/GlossaryPanel'
import { InterpretPanel, type FocusRequest } from './components/InterpretPanel'
import { JobList } from './components/JobList'
import { PdfPageViewer } from './components/PdfPageViewer'
import { ProgressPanel } from './components/ProgressPanel'
import { ReadingPanel } from './components/ReadingPanel'
import { SearchPanel } from './components/SearchPanel'
import { SettingsPanel } from './components/SettingsPanel'
import { StatsPanel, type BlockIssue } from './components/StatsPanel'
import { UploadDropzone } from './components/UploadDropzone'
import { useJobEvents } from './hooks/useJobEvents'
import { useJobLayout } from './hooks/useJobLayout'
import { useJobPoll } from './hooks/useJobPoll'
import { useTheme } from './hooks/useTheme'
import { THEMES, type ThemePreference } from './lib/theme'
import { useDocumentStore } from './stores/documentStore'
import { useViewStore } from './stores/viewStore'

const SSE_SUPPORTED = typeof EventSource !== 'undefined'

/** The default width and adjustable range of the left and right columns; the remaining space in the middle reading area is taken up by `minmax(0, 1fr)`. */
const SIDEBAR_DEFAULT = 400
const SIDEBAR_MIN = 260
const SIDEBAR_MAX = 640
const INSPECTOR_DEFAULT = 480
const INSPECTOR_MIN = 380
const INSPECTOR_MAX = 720
//The key name has a version number: after changing the default width, make it take effect, otherwise the 300 stored in the old browser will always suppress the new default value.
const SIDEBAR_WIDTH_KEY = 'dsh.layout.sidebar.v2'
const INSPECTOR_WIDTH_KEY = 'dsh.layout.inspector.v3'
const SIDEBAR_VISIBLE_KEY = 'dsh.layout.sidebar.visible'
const INSPECTOR_VISIBLE_KEY = 'dsh.layout.inspector.visible'

type InspectorPane =
  | 'summary'
  | 'close'
  | 'interpret'
  | 'mind'
  | 'detail'
  | 'search'
  | 'annotations'

const INSPECTOR_VIEW_META: Record<InspectorPane, { label: string; detail: string }> = {
  summary: { label: '论文总结', detail: '先看结论，再回到问题、方法、发现与边界' },
  close: { label: '分节精读', detail: '沿着论文结构逐节阅读并定位原文证据' },
  mind: { label: '结构脑图', detail: '从主题、分支和原文节点理解全文关系' },
  interpret: { label: 'AI 解读', detail: '围绕全文连续追问，回答会附上原文页码' },
  detail: { label: '块详情', detail: '查看选中段落、质检与重译操作' },
  search: { label: '全文检索', detail: '按原文内容定位论文段落' },
  annotations: { label: '阅读批注', detail: '整理阅读过程中的问题与笔记' },
}

function InspectorIcon({ name }: { name: 'summary' | 'close' | 'mind' | 'ai' | 'more' | 'detail' | 'search' | 'annotation' }) {
  const paths = {
    summary: (
      <>
        <path d="M4 4.5h8M4 8h8M4 11.5h5" />
        <path d="M2.5 2.5h11v11h-11z" />
      </>
    ),
    close: (
      <>
        <path d="M3 3.5h4.2c.8 0 1.5.7 1.5 1.5v7.5H4.5c-.8 0-1.5-.7-1.5-1.5z" />
        <path d="M13 3.5H8.8c-.8 0-1.5.7-1.5 1.5v7.5h4.2c.8 0 1.5-.7 1.5-1.5z" />
      </>
    ),
    mind: (
      <>
        <rect x="2.5" y="6.5" width="4" height="3" rx="1" />
        <rect x="9.5" y="2.5" width="4" height="3" rx="1" />
        <rect x="9.5" y="10.5" width="4" height="3" rx="1" />
        <path d="M6.5 8h1.5M8 8V4h1.5M8 8v4h1.5" />
      </>
    ),
    ai: (
      <>
        <path d="M8 2.5 9.1 6l3.4 1.1-3.4 1.1L8 11.5 6.9 8.2 3.5 7.1 6.9 6z" />
        <path d="m12.5 10.5.5 1.5 1.5.5-1.5.5-.5 1.5-.5-1.5-1.5-.5 1.5-.5z" />
      </>
    ),
    more: (
      <>
        <circle cx="3.5" cy="8" r=".8" fill="currentColor" stroke="none" />
        <circle cx="8" cy="8" r=".8" fill="currentColor" stroke="none" />
        <circle cx="12.5" cy="8" r=".8" fill="currentColor" stroke="none" />
      </>
    ),
    detail: (
      <>
        <path d="M3 3.5h10v9H3z" />
        <path d="M5.5 6h5M5.5 8.5h5M5.5 11h3" />
      </>
    ),
    search: (
      <>
        <circle cx="7" cy="7" r="3.5" />
        <path d="m9.5 9.5 3 3" />
      </>
    ),
    annotation: (
      <>
        <path d="M3 3.5h10v7H7l-3 2v-2H3z" />
        <path d="M5.5 6h5M5.5 8h3" />
      </>
    ),
  }
  return (
    <svg
      className="inspector-icon"
      viewBox="0 0 16 16"
      width="16"
      height="16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.35"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {paths[name]}
    </svg>
  )
}

/**
 * Column width storage localStorage: Drag once and it will always take effect. No need to readjust after refreshing.
 * `localStorage` will be thrown directly in privacy mode or when storage is disabled. In this case, just return to the default width.
 */
function loadWidth(key: string, fallback: number, min: number, max: number): number {
  try {
    const value = Number(window.localStorage.getItem(key))
    return Number.isFinite(value) && value > 0
      ? Math.min(max, Math.max(min, Math.round(value)))
      : fallback
  } catch {
    return fallback
  }
}

function saveWidth(key: string, width: number): void {
  try {
    window.localStorage.setItem(key, String(width))
  } catch {
    // Failure to save will not affect this use. It will return to the default width next time it is opened.
  }
}

function loadVisible(key: string, fallback: boolean): boolean {
  try {
    const value = window.localStorage.getItem(key)
    return value === null ? fallback : value !== 'false'
  } catch {
    return fallback
  }
}

function saveVisible(key: string, visible: boolean): void {
  try {
    window.localStorage.setItem(key, String(visible))
  } catch {
    // You can still switch to the current page when local storage cannot be used.
  }
}

/**
 * Combine the block-level problem lists in `job.stats` into a clickable list.
 *
 * The same block may hit multiple items at the same time (both residual English and overflow), so press "block + reason" to remove duplication instead of deduplication by block: discard
 * One of them is equivalent to hiding the problem. The order is fixed according to "the one that is easiest for readers to see first", and the list will not change every time it is refreshed.
 * The page number is not checked here - that is the responsibility of the layout data, and a separate index is created in `App`.
 *
 * Blocks that have been manually processed (`keep` / `ignore`) are skipped entirely: the meaning of the reminder is to let people make a decision, and it should disappear after it is done.
 * After `retranslate` succeeds, the backend will clear the decision of the block, so the retranslated block will participate in the decision again according to the new translation.
 */
function collectBlockIssues(stats: JobStats | undefined): BlockIssue[] {
  const quality = stats?.quality
  const decisions = stats?.block_decisions ?? {}
  const sources: [readonly string[], string][] = [
    [stats?.extract?.ocr_uncertain_blocks ?? [], 'OCR 识别不确定，原图已保留，请检查'],
    [stats?.rewrite?.ocr_layout_failed ?? [], '扫描页原图已保留，请查看译文 PDF'],
    ...(quality ? [
    [quality.residual_english, '残留英文'],
    [quality.untranslated, '整块未翻译'],
    [quality.overflow, '文字溢出块外'],
    [quality.numbers_rewrite_lost, '数字与原文对不上（模型改过数字）'],
    [quality.numbers_output_lost, '数字没落进译文产物（回填丢了）'],
    [quality.numbers_units_lost, '数值还在、单位丢了'],
    [quality.formula_layout_failed, '公式绕排失败，整块保留原文'],
    [quality.math_zone_drift, '行内公式字形没原样留在产物里'],
    // The term violation details are of the form `b4:3 Monte Carlo→Monte Carlo`, and the block number is the fragment before the first space.
    [quality.glossary_violations.map((item) => item.split(' ', 1)[0]), '术语没按约定译法写'],
    [quality.font_shrink_hits, '字号明显缩小'],
    [quality.min_size_hits, '字号压到最小值'],
    [quality.placeholder_mismatch, '占位符还原不一致'],
    [quality.missing_glyph, '缺字形，保留原文'],
    ] as [readonly string[], string][] : []),
  ]
  const issues: BlockIssue[] = []
  const seen = new Set<string>()
  for (const [blockIds, reason] of sources) {
    for (const blockId of blockIds) {
      if (decisions[blockId]) continue
      const key = `${blockId}|${reason}`
      if (seen.has(key)) continue
      seen.add(key)
      issues.push({ blockId, reason })
    }
  }
  return issues
}

export default function App() {
  const activeJobId = useDocumentStore((state) => state.activeJobId)
  const job = useDocumentStore((state) => (state.activeJobId ? state.jobs[state.activeJobId] : undefined))
  const layout = useDocumentStore((state) =>
    state.activeJobId ? state.layouts[state.activeJobId] : undefined,
  )
  const selectedBlockId = useViewStore((state) => state.selectedBlockId)
  const setJobs = useDocumentStore((state) => state.setJobs)
  const selectJob = useDocumentStore((state) => state.selectJob)
  const [bootError, setBootError] = useState<string | null>(null)
  const [pane, setPane] = useState<InspectorPane>('summary')
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width: 980px)').matches)
  const [sidebarWidth, setSidebarWidth] = useState(() =>
    loadWidth(SIDEBAR_WIDTH_KEY, SIDEBAR_DEFAULT, SIDEBAR_MIN, SIDEBAR_MAX),
  )
  const [inspectorWidth, setInspectorWidth] = useState(() =>
    loadWidth(INSPECTOR_WIDTH_KEY, INSPECTOR_DEFAULT, INSPECTOR_MIN, INSPECTOR_MAX),
  )
  const [sidebarVisible, setSidebarVisible] = useState(() =>
    loadVisible(SIDEBAR_VISIBLE_KEY, !window.matchMedia('(max-width: 980px)').matches),
  )
  const [inspectorVisible, setInspectorVisible] = useState(() =>
    loadVisible(INSPECTOR_VISIBLE_KEY, !window.matchMedia('(max-width: 980px)').matches),
  )
  const [theme, setTheme] = useTheme()
  const [blockBusy, setBlockBusy] = useState(false)
  const [blockError, setBlockError] = useState<string | null>(null)
  /**
   * A request that clicked "Explain this paragraph/Summary this section" in the block details but has not been accepted by the study panel.
   *
   * It must live until it is consumed: the click occurs on the "Details" tab, and the request is issued by the "AI Interpretation" tab, separated by
   * One tab switch and one re-rendering. The callback will be cleared immediately after the panel takes over, otherwise the request will be repeated when switching tabs back and forth (real money).
   */
  const [focusRequest, setFocusRequest] = useState<FocusRequest | null>(null)

  useEffect(() => saveWidth(SIDEBAR_WIDTH_KEY, sidebarWidth), [sidebarWidth])
  useEffect(() => saveWidth(INSPECTOR_WIDTH_KEY, inspectorWidth), [inspectorWidth])
  useEffect(() => saveVisible(SIDEBAR_VISIBLE_KEY, sidebarVisible), [sidebarVisible])
  useEffect(() => saveVisible(INSPECTOR_VISIBLE_KEY, inspectorVisible), [inspectorVisible])

  useEffect(() => {
    const query = window.matchMedia('(max-width: 980px)')
    const sync = () => setCompact(query.matches)
    sync()
    query.addEventListener('change', sync)
    return () => query.removeEventListener('change', sync)
  }, [])

  useEffect(() => {
    if (!compact) return
    setSidebarVisible(false)
    setInspectorVisible(false)
  }, [compact])

  useEffect(() => {
    const controller = new AbortController()
    listJobs(50, controller.signal)
      .then((jobs) => {
        setJobs(jobs)
        if (!useDocumentStore.getState().activeJobId && jobs.length > 0) {
          selectJob(jobs[0].job_id)
        }
      })
      .catch((cause: unknown) => {
        if (!isAbortError(cause)) setBootError(errorMessage(cause))
      })
    return () => controller.abort()
  }, [setJobs, selectJob])

  const sseStatus = useJobEvents(activeJobId)
  useJobPoll(activeJobId, !SSE_SUPPORTED || sseStatus === 'degraded')
  useJobLayout(activeJobId, Boolean(job && job.stage !== 'queued'))

  const selectedBlock = useMemo<Block | null>(() => {
    if (!layout || !selectedBlockId) return null
    for (const page of layout.pages) {
      const hit = page.blocks.find((block) => block.block_id === selectedBlockId)
      if (hit) return hit
    }
    return null
  }, [layout, selectedBlockId])

  const blockIssues = useMemo(() => collectBlockIssues(job?.stats), [job])

  // Block ID → Page (0 base): Jump to know the target page. The layout is organized by page, which is inverted here into an index.
  const blockPageById = useMemo(() => {
    const index = new Map<string, number>()
    for (const page of layout?.pages ?? []) {
      for (const block of page.blocks) index.set(block.block_id, page.page)
    }
    return index
  }, [layout])

  const jumpToBlock = useCallback(
    (blockId: string) => {
      const page = blockPageById.get(blockId)
      // No hard jump when this block cannot be found in the layout (the list of old tasks does not match the new extraction results, or the layout has not been loaded yet):
      // Jumping over but nothing is highlighted is more suspicious than not jumping at all.
      if (page === undefined) return
      useViewStore.getState().focusBlock(page + 1, blockId)
    },
    [blockPageById],
  )

  const selectedIssues = useMemo(() => {
    if (!selectedBlockId) return []
    const reasons = blockIssues
      .filter((issue) => issue.blockId === selectedBlockId)
      .map((issue) => issue.reason)
    const failure = job?.stats.failures?.[selectedBlockId]
    if (failure) reasons.push(`模型放弃：${failure}`)
    return reasons
  }, [blockIssues, job, selectedBlockId])

  const selectedDecision = selectedBlockId ? job?.stats.block_decisions?.[selectedBlockId] ?? '' : ''

  //Clear the previous error when changing blocks: leaving it will make people think it is an error reported by the new block.
  useEffect(() => setBlockError(null), [selectedBlockId])

  /**
   * Block-level action: request → destroy product cache → pull back task facts.
   *
   * The three things must be done in this order. If one step is missing, the user will see "no response after clicking" or "still the same old product":
   * Retranslation will change the product content, but the address of `/download` remains unchanged. PDF.js and the browser will continue to give the old file without changing the version number;
   * Decision-making and quality inspection conclusions are calculated by the backend, so refresh directly reads the server, and does not change `job.stats` locally here.
   */
  const handleBlockAction = useCallback(
    async (action: BlockAction) => {
      if (!activeJobId || !selectedBlockId) return
      setBlockBusy(true)
      setBlockError(null)
      try {
        const result = await blockAction(activeJobId, selectedBlockId, action)
        if (result.rewritten) {
          useDocumentStore.getState().bumpArtifactVersion(activeJobId)
        }
        useDocumentStore.getState().upsertJob(await getJob(activeJobId))
      } catch (cause) {
        if (!isAbortError(cause)) setBlockError(errorMessage(cause))
      } finally {
        setBlockBusy(false)
      }
    },
    [activeJobId, selectedBlockId],
  )

  /**
   * Study a block: Switch to the "AI Interpretation" tab and give it the request.
   *
   * Only the view status is changed here, no request is sent: the history and in-progress status of the study request belong to the dialogue panel, and the shell will make it
   * "Which round does this reply follow?" There are two sources. You can still read the task before running it (only read the original text), so `isSuccess` is not evaluated.
   * The caller has three places (block details, search hits, and chapters), so the block number comes in from the parameter, without the need for "currently selected block".
   */
  const handleFocus = useCallback((blockId: string, mode: FocusMode) => {
    setPane('interpret')
    setInspectorVisible(true)
    setFocusRequest({ blockId, mode })
  }, [])

  /** There is only one context for "selected block" in the block details, which saves you from having to write it again for each button. */
  const handleSelectedFocus = useCallback(
    (mode: FocusMode) => {
      if (selectedBlockId) handleFocus(selectedBlockId, mode)
    },
    [handleFocus, selectedBlockId],
  )

  /** Called back after the study panel takes over; clear it to avoid repeatedly sending the same request when switching tabs. */
  const handleFocusHandled = useCallback(() => setFocusRequest(null), [])

  const handleUploaded = (uploaded: Job) => {
    // The new task is inserted into the front of the list and selected; view reset is handled uniformly by the activeJobId effect below.
    useDocumentStore.getState().upsertJob(uploaded)
    selectJob(uploaded.job_id)
  }

  useEffect(() => {
    //When changing documents, the page number/zoom/selected block must be reset, otherwise the view of the previous document will be used.
    useViewStore.getState().reset()
    // The same principle: the study request of the previous document cannot fall on the new document (the block number does not match).
    setFocusRequest(null)
    setPane('summary')
  }, [activeJobId])

  const appStyle = {
    '--sidebar-w': sidebarVisible ? `${sidebarWidth}px` : '0px',
    '--inspector-w': inspectorVisible ? `${inspectorWidth}px` : '0px',
    '--left-splitter-w': sidebarVisible ? '4px' : '0px',
    '--right-splitter-w': inspectorVisible ? '4px' : '0px',
  } as CSSProperties

  function toggleSidebar() {
    const next = !sidebarVisible
    setSidebarVisible(next)
    if (compact && next) setInspectorVisible(false)
  }

  function toggleInspector() {
    const next = !inspectorVisible
    setInspectorVisible(next)
    if (compact && next) setSidebarVisible(false)
  }

  return (
    <div className="app" style={appStyle}>
      <header className="app-head">
        <h1 className="brand">SciTrans</h1>
        <div className="panel-toggles" aria-label="侧栏显示控制">
          <button type="button" className="btn btn-ghost" aria-controls="app-sidebar"
            aria-expanded={sidebarVisible} onClick={toggleSidebar}>
            {compact ? '文档' : sidebarVisible ? '隐藏左栏' : '显示左栏'}
          </button>
          <button type="button" className="btn btn-ghost" aria-controls="app-inspector"
            aria-expanded={inspectorVisible} onClick={toggleInspector}>
            {compact ? '阅读' : inspectorVisible ? '隐藏右栏' : '显示右栏'}
          </button>
        </div>
        <label className="theme-pick">
          <span>配色</span>
          <select
            value={theme}
            onChange={(event) => setTheme(event.target.value as ThemePreference)}
          >
            {THEMES.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
      </header>

      <button
        type="button"
        className="compact-scrim"
        aria-label="关闭侧栏"
        hidden={!compact || (!sidebarVisible && !inspectorVisible)}
        onClick={() => {
          setSidebarVisible(false)
          setInspectorVisible(false)
        }}
      />

      <aside id="app-sidebar" className="sidebar" hidden={!sidebarVisible}>
        <UploadDropzone onUploaded={handleUploaded} />
        <SettingsPanel />
        <JobList />
        <GlossaryPanel />
      </aside>

      <ColumnSplitter
        side="left"
        width={sidebarWidth}
        min={SIDEBAR_MIN}
        max={SIDEBAR_MAX}
        onChange={setSidebarWidth}
        hidden={!sidebarVisible}
      />

      <main className="main">
        {bootError ? <p className="alert alert-error">{bootError}</p> : null}
        {job ? (
          <PdfPageViewer
            key={job.job_id}
            job={job}
            layout={layout ?? null}
          />
        ) : (
          <p className="muted pane-hint">先上传一个 PDF 文献。</p>
        )}
      </main>

      <ColumnSplitter
        side="right"
        width={inspectorWidth}
        min={INSPECTOR_MIN}
        max={INSPECTOR_MAX}
        onChange={setInspectorWidth}
        hidden={!inspectorVisible}
      />

      <aside id="app-inspector" className="inspector" hidden={!inspectorVisible}>
        <header className="inspector-head">
          <span className="inspector-brand-icon" aria-hidden="true">
            <InspectorIcon name="ai" />
          </span>
          <div className="inspector-head-copy">
            <span className="inspector-eyebrow">AI 阅读工作台</span>
            <h2 title={job?.filename}>{job?.filename ?? '论文阅读'}</h2>
          </div>
          <span className="inspector-status">全文可问</span>
          <details className="inspector-menu">
            <summary aria-label="打开阅读工具" title="详情、检索与批注">
              <InspectorIcon name="more" />
            </summary>
            <div className="inspector-menu-popover" role="menu">
              <button
                type="button"
                role="menuitem"
                className={pane === 'detail' ? 'is-on' : ''}
                onClick={(event) => {
                  setPane('detail')
                  event.currentTarget.closest('details')?.removeAttribute('open')
                }}
              >
                <InspectorIcon name="detail" />
                详情
              </button>
              <button
                type="button"
                role="menuitem"
                className={pane === 'search' ? 'is-on' : ''}
                onClick={(event) => {
                  setPane('search')
                  event.currentTarget.closest('details')?.removeAttribute('open')
                }}
              >
                <InspectorIcon name="search" />
                检索
              </button>
              <button
                type="button"
                role="menuitem"
                className={pane === 'annotations' ? 'is-on' : ''}
                onClick={(event) => {
                  setPane('annotations')
                  event.currentTarget.closest('details')?.removeAttribute('open')
                }}
              >
                <InspectorIcon name="annotation" />
                批注
              </button>
            </div>
          </details>
        </header>

        <div className="inspector-workspace">
          <nav className="reader-nav" role="tablist" aria-label="AI 阅读工具">
            <button
              type="button"
              role="tab"
              aria-selected={pane === 'summary'}
              aria-controls="inspector-reading"
              className={pane === 'summary' ? 'reader-nav-btn is-on' : 'reader-nav-btn'}
              onClick={() => setPane('summary')}
            >
              <span className="reader-nav-icon"><InspectorIcon name="summary" /></span>
              <span className="reader-nav-copy">
                <strong>总结</strong>
                <small>全文概览</small>
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={pane === 'close'}
              aria-controls="inspector-reading"
              className={pane === 'close' ? 'reader-nav-btn is-on' : 'reader-nav-btn'}
              onClick={() => setPane('close')}
            >
              <span className="reader-nav-icon"><InspectorIcon name="close" /></span>
              <span className="reader-nav-copy">
                <strong>精读</strong>
                <small>逐节拆解</small>
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={pane === 'mind'}
              aria-controls="inspector-reading"
              className={pane === 'mind' ? 'reader-nav-btn is-on' : 'reader-nav-btn'}
              onClick={() => setPane('mind')}
            >
              <span className="reader-nav-icon"><InspectorIcon name="mind" /></span>
              <span className="reader-nav-copy">
                <strong>脑图</strong>
                <small>全文关系</small>
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={pane === 'interpret'}
              aria-controls="inspector-interpret"
              className={pane === 'interpret' ? 'reader-nav-btn is-on' : 'reader-nav-btn'}
              onClick={() => setPane('interpret')}
            >
              <span className="reader-nav-icon"><InspectorIcon name="ai" /></span>
              <span className="reader-nav-copy">
                <strong>AI 解读</strong>
                <small>连续追问</small>
              </span>
            </button>
          </nav>

          <div className="inspector-content">
            <div className="inspector-viewbar">
              <strong>{INSPECTOR_VIEW_META[pane].label}</strong>
              <p>{INSPECTOR_VIEW_META[pane].detail}</p>
            </div>

            {/* All views are permanent, only hidden is switched. In particular, the reading panel cannot be uninstalled, otherwise the reading conversation history and in-flight requests will be lost. */}
            <div
              id="inspector-reading"
              className="inspector-pane"
              hidden={pane !== 'summary' && pane !== 'close' && pane !== 'mind'}
            >
              <ReadingPanel
                job={job ?? null}
                view={pane === 'close' ? 'close' : pane === 'mind' ? 'mind' : 'summary'}
                onJumpToBlock={layout ? jumpToBlock : null}
              />
            </div>

            <div
              id="inspector-interpret"
              className="inspector-pane"
              hidden={pane !== 'interpret'}
            >
              <InterpretPanel
                job={job ?? null}
                focusRequest={focusRequest}
                onFocusHandled={handleFocusHandled}
                onJumpToBlock={layout ? jumpToBlock : null}
                onBlockDetail={layout ? (id) => { jumpToBlock(id); setPane('detail') } : null}
              />
            </div>

            <div className="inspector-pane" hidden={pane !== 'detail'}>
              {job ? <ProgressPanel job={job} /> : null}
              {job ? (
                <StatsPanel
                  stats={job.stats}
                  issues={blockIssues}
                  // If the layout is not loaded, there will be no page numbers to jump to. It is better to make the list unclickable than to have no response after clicking.
                  onJumpToBlock={layout ? jumpToBlock : null}
                />
              ) : null}
              <BlockDetail
                block={selectedBlock}
                placeholders={layout?.placeholders ?? {}}
                issues={selectedIssues}
                decision={selectedDecision}
                // If the task is not finished, there will be no translation that can be rescheduled, and the action area will not appear as a whole (it will be clearer than clicking and reporting the error).
                onAction={job && isSuccess(job.status) ? handleBlockAction : null}
                //Study only reads the original text, and the layout can be used, so the threshold is different from the above: there are only blocks to choose from.
                onFocus={selectedBlock ? handleSelectedFocus : null}
                busy={blockBusy}
                actionError={blockError}
              />
            </div>

            <div className="inspector-pane" hidden={pane !== 'search'}>
              <SearchPanel
                job={job ?? null}
                // If the layout is not loaded, there will be no page numbers to jump to, and the hit list will become unclickable (but still readable and studyable).
                onJumpToBlock={layout ? jumpToBlock : null}
                onFocus={handleFocus}
              />
            </div>

            <div className="inspector-pane" hidden={pane !== 'annotations'}>
              <AnnotationPanel
                job={job ?? null}
                // New comments are hung on the selected block by default: the comment placement point is "the paragraph being read".
                selectedBlockId={selectedBlockId}
                onJumpToBlock={layout ? jumpToBlock : null}
              />
            </div>
          </div>
        </div>
      </aside>
    </div>
  )
}
