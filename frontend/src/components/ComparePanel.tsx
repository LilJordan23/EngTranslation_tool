/**
 * Compare the original text with the translated text.
 *
 * `selection` only lists box selections; `full` traverses the entire layout page by page. Both modes share the same translation request.
 * But the full-text mode must list each block of each page, and clearly explain whether the empty translation is skipped, not translated, or failed.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { ApiError, errorMessage, isAbortError } from '../api/client'
import { formulaPreviewUrl, getTranslations } from '../api/jobs'
import type {
  Block,
  ComparisonSegment,
  DocumentLayout,
  Job,
  PageLayout,
} from '../api/types'
import { blockLabel } from '../lib/labels'

export type CompareScope = 'selection' | 'full'

interface Props {
  job: Job | null
  layout: DocumentLayout | null
  selectedBlockId: string | null
  selectedBlockIds: readonly string[]
  scope?: CompareScope
  onJumpToBlock: ((blockId: string) => void) | null
}

function segmentLabel(segment: ComparisonSegment): string {
  return segment.kind === 'formula' ? segment.text : `〔${segment.text}〕`
}

function ComparisonSegments({
  segments,
  onPreview,
}: {
  segments: ComparisonSegment[]
  onPreview: (placeholder: string) => void
}) {
  return (
    <>
      {segments.map((segment, index) => {
        const key = `${segment.kind}-${index}`
        if (segment.kind === 'text' || segment.kind === 'reference') {
          return <span key={key}>{segment.text}</span>
        }
        if (segment.kind === 'formula' && segment.preview) {
          return (
            <button
              type="button"
              key={key}
              className="compare-formula"
              title="点击查看原 PDF 的对应公式片段"
              onClick={() => onPreview(segment.preview as string)}
            >
              {segment.text}
            </button>
          )
        }
        return (
          <span
            key={key}
            className={segment.kind === 'formula' ? 'compare-formula-text' : 'compare-formula-unresolved'}
          >
            {segmentLabel(segment)}
          </span>
        )
      })}
    </>
  )
}

function orderedPages(layout: DocumentLayout | null): PageLayout[] {
  return [...(layout?.pages ?? [])]
    .sort((left, right) => left.page - right.page)
    .map((page) => ({
      ...page,
      blocks: [...page.blocks].sort(
        (left, right) => left.index - right.index || left.block_id.localeCompare(right.block_id),
      ),
    }))
}

export function ComparePanel({
  job,
  layout,
  selectedBlockId,
  selectedBlockIds,
  scope = 'selection',
  onJumpToBlock,
}: Props) {
  const jobId = job?.job_id ?? null
  const [translations, setTranslations] = useState<Record<string, string> | null>(null)
  const [comparison, setComparison] = useState<Record<string, ComparisonSegment[]> | null>(null)
  const [compatibility, setCompatibility] = useState<'matched' | 'mismatch' | 'unknown'>('unknown')
  const [preview, setPreview] = useState<{ blockId: string; placeholder: string } | null>(null)
  const [previewError, setPreviewError] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const jobIdRef = useRef(jobId)
  jobIdRef.current = jobId

  const pages = useMemo(() => orderedPages(layout), [layout])
  const orderedBlocks = useMemo(
    () => pages.flatMap((page) => page.blocks),
    [pages],
  )
  const blockIndex = useMemo(
    () => new Map(orderedBlocks.map((block) => [block.block_id, block])),
    [orderedBlocks],
  )
  const picked = useMemo(
    () => (selectedBlockIds.length > 0 ? selectedBlockIds : selectedBlockId ? [selectedBlockId] : []),
    [selectedBlockId, selectedBlockIds],
  )
  const selectedRows = useMemo(
    () => picked.map((blockId) => ({ blockId, block: blockIndex.get(blockId) ?? null })),
    [blockIndex, picked],
  )

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (!jobId) return
      try {
        const result = await getTranslations(jobId, signal)
        if (jobIdRef.current !== jobId) return
        setTranslations(result.translations)
        setComparison(result.comparison ?? null)
        setCompatibility(result.layout_compatibility ?? 'unknown')
        setError(null)
        setNotice(null)
      } catch (cause) {
        if (isAbortError(cause) || jobIdRef.current !== jobId) return
        if (cause instanceof ApiError && cause.status === 409) {
          setTranslations(null)
          setComparison(null)
          setCompatibility('unknown')
          setError(null)
          setNotice('任务还没译到这里，等它推进一会儿再刷新。')
          return
        }
        setError(errorMessage(cause))
      }
    },
    [jobId],
  )

  // The translation is written block by block as the task progresses, and refreshed when the stage changes to avoid stopping at the old snapshot after the task ends.
  useEffect(() => {
    setTranslations(null)
    setComparison(null)
    setCompatibility('unknown')
    setPreview(null)
    setPreviewError(false)
    setError(null)
    setNotice(null)
    setLoading(false)
    if (!jobId) return
    const controller = new AbortController()
    setLoading(true)
    load(controller.signal).finally(() => {
      if (!controller.signal.aborted && jobIdRef.current === jobId) setLoading(false)
    })
    return () => controller.abort()
  }, [jobId, job?.status, job?.stage, load])

  async function refresh() {
    if (loading) return
    setLoading(true)
    setError(null)
    try {
      await load()
    } finally {
      setLoading(false)
    }
  }

  if (!jobId) {
    return (
      <section className="panel compare-panel">
        <h2 className="panel-title">原文 · 译文对照</h2>
        <p className="muted">先选一个任务。</p>
      </section>
    )
  }
  const activeJobId = jobId

  const totalBlocks = orderedBlocks.length
  const taskFinished =
    job?.status === 'done' ||
    job?.status === 'done_with_warnings' ||
    job?.status === 'failed' ||
    job?.status === 'cancelled'

  function renderRow(blockId: string, block: Block | null) {
    const value = translations?.[blockId]
    const segments = comparison?.[blockId]
    const hasFormula = segments?.some(
      (segment) => segment.kind === 'formula' || segment.kind === 'unresolved',
    )
    const orderBlocked = job?.stats?.rewrite?.order_blocked.includes(blockId) ?? false
    const formulaLayoutFailed =
      job?.stats?.rewrite?.formula_layout_failed.includes(blockId) ?? false
    const ocrLayoutFailed =
      job?.stats?.rewrite?.ocr_layout_failed?.includes(blockId) ?? false
    const failure = job?.stats?.failures?.[blockId]
    const mismatch = value !== undefined && compatibility === 'mismatch'
    const missingHint = taskFinished
      ? '这一块没有可用译文，可能按约定跳过、生成失败，或产物与当前版面不一致。'
      : '任务还没译到这里。'

    return (
      <li className="compare-item" key={blockId}>
        <div className="compare-head">
          <button
            type="button"
            className="chip chip-jump"
            title={onJumpToBlock ? `跳到 ${blockLabel(blockId)}` : '版面还没加载，暂时无法定位'}
            disabled={!onJumpToBlock || !block}
            onClick={() => onJumpToBlock?.(blockId)}
          >
            {blockLabel(blockId)}
          </button>
          <span className="muted compare-kind">{block ? block.kind : '版面未加载'}</span>
        </div>

        <p className="compare-source">{block ? block.raw_text || '（空块）' : '—'}</p>

        {block?.skip_translate ? (
          <p className="muted compare-missing">
            按约定保留原文，不翻译（{block.skip_reason || '未说明'}）。
          </p>
        ) : null}
        {orderBlocked ? (
          <p className="muted compare-missing">
            公式顺序与原文不同，PDF 中保留原文，下面显示待核对的译文。
          </p>
        ) : null}
        {formulaLayoutFailed ? (
          <p className="muted compare-missing">公式绕排失败，PDF 中整块保留原文。</p>
        ) : null}
        {ocrLayoutFailed ? (
          <p className="muted compare-missing">扫描页排版风险，PDF 中保留原图，译文以这里为准。</p>
        ) : null}
        {mismatch ? (
          <p className="alert alert-warn compare-missing">译文与当前版面不匹配，请重新翻译后核对。</p>
        ) : null}
        {failure ? (
          <p className="muted compare-missing">生成失败：{failure}</p>
        ) : null}

        {value && !block?.skip_translate ? (
          <>
            <p className="compare-target">
              {segments ? (
                <ComparisonSegments
                  segments={segments}
                  onPreview={(placeholder) => {
                    setPreview({ blockId, placeholder })
                    setPreviewError(false)
                  }}
                />
              ) : (
                value.replace(/\[(?:MATH|REF)_\d+\]/g, '〔符号请查看原文〕')
              )}
            </p>
            {hasFormula && compatibility === 'matched' ? (
              <p className="muted compare-missing">
                公式为提取文本；点击带下划线的符号可查看原文片段，上下标与分式以原 PDF 为准。
              </p>
            ) : null}
            {preview?.blockId === blockId ? (
              <div className="compare-formula-preview">
                <span className="muted">
                  原 PDF 对应片段（相同符号多次出现时显示第一处）
                </span>
                <button type="button" onClick={() => setPreview(null)}>
                  关闭
                </button>
                {previewError ? (
                  <p className="muted">片段暂不可用，请在原 PDF 中查看。</p>
                ) : (
                  <img
                    src={formulaPreviewUrl(activeJobId, blockId, preview.placeholder)}
                    alt="原 PDF 中的公式片段"
                    onError={() => setPreviewError(true)}
                  />
                )}
              </div>
            ) : null}
          </>
        ) : !block?.skip_translate && !error && !notice ? (
          <p className="muted compare-missing">{missingHint}</p>
        ) : null}
      </li>
    )
  }

  return (
    <section className="panel compare-panel">
      <div className="compare-title">
        <h2 className="panel-title">{scope === 'full' ? '全文对照' : '当前选区'}</h2>
        <span className="muted compare-count">
          {scope === 'full' ? `${totalBlocks} 块` : `${picked.length} 块`}
        </span>
      </div>

      {scope === 'full' ? (
        <p className="muted compare-note">
          按页面和版面块顺序显示原文与译文；PDF 中保留原文的块也会在这里标出原因。
        </p>
      ) : null}
      {error ? <p className="alert alert-error">{error}</p> : null}
      {notice ? <p className="alert">{notice}</p> : null}
      {loading ? <p className="muted">正在读取译文…</p> : null}

      {scope === 'selection' && picked.length === 0 ? (
        <p className="muted">
          在左侧页面上拖出选区，或者只点选一个版面块，这里会显示原文与对应译文。
        </p>
      ) : null}

      {scope === 'selection' && picked.length > 0 && selectedRows.every((row) => !row.block) ? (
        <p className="muted">版面还没加载，暂时取不到这些块的原文。</p>
      ) : null}

      {scope === 'selection' && picked.length > 0 ? (
        <ul className="compare-list">{selectedRows.map(({ blockId, block }) => renderRow(blockId, block))}</ul>
      ) : null}

      {scope === 'full' && !layout ? (
        <p className="muted">版面还没加载，暂时无法列出全文对照。</p>
      ) : null}

      {scope === 'full' && layout ? (
        <div className="compare-pages">
          {pages.map((page) => (
            <section className="compare-page" key={page.page}>
              <div className="compare-page-head">
                <h3>第 {page.page + 1} 页</h3>
                <span className="muted">{page.blocks.length} 块</span>
              </div>
              {page.blocks.length ? (
                <ul className="compare-list">
                  {page.blocks.map((block) => renderRow(block.block_id, block))}
                </ul>
              ) : (
                <p className="muted">这一页没有可对照的版面块。</p>
              )}
            </section>
          ))}
          {pages.length === 0 ? <p className="muted">版面里没有页面。</p> : null}
        </div>
      ) : null}

      <div className="btn-row">
        <button type="button" className="btn btn-ghost" disabled={loading} onClick={() => void refresh()}>
          刷新译文
        </button>
        <span className="muted">
          {scope === 'full' ? '任务继续推进时，可在这里刷新已写入的译文。' : '框选后会自动切到这里。'}
        </span>
      </div>
    </section>
  )
}
