/**
 * Search panel: Chapter structure + BM25 full text search.
 *
 * The two pieces of content are placed on the same page because they answer the same question "Where is this thing mentioned in this paper?": The chapter structure is given
 * Map, search gives the landing point, click on it to go to that page (the same jump link as the quality inspection problem list).
 *
 * The search is triggered explicitly (click button/enter) instead of searching while typing: the backend calculates BM25 each time, but the real cost is "after hit
 * Please explain conveniently" - If you input and output results at the same time, the hit list will keep jumping, making it difficult to choose.
 *
 * The chapter structure only exists after the layout is extracted, and the backend will return 409 at this time; this is not a fault, just follow the prompts to display it (in `process.md`
 * The lesson from the bug "The log says success, but the product is actually wrong" is: don't render "it's not time yet" into an error page).
 */

import { useEffect, useRef, useState } from 'react'

import { errorMessage, isAbortError } from '../api/client'
import { getOutline, searchParagraphs } from '../api/jobs'
import type { FocusMode, Job, Outline, SearchHit } from '../api/types'

/** The number of hits that can be scanned in one screen; any more and you should go back and correct the problem instead of turning pages. */
const SEARCH_LIMIT = 8

interface Props {
  job: Job | null
  /** When clicking on a certain item, the page will jump and the block will be selected; `null` means that the layout has not been loaded and has become unclickable. */
  onJumpToBlock: ((blockId: string) => void) | null
  /** Directly initiate study of a certain hit; `null` means this entry is not provided. */
  onFocus: ((blockId: string, mode: FocusMode) => void) | null
}

export function SearchPanel({ job, onJumpToBlock, onFocus }: Props) {
  const [outline, setOutline] = useState<Outline | null>(null)
  const [outlineError, setOutlineError] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<SearchHit[] | null>(null)
  /** The question that produced the results is separate from the word being typed in the input box: when a new word is typed but not searched, the title cannot be changed accordingly. */
  const [asked, setAsked] = useState('')
  const [searching, setSearching] = useState(false)
  const [searchError, setSearchError] = useState<string | null>(null)
  const jobId = job?.job_id ?? null
  // In-transit retrieval cannot fall on a new task: after changing tasks, the old request returns fragments of the previous document.
  const jobIdRef = useRef(jobId)
  jobIdRef.current = jobId

  useEffect(() => {
    setQuery('')
    setHits(null)
    setAsked('')
    setSearchError(null)
    setOutline(null)
    setOutlineError(null)
    if (!jobId) return
    const controller = new AbortController()
    getOutline(jobId, controller.signal)
      .then((result) => {
        if (jobIdRef.current === jobId) setOutline(result)
      })
      .catch((cause: unknown) => {
        if (isAbortError(cause) || jobIdRef.current !== jobId) return
        setOutlineError(errorMessage(cause))
      })
    return () => controller.abort()
  }, [jobId])

  async function search() {
    // If the empty query backend returns 422, block it here first, so as not to send out a request that is bound to fail.
    const text = query.trim()
    if (!jobId || !text || searching) return
    setSearching(true)
    setSearchError(null)
    try {
      const result = await searchParagraphs(jobId, text, SEARCH_LIMIT)
      if (jobIdRef.current !== jobId) return
      setHits(result.hits)
      setAsked(text)
    } catch (cause) {
      if (isAbortError(cause) || jobIdRef.current !== jobId) return
      setSearchError(errorMessage(cause))
    } finally {
      if (jobIdRef.current === jobId) setSearching(false)
    }
  }

  if (!jobId) {
    return (
      <section className="panel">
        <h2 className="panel-title">检索</h2>
        <p className="muted">先选一个任务。</p>
      </section>
    )
  }

  return (
    <section className="panel">
      <h2 className="panel-title">检索</h2>

      <form
        className="search-form"
        onSubmit={(event) => {
          event.preventDefault()
          void search()
        }}
      >
        <input
          className="search-input"
          value={query}
          placeholder="在正文里检索…（BM25）"
          disabled={searching}
          onChange={(event) => setQuery(event.target.value)}
        />
        <button type="submit" className="btn" disabled={searching || !query.trim()}>
          {searching ? '检索中…' : '检索'}
        </button>
      </form>

      {searchError ? <p className="alert alert-error">{searchError}</p> : null}

      {hits ? (
        hits.length ? (
          <div className="stat-section">
            <h3 className="stat-title">
              命中 {hits.length} 段 · 「{asked}」
            </h3>
            <ul className="hit-list">
              {hits.map((hit) => (
                <li key={hit.block_id}>
                  <button
                    type="button"
                    className="hit-btn"
                    // If the layout is not loaded, you cannot jump to the page; you can still study at this time (only the original text block number is needed for study).
                    disabled={!onJumpToBlock}
                    title={onJumpToBlock ? '跳到这一块' : '版面还没加载，暂时无法定位'}
                    onClick={() => onJumpToBlock?.(hit.block_id)}
                  >
                    <span className="hit-id mono">P{hit.page + 1}</span>
                    <span className="hit-text">
                      <span className="hit-snippet">{hit.snippet}</span>
                      <span className="hit-meta">
                        {hit.block_id} · {hit.kind}
                        {hit.section ? ` · ${hit.section}` : ''} · 分值 {hit.score.toFixed(2)}
                      </span>
                    </span>
                  </button>
                  {onFocus ? (
                    <div className="hit-actions">
                      <button
                        type="button"
                        className="btn btn-ghost"
                        title="让模型讲解这一段原文，背景与相关概念也会一并讲"
                        onClick={() => onFocus(hit.block_id, 'explain')}
                      >
                        解释
                      </button>
                      <button
                        type="button"
                        className="btn btn-ghost"
                        title="让模型总结这一段所属的整节"
                        onClick={() => onFocus(hit.block_id, 'summarize')}
                      >
                        总结该节
                      </button>
                    </div>
                  ) : null}
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <p className="muted">没有命中「{asked}」，换个说法或更短的词试试。</p>
        )
      ) : null}

      <div className="stat-section">
        <h3 className="stat-title">
          章节结构{outline ? `（${outline.sections.length} 节）` : ''}
        </h3>
        {outlineError ? (
          <p className="muted">{outlineError}</p>
        ) : outline ? (
          <ul className="outline-list">
            {outline.sections.map((section) => (
              <li key={section.block_id}>
                <button
                  type="button"
                  className="outline-btn"
                  style={{ paddingLeft: `${6 + (section.level - 1) * 12}px` }}
                  disabled={!onJumpToBlock}
                  title={`第 ${section.page + 1} 页 · ${section.paragraphs} 段`}
                  onClick={() => onJumpToBlock?.(section.block_id)}
                >
                  <span className="hit-id mono">P{section.page + 1}</span>
                  <span className="outline-title">{section.title || '（无标题）'}</span>
                  <span className="hit-id">{section.paragraphs} 段</span>
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">正在读取章节结构…</p>
        )}
      </div>
    </section>
  )
}
