/**
 *Upload area.
 *
 * Three ways to prevent serious errors (general fixes for uploading bugs in bug statistics.md):
 * - `AbortController` ensures that only one upload is in flight at the same time, and connecting points will not generate two tasks;
 * - Disable input during `busy` to prevent users from repeatedly clicking without seeing feedback;
 * - abort when uninstalling to avoid settingState in the callback after leaving the page.
 */

import { useEffect, useRef, useState, type DragEvent } from 'react'

import { errorMessage, isAbortError } from '../api/client'
import { uploadDocument } from '../api/jobs'
import type { Job } from '../api/types'

interface Props {
  onUploaded: (job: Job) => void
}

export function UploadDropzone({ onUploaded }: Props) {
  const inputRef = useRef<HTMLInputElement | null>(null)
  const inFlight = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => () => inFlight.current?.abort(), [])

  const send = async (file: File) => {
    if (!file.name.toLowerCase().endsWith('.pdf')) {
      setError('只接受 .pdf 文件')
      return
    }
    inFlight.current?.abort()
    const controller = new AbortController()
    inFlight.current = controller
    setBusy(true)
    setError(null)
    try {
      const job = await uploadDocument(file, controller.signal)
      onUploaded(job)
    } catch (cause) {
      if (!isAbortError(cause)) setError(errorMessage(cause))
    } finally {
      // Only when you are still "currently uploading" will you return to busy, and the replaced state will not be allowed to move.
      if (inFlight.current === controller) {
        inFlight.current = null
        setBusy(false)
      }
    }
  }

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault()
    setDragging(false)
    const file = event.dataTransfer.files.item(0)
    if (file) void send(file)
  }

  return (
    <section className="panel">
      <h2 className="panel-title">上传文献</h2>
      <div
        className={`dropzone${dragging ? ' is-dragging' : ''}${busy ? ' is-busy' : ''}`}
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        onClick={() => !busy && inputRef.current?.click()}
        role="button"
        tabIndex={0}
        onKeyDown={(event) => {
          if (event.key === 'Enter' || event.key === ' ') inputRef.current?.click()
        }}
      >
        <p>{busy ? '正在上传…' : '拖入 PDF，或点击选择文件'}</p>
        <small>服务端限制 64 MB，仅支持 .pdf</small>
      </div>
      <input
        ref={inputRef}
        className="visually-hidden"
        type="file"
        accept="application/pdf,.pdf"
        disabled={busy}
        onChange={(event) => {
          const file = event.target.files?.item(0)
          // Clear value, otherwise selecting the same file continuously will not trigger change again.
          event.target.value = ''
          if (file) void send(file)
        }}
      />
      {error ? <p className="alert alert-error">{error}</p> : null}
    </section>
  )
}
