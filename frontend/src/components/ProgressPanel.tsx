/** The progress panel of the current task: status, stage, progress bar, error, cancellation and download entry. */

import { useState } from 'react'

import { errorMessage } from '../api/client'
import { cancelJob, downloadUrl } from '../api/jobs'
import { isSuccess, isTerminal, type Job } from '../api/types'
import { stageLabel, statusLabel } from '../lib/labels'
import { useDocumentStore } from '../stores/documentStore'

export function ProgressPanel({ job }: { job: Job }) {
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const terminal = isTerminal(job.status)
  // Bring the product version number: If you don't bring it after the entire article is reflowed, the browser cache will directly hand over the old file.
  const artifactVersion = useDocumentStore((state) => state.artifactVersions[job.job_id] ?? 0)

  const handleCancel = async () => {
    setPending(true)
    setError(null)
    try {
      await cancelJob(job.job_id)
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      setPending(false)
    }
  }

  return (
    <section className="panel">
      <h2 className="panel-title">进度</h2>
      <p className="job-name" title={job.job_id}>
        {job.filename}
      </p>
      <p className="row-between">
        <span className={`chip chip-${job.status}`}>{statusLabel(job.status)}</span>
        <span className="muted">{stageLabel(job.stage)}</span>
      </p>
      <span className="bar bar-lg">
        <span className="bar-fill" style={{ width: `${job.percent}%` }} />
      </span>
      <p className="muted">
        {job.total > 0 ? `${job.progress} / ${job.total}` : '等待计数'} · {job.percent}%
      </p>
      {job.cancel_requested && !terminal ? (
        <p className="alert alert-warn">已请求取消，等待当前批次收尾。</p>
      ) : null}
      {job.error ? <p className="alert alert-error">{job.error}</p> : null}
      {/* "What to do next" derived from the error code is more like an operation guide for the user than an error description. */}
      {job.user_action ? <p className="muted">{job.user_action}</p> : null}
      {error ? <p className="alert alert-error">{error}</p> : null}
      <div className="btn-row">
        {isSuccess(job.status) ? (
          <a className="btn btn-primary" href={downloadUrl(job.job_id, artifactVersion)} download>
            下载译文 PDF
          </a>
        ) : null}
        {terminal ? null : (
          <button
            type="button"
            className="btn btn-ghost"
            disabled={pending || job.cancel_requested}
            onClick={() => void handleCancel()}
          >
            取消任务
          </button>
        )}
      </div>
    </section>
  )
}
