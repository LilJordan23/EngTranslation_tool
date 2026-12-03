/**
 * Review comments: write down comments in the layout block, and then export them into a report.
 *
 * Stable address for anchor point multiplexing study (`<page>:<block order>`, both 0-based) - `P4·#3` displayed on the panel and `4:3` in the report
 * is the same position. Once the two sets of coordinates drift, the annotation will be hung on other blocks and cannot be seen. So the block number is never assembled on the frontend:
 * Always taken from the selected block on the PDF (or the record listed in the backend), and sent back unchanged when submitting.
 *
 * Pull the list again for each addition, deletion, and modification instead of inserting/deleting locally: the order is determined by the backend (according to the order of the blocks in the document,
 * "10:2 is ranked after 9:3" This rule cannot be ranked on the frontend), and sooner or later the local version will not match the order in the report.
 *
 * The export report is **generated on demand**: only when the extraction is completed, the report will still be output, and the header will indicate "No translation comparison".
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { errorMessage, isAbortError } from '../api/client'
import {
  annotationsExportUrl,
  bilingualUrl,
  createAnnotation,
  deleteAnnotation,
  listAnnotations,
  updateAnnotation,
} from '../api/jobs'
import { isSuccess, type Annotation, type AnnotationTag, type Job } from '../api/types'
import { blockLabel } from '../lib/labels'

/** The classification value is the same as the display copy; the copy is consistent with the backend `reports.TAG_LABELS`. "Problem" is written in the report, and nothing else can be written in the panel. */
const TAGS: readonly { value: AnnotationTag; label: string }[] = [
  { value: 'note', label: '备注' },
  { value: 'issue', label: '问题' },
  { value: 'suggestion', label: '建议' },
]

const TAG_LABELS: Record<AnnotationTag, string> = {
  note: '备注',
  issue: '问题',
  suggestion: '建议',
}

/** Consistent with the backend `jobs.ANNOTATION_BODY_MAX`: the frontend blocks it first, saving a necessary 422 round trip. */
const BODY_MAX = 2000

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

/** `created_at` is an ISO string with time zone, converted to local time for reading; if it cannot be parsed, it will be displayed as is and not hidden. */
function when(value: string): string {
  const at = new Date(value)
  if (Number.isNaN(at.getTime())) return value
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}`
}

interface Props {
  job: Job | null
  /** The currently selected block on the PDF; it is also the default answer to "Which block should the new annotation be placed on?" */
  selectedBlockId: string | null
  /** Click the block number on the comment to jump to that block; `null` means that the layout is not loaded and will be reduced to display only. */
  onJumpToBlock: ((blockId: string) => void) | null
}

export function AnnotationPanel({ job, selectedBlockId, onJumpToBlock }: Props) {
  const jobId = job?.job_id ?? null
  const [items, setItems] = useState<Annotation[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [draftBlock, setDraftBlock] = useState('')
  const [draftTag, setDraftTag] = useState<AnnotationTag>('note')
  const [draftBody, setDraftBody] = useState('')
  const [creating, setCreating] = useState(false)
  /** The item being edited (just a local draft, the list will not be moved before saving). */
  const [editing, setEditing] = useState<{ id: string; body: string; tag: AnnotationTag } | null>(
    null,
  )
  const [pendingId, setPendingId] = useState<string | null>(null)
  // Requests in transit cannot fall on new tasks: after changing tasks, the old response will be the annotation of the previous document.
  const jobIdRef = useRef(jobId)
  jobIdRef.current = jobId

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (!jobId) return
      const result = await listAnnotations(jobId, signal)
      if (jobIdRef.current !== jobId) return
      setItems(result.annotations)
    },
    [jobId],
  )

  useEffect(() => {
    setItems([])
    setError(null)
    setNotice(null)
    setEditing(null)
    setDraftBody('')
    setDraftTag('note')
    setDraftBlock('')
    // The mark of the request in transit must also be reset: after changing the task, the `finally` of the old request may be unclear because "it is no longer this task".
    // Both buttons will remain disabled forever.
    setCreating(false)
    setPendingId(null)
    if (!jobId) return
    const controller = new AbortController()
    setLoading(true)
    load(controller.signal)
      .catch((cause: unknown) => {
        if (isAbortError(cause) || jobIdRef.current !== jobId) return
        setError(errorMessage(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted && jobIdRef.current === jobId) setLoading(false)
      })
    return () => controller.abort()
  }, [jobId, load])

  // Click on a block on the PDF to change the anchor point: the placement point of the annotation is always "the block you are looking at", and you should not let people mark the block number by hand.
  useEffect(() => {
    if (selectedBlockId) setDraftBlock(selectedBlockId)
  }, [selectedBlockId])

  async function create() {
    if (!jobId || creating) return
    const blockId = draftBlock.trim()
    const body = draftBody.trim()
    if (!blockId || !body) return
    setCreating(true)
    setError(null)
    setNotice(null)
    try {
      await createAnnotation(jobId, blockId, body, draftTag)
      if (jobIdRef.current !== jobId) return
      setDraftBody('')
      await load()
      setNotice('已添加 1 条批注')
    } catch (cause) {
      if (isAbortError(cause)) return
      setError(errorMessage(cause))
    } finally {
      setCreating(false)
    }
  }

  async function saveEdit() {
    if (!jobId || !editing || pendingId) return
    const body = editing.body.trim()
    if (!body) return
    setPendingId(editing.id)
    setError(null)
    setNotice(null)
    try {
      await updateAnnotation(jobId, editing.id, { body, tag: editing.tag })
      if (jobIdRef.current !== jobId) return
      setEditing(null)
      await load()
      setNotice('已更新')
    } catch (cause) {
      if (isAbortError(cause)) return
      setError(errorMessage(cause))
    } finally {
      setPendingId(null)
    }
  }

  async function remove(annotationId: string) {
    if (!jobId || pendingId) return
    setPendingId(annotationId)
    setError(null)
    setNotice(null)
    try {
      await deleteAnnotation(jobId, annotationId)
      if (jobIdRef.current !== jobId) return
      if (editing?.id === annotationId) setEditing(null)
      await load()
      setNotice('已删除')
    } catch (cause) {
      if (isAbortError(cause)) return
      setError(errorMessage(cause))
    } finally {
      // Unconditional reset: Bring the guard of "It's still not this task". After changing the task, the old request will leave the button in the disabled state permanently.
      setPendingId(null)
    }
  }

  if (!jobId) {
    return (
      <section className="panel">
        <h2 className="panel-title">审稿批注</h2>
        <p className="muted">先选一个任务。</p>
      </section>
    )
  }

  const busy = creating || pendingId !== null
  const translated = job !== null && isSuccess(job.status)

  return (
    <section className="panel">
      <h2 className="panel-title">审稿批注</h2>

      <div className="stat-section">
        <h3 className="stat-title">{draftBlock ? `新增批注 · ${blockLabel(draftBlock)}` : '新增批注'}</h3>
        <div className="anno-form">
          <input
            className="anno-input"
            value={draftBlock}
            placeholder="块号（在左侧页面上点一块）"
            aria-label="批注锚定的块号"
            onChange={(event) => setDraftBlock(event.target.value)}
          />
          <select
            className="anno-select"
            value={draftTag}
            aria-label="批注分类"
            onChange={(event) => setDraftTag(event.target.value as AnnotationTag)}
          >
            {TAGS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
          </select>
        </div>
        <textarea
          className="anno-textarea"
          rows={3}
          value={draftBody}
          maxLength={BODY_MAX}
          placeholder="写下你的意见（例如：这里的术语前后不一致）"
          disabled={creating}
          onChange={(event) => setDraftBody(event.target.value)}
        />
        <div className="btn-row">
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || !draftBlock.trim() || !draftBody.trim()}
            onClick={() => void create()}
          >
            {creating ? '提交中…' : '记下这条批注'}
          </button>
          <span className="muted anno-counter">
            {draftBody.length} / {BODY_MAX}
          </span>
        </div>
        {!draftBlock.trim() ? (
          <p className="muted">先在左侧页面上点一个块，或直接填块号（形如 4:3，页码与块序都从 0 起）。</p>
        ) : null}
      </div>

      {error ? <p className="alert alert-error">{error}</p> : null}
      {notice ? <p className="alert">{notice}</p> : null}

      <div className="stat-section">
        <h3 className="stat-title">
          批注清单{items.length ? `（${items.length} 条）` : ''}
        </h3>
        {loading ? <p className="muted">正在读取…</p> : null}
        {!loading && items.length === 0 ? (
          <p className="muted">这份文档还没有批注。</p>
        ) : null}
        <ul className="anno-list">
          {items.map((item) => (
            <li className="anno-item" key={item.annotation_id}>
              <div className="anno-head">
                <button
                  type="button"
                  className="chip chip-jump"
                  title={
                    onJumpToBlock ? `跳到第 ${blockLabel(item.block_id)}` : '版面还没加载，暂时无法定位'
                  }
                  disabled={!onJumpToBlock}
                  onClick={() => onJumpToBlock?.(item.block_id)}
                >
                  {blockLabel(item.block_id)}
                </button>
                <span className="anno-tag">{TAG_LABELS[item.tag] ?? item.tag}</span>
                <span className="muted anno-time">{when(item.created_at)}</span>
              </div>

              {editing?.id === item.annotation_id ? (
                <>
                  <select
                    className="anno-select"
                    value={editing.tag}
                    aria-label="批注分类"
                    onChange={(event) =>
                      setEditing({ ...editing, tag: event.target.value as AnnotationTag })
                    }
                  >
                    {TAGS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  <textarea
                    className="anno-textarea"
                    rows={3}
                    value={editing.body}
                    maxLength={BODY_MAX}
                    onChange={(event) => setEditing({ ...editing, body: event.target.value })}
                  />
                  <div className="btn-row">
                    <button
                      type="button"
                      className="btn btn-primary"
                      disabled={busy || !editing.body.trim()}
                      onClick={() => void saveEdit()}
                    >
                      保存
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost"
                      disabled={busy}
                      onClick={() => setEditing(null)}
                    >
                      取消
                    </button>
                  </div>
                </>
              ) : (
                <>
                  <p className="anno-body">{item.body}</p>
                  <div className="btn-row">
                    <button
                      type="button"
                      className="btn btn-ghost"
                      title="改这条批注的正文或分类；锚定的块不可改"
                      disabled={busy}
                      onClick={() =>
                        setEditing({ id: item.annotation_id, body: item.body, tag: item.tag })
                      }
                    >
                      编辑
                    </button>
                    <button
                      type="button"
                      className="btn btn-ghost btn-danger"
                      disabled={busy}
                      onClick={() => void remove(item.annotation_id)}
                    >
                      删除
                    </button>
                  </div>
                </>
              )}
            </li>
          ))}
        </ul>
      </div>

      <div className="stat-section">
        <h3 className="stat-title">导出</h3>
        <div className="btn-row">
          <a className="btn btn-ghost" href={annotationsExportUrl(jobId, 'markdown')}>
            批注报告 · Markdown
          </a>
          <a className="btn btn-ghost" href={annotationsExportUrl(jobId, 'csv')}>
            批注报告 · CSV
          </a>
        </div>
        <div className="btn-row">
          {translated ? (
            <>
              <a className="btn btn-ghost" href={bilingualUrl(jobId, 'side')}>
                对照本 · 并排
              </a>
              <a className="btn btn-ghost" href={bilingualUrl(jobId, 'stack')}>
                对照本 · 交替页
              </a>
            </>
          ) : (
            <span className="muted">对照本要等译文生成后才能合成（任务完成即出现入口）。</span>
          )}
        </div>
        <p className="muted">
          报告里每条批注都带原文与译文对照；版面或译文还没生成时照样出报告，抬头会写明缺了哪一段。
        </p>
      </div>
    </section>
  )
}
