/**
 * Downgrade channel for SSE: `GET /api/jobs/{id}` polling.
 *
 * Use this as a fallback when the browser does not have an EventSource (or SSE is completely strangled by the middle layer). The constraints come from plan.md §6.2:
 * Stop if it fails three times in a row. Do not retry indefinitely to fill up the backend. Each request carries a signal and is canceled immediately when switching tasks.
 */

import { useEffect } from 'react'

import { errorMessage, isAbortError } from '../api/client'
import { getJob } from '../api/jobs'
import { isTerminal } from '../api/types'
import { useDocumentStore } from '../stores/documentStore'

const MAX_CONSECUTIVE_FAILURES = 3

export function useJobPoll(
  jobId: string | null,
  enabled: boolean,
  intervalMs = 2000,
): void {
  const upsertJob = useDocumentStore((state) => state.upsertJob)

  useEffect(() => {
    if (!jobId || !enabled) return

    const controller = new AbortController()
    let stopped = false
    let failures = 0
    let timer: number | undefined

    const tick = async () => {
      try {
        const job = await getJob(jobId, controller.signal)
        failures = 0
        upsertJob(job)
        if (isTerminal(job.status)) {
          stopped = true
          return
        }
      } catch (error) {
        if (isAbortError(error)) return
        failures += 1
        if (failures >= MAX_CONSECUTIVE_FAILURES) {
          console.warn(`[poll] ${jobId} 连续失败 ${failures} 次，停止轮询：${errorMessage(error)}`)
          stopped = true
          return
        }
      }
      if (!stopped) timer = window.setTimeout(() => void tick(), intervalMs)
    }

    void tick()

    return () => {
      stopped = true
      controller.abort()
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [jobId, enabled, intervalMs, upsertJob])
}
