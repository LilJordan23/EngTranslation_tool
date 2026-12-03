/**
 * AI Interpretation Tab: Multiple rounds of dialogue on this document and model.
 *
 * History is only placed in component state. Each question and follow-up question is re-attached by the backend to the original PDF page, text table of contents and anchor points.
 * Put it in system; what is brought back here is only "what was asked and what was answered". It must be cleared when changing tasks - what we talked about in the last round was
 * Another document that is more misleading left than empty.
 */

import { useEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import rehypeKatex from 'rehype-katex'
import remarkMath from 'remark-math'

import { errorMessage, isAbortError } from '../api/client'
import { chatWithJob, focusBlock } from '../api/jobs'
import type { ChatTurn, FocusMode, Job, ReadingEvidence } from '../api/types'
import { prepareChatMath } from '../lib/markdownMath'
import { useViewStore } from '../stores/viewStore'

/** The page number mark `[[p3]]` (base 1) and the block number mark `[[b4:3]]` (`page number:block order`, both base 0). */
const PAGE_MARK = /^\[\[p(\d+)\]\]$/
const BLOCK_MARK = /^\[\[b(\d+):(\d+)\]\]$/
const MARK_SPLIT = /(\[\[(?:p\d+|b\d+:\d+)\]\])/
const PAGE_LINK = /^#scitrans-page-(\d+)$/
const BLOCK_LINK = /^#scitrans-block-(\d+)-(\d+)$/

/** Guidance during empty conversations: These questions are valid for any paper and are more useful than "You can start asking questions." */
const SUGGESTIONS = ['讲一下公式推导部分', '讲一下模型框架', '文章主要贡献点是什么', '实验结论有哪些局限']
type ReadingTurn = ChatTurn & { evidence?: ReadingEvidence }

/** Press the pages sent into this conversation into intervals: `[1,2,3,7]` → `Pages 1–3, 7`. The empty list is handed over to the caller to determine if it is empty. */
function pageRanges(pages: number[]): string {
  const sorted = [...pages].sort((a, b) => a - b)
  const parts: string[] = []
  let start = sorted[0]
  let prev = sorted[0]
  for (const page of sorted.slice(1)) {
    if (page === prev + 1) {
      prev = page
      continue
    }
    parts.push(start === prev ? `${start}` : `${start}–${prev}`)
    start = page
    prev = page
  }
  parts.push(start === prev ? `${start}` : `${start}–${prev}`)
  return `第 ${parts.join('、')} 页`
}

/** The request thrown when the block details click "Explain this paragraph/Summary this section"; `null` means there is nothing to be processed. */
export interface FocusRequest {
  blockId: string
  mode: FocusMode
}

/**
 * Change `[[p3]]` / `[[b4:3]]` in the reply to Markdown internal links, and then render them into clickable subscripts.
 *
 * If the page number crosses the boundary, it will not be rendered as a button: the model will occasionally count incorrectly, and jumping to a page that does not exist is worse than not jumping at all. Verification used to be done on the backend
 * (The main point was structured then), now the reply is free text and can only be blocked at the rendering level. The block number also only blocks the page number.
 * Whether the block itself exists or not is left to `onJumpBlock` to judge (the layout data is authoritative on the frontend, and it will not jump if it cannot find it).
 */
function citationLinks(text: string, pageCount: number): string {
  return text.split(MARK_SPLIT).map((part) => {
    const block = BLOCK_MARK.exec(part)
    if (block) {
      const page = Number(block[1]) + 1
      const nth = Number(block[2]) + 1
      if (page < 1 || page > pageCount) return part
      return `[P${page}·#${nth}](#scitrans-block-${block[1]}-${block[2]})`
    }
    const match = PAGE_MARK.exec(part)
    const page = match ? Number(match[1]) : 0
    if (!match || page < 1 || page > pageCount) return part
    return `[P${page}](#scitrans-page-${page})`
  }).join('')
}

function MessageBody({ text, pageCount, onJumpPage, onJumpBlock }: {
  text: string
  pageCount: number
  onJumpPage: (page: number) => void
  onJumpBlock: (blockId: string) => void
}) {
  const markdown = prepareChatMath(citationLinks(text, pageCount))
  const components: Components = {
    a({ href, children }) {
      const pageMatch = PAGE_LINK.exec(href ?? '')
      if (pageMatch) {
        const page = Number(pageMatch[1])
        return (
          <button
            type="button"
            className="chip chip-jump"
            title={`跳到第 ${page} 页`}
            onClick={() => onJumpPage(page)}
          >
            {children}
          </button>
        )
      }
      const blockMatch = BLOCK_LINK.exec(href ?? '')
      if (blockMatch) {
        const page = Number(blockMatch[1]) + 1
        const nth = Number(blockMatch[2]) + 1
        return (
          <button
            type="button"
            className="chip chip-jump"
            title={`跳到第 ${page} 页第 ${nth} 块`}
            onClick={() => onJumpBlock(`${blockMatch[1]}:${blockMatch[2]}`)}
          >
            {children}
          </button>
        )
      }
      return <a href={href} target="_blank" rel="noreferrer">{children}</a>
    },
  }
  return (
    <div className="chat-markdown">
      <ReactMarkdown
        remarkPlugins={[remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={components}
      >
        {markdown}
      </ReactMarkdown>
    </div>
  )
}

export function InterpretPanel({
  job,
  focusRequest = null,
  onFocusHandled,
  onJumpToBlock = null,
  onBlockDetail = null,
}: {
  job: Job | null
  focusRequest?: FocusRequest | null
  /** Call back immediately after accepting the request and let `App` clear it; if you leave it in, switching tabs back and forth will cause repeated requests (real money). */
  onFocusHandled?: () => void
  /** Jump to that block when you click the block icon in the reply; `null` means that the layout is not loaded, and the icon will only be displayed without jumping. */
  onJumpToBlock?: ((blockId: string) => void) | null
  onBlockDetail?: ((blockId: string) => void) | null
}) {
  const [messages, setMessages] = useState<ReadingTurn[]>([])
  const [draft, setDraft] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [truncated, setTruncated] = useState(false)
  // The original page actually attached to the model this time (both `/chat` and `/focus` are reported).
  const [visualPages, setVisualPages] = useState<number[]>([])
  const [model, setModel] = useState('')
  const setPage = useViewStore((state) => state.setPage)
  const pageCount = useViewStore((state) => state.pageCount)
  const logRef = useRef<HTMLDivElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const jobId = job?.job_id ?? null

  useEffect(() => {
    setMessages([])
    setDraft('')
    setError(null)
    setTruncated(false)
    setVisualPages([])
    setModel('')
    setPending(false)
    // Abort in-flight requests when unloading or changing tasks: inserting the reply of the old document into the new session does not answer the question.
    return () => {
      abortRef.current?.abort()
      abortRef.current = null
    }
  }, [jobId])

  //New messages and "Reading documents..." must push the viewport to the bottom, otherwise the user will think there is no response.
  useEffect(() => {
    const log = logRef.current
    if (log) log.scrollTop = log.scrollHeight
  }, [messages, pending])

  /**
   * Run a request and add "this question + this answer" to the conversation.
   *
   * The two links (`/chat` Q&A, `/focus` explanation/summary) only differ in the request body and failure backfill, the rest (historical snapshot,
   * In-transit mark, break, end) must be exactly the same - writing them separately will sooner or later become distorted.
   * `restoreDraft` is the content that is put back into the input box when it fails: Q&A puts back the original questions to facilitate resending; there is no explanation/summary that can be resent.
   * Input box context, so pass an empty string (putting it back and pressing send will become another problem of `/chat`).
   */
  async function run(
    asked: ChatTurn,
    call: (signal: AbortSignal) => Promise<ReadingEvidence & {
      reply: string
      model: string
      truncated: boolean
      pages: number[]
    }>,
    restoreDraft: string,
  ) {
    if (!jobId || pending) return
    const history = messages
    const askedTurns: ReadingTurn[] = [...history, asked]
    const controller = new AbortController()
    abortRef.current = controller
    setMessages(askedTurns)
    setDraft('')
    setPending(true)
    setError(null)
    try {
      const result = await call(controller.signal)
      if (abortRef.current !== controller) return
      setMessages([...askedTurns, { role: 'assistant', content: result.reply, evidence: result }])
      setTruncated(result.truncated)
      setVisualPages(result.visual_pages)
      setModel(result.model)
    } catch (cause) {
      if (isAbortError(cause) || abortRef.current !== controller) return
      setMessages(history)
      setDraft(restoreDraft)
      setError(errorMessage(cause))
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null
        setPending(false)
      }
    }
  }

  function send(question: string) {
    const asked = question.trim()
    if (!asked) return
    void run(
      { role: 'user', content: asked },
      (signal) =>
        chatWithJob(jobId!, asked, messages.map(({ role, content }) => ({ role, content })), signal).then((result) => ({
          ...result,
        })),
      // Put the question back into the input box when it fails: resending it is better than asking the user to type it again.
      asked,
    )
  }

  /**
   * Click "Explain this paragraph/Summary this section" for block details: use `/focus`, and it will be inserted as a normal conversation.
   *
   * You can then continue to ask questions about it - the point of study is never an isolated explanation, but "the next question after understanding this paragraph."
   * This effect only runs when `focusRequest` changes: it is `null` when the first screen is mounted, and StrictMode starts and stops repeatedly.
   * No request will be made.
   */
  useEffect(() => {
    if (!focusRequest || !jobId) return
    onFocusHandled?.()
    const label = focusRequest.mode === 'explain' ? '解释这一段' : '总结这一节'
    void run(
      { role: 'user', content: `${label}（${focusRequest.blockId}）` },
      (signal) =>
        focusBlock(jobId, focusRequest.blockId, focusRequest.mode, signal).then((result) => ({
          ...result,
          pages: [...new Set(result.sources.map((source) => source.page))],
        })),
      '',
    )
    // `run` is a new function for each rendering, but it only declaratively reads the current round closure; including it in the dependency will cause the effect to rerun every rendering.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusRequest, jobId])

  function stop() {
    abortRef.current?.abort()
    abortRef.current = null
    setPending(false)
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // In the Chinese input method, Enter means "confirm the candidate word", not "send" - not judging isComposing will eat the candidate word.
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
    event.preventDefault()
    void send(draft)
  }

  const ready = jobId !== null

  return (
    <section className="chat-panel">
      <header className="interpret-head">
        <span className="interpret-avatar" aria-hidden="true">AI</span>
        <div>
          <h2>AI 解读</h2>
          <p>结合论文全文回答，并给出原文出处</p>
        </div>
        <span className="interpret-status">可连续追问</span>
      </header>
      <div className="chat-log" ref={logRef}>
        {messages.length === 0 ? (
          <div className="chat-empty">
            <div className="chat-empty-intro">
              <span className="chat-empty-mark" aria-hidden="true">AI</span>
              <div>
                <h3>{ready ? '从论文里的一个疑问开始' : '先选择一个任务'}</h3>
                <p>
                  {ready
                    ? '可以追问方法、公式、实验和结论；回答里的页码与原文块都能直接定位。'
                    : '选择任务后即可针对论文内容连续提问。'}
                </p>
              </div>
            </div>
            {ready ? (
              <div className="chat-suggest-section">
                <span className="chat-suggest-title">可以这样问</span>
                <div className="chat-suggest">
                  {SUGGESTIONS.map((text, index) => (
                    <button
                      key={text}
                      type="button"
                      className="chat-suggest-btn"
                      disabled={pending}
                      onClick={() => void send(text)}
                    >
                      <span className="chat-suggest-index">{String(index + 1).padStart(2, '0')}</span>
                      <span>{text}</span>
                      <span className="chat-suggest-arrow" aria-hidden="true">›</span>
                    </button>
                  ))}
                </div>
              </div>
            ) : null}
          </div>
        ) : (
          messages.map((turn, index) => (
            <div className={`chat-turn is-${turn.role}`} key={index}>
              <span className="chat-speaker">{turn.role === 'assistant' ? 'AI 解读' : '你'}</span>
              <MessageBody
                text={turn.content}
                pageCount={pageCount}
                onJumpPage={setPage}
                // When the layout is not loaded, the block horn only displays without jumping: `jumpToBlock` will remain silent if the page cannot be found.
                onJumpBlock={onJumpToBlock ?? (() => {})}
              />
              {turn.evidence?.material_warnings.map((warning, i) => (
                <p className="muted chat-hint" key={i}>{warning}</p>
              ))}
              {turn.evidence?.invalid_citations ? (
                <p className="muted chat-hint">部分引用不在本次提供的材料中，已标记为待核对。</p>
              ) : null}
              {turn.evidence?.sources.length ? (
                <details className="chat-evidence">
                  <summary>本次提供的原文（{turn.evidence.sources.length} 段）</summary>
                  {turn.evidence.sources.map((source) => (
                    <div key={source.block_id}>
                      <button type="button" className="chip chip-jump" disabled={!onJumpToBlock}
                        onClick={() => onJumpToBlock?.(source.block_id)}>第 {source.page} 页</button>
                      <button type="button" className="chip chip-jump" disabled={!onBlockDetail}
                        onClick={() => onBlockDetail?.(source.block_id)}>查看块及重译</button>
                      <p>{source.text}</p>
                    </div>
                  ))}
                  <p className="muted">列出的是本次提供的材料；引用存在不代表回答一定正确。</p>
                </details>
              ) : null}
              {turn.evidence?.calls ? (
                <p className="muted chat-hint">问答轮次 {turn.evidence.calls} · token {turn.evidence.prompt_tokens + turn.evidence.completion_tokens} · 估算 ¥{turn.evidence.cost_estimate}（不含无法取得用量的失败请求）</p>
              ) : null}
            </div>
          ))
        )}
        {pending ? (
          <div className="chat-turn is-assistant">
            <span className="chat-speaker">AI 解读</span>
            <p className="chat-text muted">正在读文献…</p>
          </div>
        ) : null}
      </div>

      {error ? <p className="alert alert-error">{error}</p> : null}
      {truncated ? (
        <p className="alert alert-warn">
          原页超过单次分析上限或有页面渲染失败，回答可能没覆盖全文；具体缺页原因见本次提示。
        </p>
      ) : null}

      <form
        className="chat-compose"
        aria-label="向 AI 解读提问"
        onSubmit={(event) => {
          event.preventDefault()
          void send(draft)
        }}
      >
        <textarea
          className="chat-input"
          rows={2}
          value={draft}
          placeholder={ready ? '就这篇文献提问，Enter 发送，Shift+Enter 换行' : '先选一个任务'}
          disabled={!ready || pending}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
        />
        <div className="chat-actions">
          <span className="muted chat-hint">
            {[
              model ? `由 ${model} 作答` : '',
              visualPages.length > 0
                ? `已分析原始页面：${pageRanges(visualPages)}`
                : '',
            ]
              .filter(Boolean)
              .join(' · ')}
          </span>
          {pending ? (
            <button type="button" className="btn" onClick={stop}>
              停止
            </button>
          ) : (
            <button type="submit" className="btn btn-primary" disabled={!ready || !draft.trim()}>
              发送
            </button>
          )}
        </div>
      </form>
    </section>
  )
}
