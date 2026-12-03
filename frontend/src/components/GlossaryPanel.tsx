/**
 * Terminology surface panel: Maintain "original text → translation" comparison so that the same term can be translated consistently throughout the text or even across documents.
 *
 * Three design constraints (corresponding to item 9 of process.md):
 * - The glossary is written over the entire table, so the complete table must be held locally and sent back in full when saving;
 * - Unhit terms will not be entered into the prompt, so there is no filtering of "Is this term useful?";
 * - Change the translation cache key when changing a term. The panel should clearly inform the user that "the translated paragraph will be re-translated according to the new term".
 *
 * Use one AbortController each for loading and saving: setState is not allowed to be called back after the component is unloaded.
 */

import { useEffect, useRef, useState } from 'react'

import { errorMessage, isAbortError } from '../api/client'
import { getGlossary, putGlossary } from '../api/glossary'
import type { GlossaryTerm } from '../api/types'

interface Row extends GlossaryTerm {
  /** Only used for React key: making key by index will cause the input focus and content to be misaligned when deleting the middle row. */
  key: number
}

function toRows(entries: GlossaryTerm[], nextKey: () => number): Row[] {
  return entries.map((entry) => ({ ...entry, key: nextKey() }))
}

function toEntries(rows: Row[]): GlossaryTerm[] {
  return rows
    .filter((row) => row.source.trim() && row.target.trim())
    .map((row) => ({
      source: row.source.trim(),
      target: row.target.trim(),
      case_sensitive: row.case_sensitive,
      note: row.note.trim(),
    }))
}

/** Dirty checking only looks at fields that will be submitted, and blank differences are not counted as changes. */
function signature(rows: Row[]): string {
  return JSON.stringify(toEntries(rows))
}

export function GlossaryPanel() {
  const [rows, setRows] = useState<Row[]>([])
  const [fingerprint, setFingerprint] = useState('')
  const [saved, setSaved] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const nextKey = useRef(0)
  const inFlight = useRef<AbortController | null>(null)
  const allocateKey = () => (nextKey.current += 1)

  useEffect(() => {
    const controller = new AbortController()
    inFlight.current = controller
    getGlossary(controller.signal)
      .then((payload) => {
        const loaded = toRows(payload.entries, allocateKey)
        setRows(loaded)
        setFingerprint(payload.fingerprint)
        setSaved(signature(loaded))
      })
      .catch((cause: unknown) => {
        if (!isAbortError(cause)) setError(errorMessage(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [])

  const dirty = signature(rows) !== saved
  const incomplete = rows.some((row) => !row.source.trim() || !row.target.trim())

  const patch = (key: number, changes: Partial<GlossaryTerm>) => {
    setRows((current) =>
      current.map((row) => (row.key === key ? { ...row, ...changes } : row)),
    )
    setNotice(null)
  }

  const save = async () => {
    const controller = new AbortController()
    inFlight.current = controller
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const payload = await putGlossary(toEntries(rows), controller.signal)
      // Use the table returned by the backend to rebuild the local state: the backend will remove duplicates and discard empty entries, and the local must converge accordingly.
      // Otherwise, the interface will display a table that "seems to have been saved, but is actually unavailable".
      const reloaded = toRows(payload.entries, () => (nextKey.current += 1))
      setRows(reloaded)
      setFingerprint(payload.fingerprint)
      setSaved(signature(reloaded))
      setNotice(`已保存 ${payload.entries.length} 条术语`)
    } catch (cause) {
      if (!isAbortError(cause)) setError(errorMessage(cause))
    } finally {
      if (inFlight.current === controller) {
        inFlight.current = null
        setSaving(false)
      }
    }
  }

  return (
    // Collapse into one line: The glossary is a low-frequency setting. When expanded, the task list in the left column will be squashed (the task list is the main area).
    <details className="panel panel-collapse">
      <summary className="panel-title">
        术语表
        <span className="muted">{fingerprint ? fingerprint : '空表'}</span>
      </summary>

      {loading ? <p className="muted">正在读取…</p> : null}

      {!loading && rows.length === 0 ? (
        <p className="muted">还没有术语。添加后，翻译时会按给定译法强制统一。</p>
      ) : null}

      {rows.length > 0 ? (
        <ul className="gloss-list">
          {rows.map((row) => (
            <li className="gloss-row" key={row.key}>
              <div className="gloss-fields">
                <input
                  className="gloss-input"
                  value={row.source}
                  placeholder="原文"
                  aria-label="术语原文"
                  onChange={(event) => patch(row.key, { source: event.target.value })}
                />
                <input
                  className="gloss-input"
                  value={row.target}
                  placeholder="译文"
                  aria-label="术语译文"
                  onChange={(event) => patch(row.key, { target: event.target.value })}
                />
                <input
                  className="gloss-input gloss-note"
                  value={row.note}
                  placeholder="备注（可选，会写进提示词）"
                  aria-label="术语备注"
                  onChange={(event) => patch(row.key, { note: event.target.value })}
                />
              </div>
              <div className="gloss-acts">
                <button
                  type="button"
                  className={`btn btn-ghost gloss-case${row.case_sensitive ? ' is-on' : ''}`}
                  title={row.case_sensitive ? '当前区分大小写' : '当前忽略大小写'}
                  aria-pressed={row.case_sensitive}
                  onClick={() => patch(row.key, { case_sensitive: !row.case_sensitive })}
                >
                  Aa
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  title="删除这一条"
                  onClick={() => {
                    setRows((current) => current.filter((item) => item.key !== row.key))
                    setNotice(null)
                  }}
                >
                  ×
                </button>
              </div>
            </li>
          ))}
        </ul>
      ) : null}

      <div className="btn-row">
        <button
          type="button"
          className="btn"
          onClick={() =>
            setRows((current) => [
              ...current,
              { key: allocateKey(), source: '', target: '', case_sensitive: false, note: '' },
            ])
          }
        >
          新增术语
        </button>
        <button type="button" className="btn btn-primary" disabled={saving || !dirty} onClick={save}>
          {saving ? '保存中…' : '保存'}
        </button>
      </div>

      {incomplete ? <p className="muted">只填了一侧的行不会被保存。</p> : null}
      {dirty ? <p className="muted">改动只作用于之后发起的翻译：缓存键带术语表指纹，旧译文不会被复用。</p> : null}
      {notice ? <p className="alert">{notice}</p> : null}
      {error ? <p className="alert alert-error">{error}</p> : null}
    </details>
  )
}
