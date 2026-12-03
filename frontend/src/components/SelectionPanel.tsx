import { useEffect, useRef, useState } from 'react'
import { z } from 'zod'
import { errorMessage, isAbortError, request } from '../api/client'

export interface Selection { page: number; bbox: [number, number, number, number] }
const Preview = z.object({ page: z.number(), bbox: z.array(z.number()), text: z.string(), fingerprint: z.string(),
  blocks: z.array(z.object({ block_id: z.string(), skip_reason: z.string() })) })
const Translation = z.object({ text: z.string(), model: z.string(), prompt_tokens: z.number(), completion_tokens: z.number(), cost_estimate: z.number() })

export function SelectionPanel({ jobId, selection, onBlock }: {
  jobId: string | null; selection: Selection | null; onBlock: (id: string) => void
}) {
  const [preview, setPreview] = useState<z.infer<typeof Preview> | null>(null)
  const [result, setResult] = useState<z.infer<typeof Translation> | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const translationRef = useRef<AbortController | null>(null)

  useEffect(() => {
    setPreview(null); setResult(null); setError(''); setBusy(false)
    if (!jobId || !selection) return
    const controller = new AbortController()
    setBusy(true)
    request(`/jobs/${jobId}/selection/preview`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(selection), signal: controller.signal }, Preview)
      .then(setPreview).catch((cause) => { if (!isAbortError(cause)) setError(errorMessage(cause)) })
      .finally(() => { if (!controller.signal.aborted) setBusy(false) })
    return () => { controller.abort(); translationRef.current?.abort(); translationRef.current = null }
  }, [jobId, selection])

  async function translate() {
    if (!jobId || !selection || !preview || busy) return
    const controller = new AbortController()
    translationRef.current = controller
    setBusy(true); setError(''); setResult(null)
    try {
      const answer = await request(`/jobs/${jobId}/selection/translate`, { method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...selection, fingerprint: preview.fingerprint }), signal: controller.signal }, Translation)
      if (!controller.signal.aborted) setResult(answer)
    } catch (cause) { if (!isAbortError(cause)) setError(errorMessage(cause)) }
    finally { if (!controller.signal.aborted) setBusy(false) }
  }
  return <section className="panel">
    <h2 className="panel-title">选区翻译</h2>
    <p className="muted">在原文页按住鼠标拖出选区，核对文字后再生成侧栏译文。不会修改 PDF。</p>
    {busy && !preview ? <p>正在读取选区…</p> : null}
    {error ? <p className="alert alert-error">{error}</p> : null}
    {preview ? <>
      <h3>第 {preview.page} 页 · 提取的原文</h3>
      {preview.text ? <p className="chat-text">{preview.text}</p> : <p className="alert alert-warn">选区没有可提取的文字，图片文字需要 OCR。</p>}
      <p className="muted">请核对是否漏字、串栏或截断；图片和公式可能无法完整提取。</p>
      {preview.blocks.length ? <div><p>相交版面块：</p>{preview.blocks.map((block) =>
        <button className="chip chip-jump" key={block.block_id} onClick={() => onBlock(block.block_id)}>
          {block.block_id} · {block.skip_reason || '可翻译'}
        </button>)}</div> : null}
      <button className="btn btn-primary" disabled={!preview.text || busy} onClick={() => void translate()}>
        {busy ? '正在翻译…' : '原文无误，生成译文'}
      </button>
    </> : null}
    {result ? <div><h3>侧栏译文</h3><p className="chat-text">{result.text}</p>
      <p className="muted">{result.model} · token {result.prompt_tokens + result.completion_tokens} · 估算 ¥{result.cost_estimate}</p></div> : null}
  </section>
}
