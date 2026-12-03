/**
 * Task list.
 *
 * Use `job_id` (stable primary key) as key instead of array subscript - the list will move backward as new tasks are inserted.
 * The list data is not saved in the component, but is read directly from the store to avoid "local image expiration".
 */

import { useState } from 'react'
import { useShallow } from 'zustand/react/shallow'

import { errorMessage } from '../api/client'
import { cancelJob, deleteJob, resumeJob } from '../api/jobs'
import { isTerminal, type Job } from '../api/types'
import { stageLabel, statusLabel } from '../lib/labels'
import { useDocumentStore } from '../stores/documentStore'

export function JobList() {
  const rows = useDocumentStore(
    useShallow((state) =>
      state.jobOrder
        .map((id) => state.jobs[id])
        .filter((job): job is Job => Boolean(job)),
    ),
  )
  const activeJobId = useDocumentStore((state) => state.activeJobId)
  const selectJob = useDocumentStore((state) => state.selectJob)
  const removeJob = useDocumentStore((state) => state.removeJob)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<string | null>(null)

  const handleCancel = async (jobId: string) => {
    setPending(jobId)
    setError(null)
    try {
      await cancelJob(jobId)
      // Cancellation is collaborative: the real final state is pushed back by SSE/polling, and the state is not changed here.
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      setPending(null)
    }
  }

  const handleResume = async (job: Job) => {
    // `degradation_required` is the question that the backend stopped to ask: there are several pages that have neither text layer nor OCR.
    // Continue to translate them and they will lack content. Clicking "Continue" is the answer in itself, so let the user see the cost first before bringing in authorization.
    const degraded = job.error_code === 'degradation_required'
    if (degraded && !window.confirm(`${job.error}\n\n仍要继续翻译吗？缺内容的页无法补回。`)) {
      return
    }
    setPending(job.job_id)
    setError(null)
    try {
      const result = await resumeJob(job.job_id, degraded)
      if (!result.resumed) setError('该任务没有可复用的中间产物，请重新上传')
      //The status after continued running is also pushed back by SSE/polling.
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      setPending(null)
    }
  }

  const handleDelete = async (job: Job) => {
    // Deletion will be cleared along with the original, translation, and layout JSON and cannot be recovered. Let me ask first.
    if (!window.confirm(`删除任务「${job.filename}」及其产物？此操作不可恢复。`)) return
    setPending(job.job_id)
    setError(null)
    try {
      await deleteJob(job.job_id)
      removeJob(job.job_id)
    } catch (cause) {
      setError(errorMessage(cause))
    } finally {
      setPending(null)
    }
  }

  return (
    <section className="panel panel-grow">
      <h2 className="panel-title">
        任务 <span className="muted">({rows.length})</span>
      </h2>
      {error ? <p className="alert alert-error">{error}</p> : null}
      {rows.length === 0 ? (
        <p className="muted">还没有任务。</p>
      ) : (
        <ul className="job-list">
          {rows.map((job) => {
            const active = job.job_id === activeJobId
            const terminal = isTerminal(job.status)
            return (
              <li key={job.job_id}>
                <div className={`job-row${active ? ' is-active' : ''}`}>
                  <button
                    type="button"
                    className="job-main"
                    onClick={() => selectJob(job.job_id)}
                    title={job.job_id}
                  >
                    <span className="job-name">{job.filename}</span>
                    <span className={`chip chip-${job.status}`}>{statusLabel(job.status)}</span>
                    <span className="job-sub">
                      {stageLabel(job.stage)} · {job.percent}%
                    </span>
                    <span className="bar">
                      <span className="bar-fill" style={{ width: `${job.percent}%` }} />
                    </span>
                  </button>
                  <div className="job-acts">
                    {terminal
                      ? job.resumable && (
                          <button
                            type="button"
                            className="btn btn-ghost"
                            disabled={pending === job.job_id}
                            onClick={() => void handleResume(job)}
                            title={`从「${stageLabel(job.failed_stage || job.stage)}」阶段继续`}
                          >
                            {pending === job.job_id ? '继续中…' : '继续'}
                          </button>
                        )
                      : (
                          <button
                            type="button"
                            className="btn btn-ghost"
                            disabled={pending === job.job_id || job.cancel_requested}
                            onClick={() => void handleCancel(job.job_id)}
                          >
                            {job.cancel_requested || pending === job.job_id ? '取消中…' : '取消'}
                          </button>
                        )}
                    <button
                      type="button"
                      className="btn btn-ghost btn-danger"
                      disabled={pending === job.job_id}
                      onClick={() => void handleDelete(job)}
                      title="删除任务及其产物"
                    >
                      删除
                    </button>
                  </div>
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
