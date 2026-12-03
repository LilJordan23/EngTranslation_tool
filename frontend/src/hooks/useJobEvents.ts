/**
 * SSE consumer (corresponding implementation of B1.1/B1.4/B2.1/B4.1 of plan.md §6.2).
 *
 * The backend `/api/jobs/{id}/events` polls the database every 0.4s and pushes the payload changes after entering the final state.
 * The server will actively cut off the flow. Responsible here:
 * - Uninstall `close()` and never let EventSource leak;
 * - Immediately drop the store and close it after receiving the final state, without triggering the infinite loop of "automatic reconnection after disconnection";
 * - For non-terminal disconnection, press 1s→2s→4s→8s... to retreat and reconnect; if no frame is received for `MAX_SSE_FAILURES` times,
 * Determine "this channel is unavailable", stop reconnection and return to `degraded`, and the caller temporarily switches to polling;
 * - Downgrade is not permanent: every `SSE_RETRY_MS` probe, the channel is restored (frame received, or the connection is stable and alive
 * `OPEN_STABLE_MS`) will return to `open`, and the caller will turn off polling;
 * - Throttle writing to the store about 4 times/second to avoid re-rendering the entire tree with setState one by one.
 *
 * Key point: health is based on "whether the frame is actually received", not `onopen`. The agent "immediately after accepting the connection
 * When "disconnected", `onopen` will be triggered every time. If you use it to clear the failure count, you will never be able to reconnect and will always be reconnected.
 */

import { useEffect, useState } from 'react'

import { apiUrl } from '../api/client'
import { JobSchema } from '../api/schemas'
import { isTerminal, type Job } from '../api/types'
import { useDocumentStore } from '../stores/documentStore'

const THROTTLE_MS = 250
const BACKOFF_BASE_MS = 1000
const BACKOFF_MAX_MS = 30_000
/** The backoff index is capped to prevent setTimeout from being treated as 0/extremely long delay after `2 ** n` overflows into Infinity. */
const BACKOFF_MAX_STEPS = 5
/** Give up SSE if "connected but not received a frame" so many times in a row. Press the retraction button above to converge in about 15 seconds. */
const MAX_SSE_FAILURES = 5
/** After downgrading, probe every so long, and automatically switch back to SSE when the agent recovers. */
const SSE_RETRY_MS = 30_000
/** Stable survival for so long after being connected is considered recovery: some tasks have no payload changes for a long time, only heartbeat annotation frames. */
const OPEN_STABLE_MS = 3000

/**
 * `idle`: There is no task or the browser does not support it; `connecting`: Establishing/reconnecting;
 * `open`: Channel confirmation is available (frames received, or the connection is stable and alive); `degraded`: SSE has been abandoned, please use polling instead.
 */
export type SseStatus = 'idle' | 'connecting' | 'open' | 'degraded'

function parsePayload(raw: string): Job | null {
  let data: unknown
  try {
    data = JSON.parse(raw)
  } catch {
    // Heartbeat annotation frames will not be entered into onmessage, and bad frames will be ignored directly.
    return null
  }
  // The same schema as `client.ts`: the original `as Job` of this channel of SSE will also swallow missing fields.
  //The result is just "the progress bar doesn't move" - harder to find than the polling path. Bad frames are discarded here and left to polling.
  const parsed = JobSchema.safeParse(data)
  return parsed.success ? parsed.data : null
}

export function useJobEvents(jobId: string | null): SseStatus {
  const upsertJob = useDocumentStore((state) => state.upsertJob)
  const [status, setStatus] = useState<SseStatus>('idle')

  useEffect(() => {
    if (!jobId || typeof EventSource === 'undefined') {
      setStatus('idle')
      return
    }

    let source: EventSource | null = null
    let disposed = false
    /** The server is disconnected due to the final state or the local has obtained the final state: no reconnection. */
    let finished = false
    /** The number of consecutive "connected but not received a frame" times, cleared when a frame is received. */
    let failures = 0
    /** The channel has been determined to be unavailable and is being retrieved through scheduled detection. At this point the status remains `degraded`, leaving polling open. */
    let degraded = false
    let reconnectTimer: number | undefined
    let retryTimer: number | undefined
    let stableTimer: number | undefined
    let flushTimer: number | undefined
    let pending: Job | null = null

    const flush = () => {
      flushTimer = undefined
      if (!pending) return
      const job = pending
      pending = null
      upsertJob(job)
    }

    const schedule = (job: Job) => {
      pending = job
      if (isTerminal(job.status)) {
        // The final state is the final fact and cannot be delayed by the throttling window.
        if (flushTimer !== undefined) {
          clearTimeout(flushTimer)
          flushTimer = undefined
        }
        flush()
        return
      }
      if (flushTimer === undefined) {
        flushTimer = window.setTimeout(flush, THROTTLE_MS)
      }
    }

    const clearStable = () => {
      if (stableTimer !== undefined) {
        clearTimeout(stableTimer)
        stableTimer = undefined
      }
    }

    /** Channel confirmation is available: clear the failure count and recover from degradation (the caller turns off polling accordingly). */
    const markHealthy = () => {
      clearStable()
      failures = 0
      degraded = false
      setStatus('open')
    }

    const connect = () => {
      if (disposed || finished) return
      // Do not switch to state during detection, otherwise the App will think that SSE is good and turn off polling, and it will have to be re-enabled if the detection fails.
      if (!degraded) setStatus('connecting')
      source = new EventSource(apiUrl(`/jobs/${jobId}/events`))

      source.onopen = () => {
        // It only indicates that the handshake is successful, but it does not mean that the channel is available, so the failure count cannot be cleared yet;
        // But the ability to survive stably OPEN_STABLE_MS means that this is not a "connect and disconnect" agent.
        if (disposed || finished) return
        if (!degraded) setStatus('open')
        clearStable()
        stableTimer = window.setTimeout(() => {
          stableTimer = undefined
          if (!disposed && !finished) markHealthy()
        }, OPEN_STABLE_MS)
      }

      source.onmessage = (event: MessageEvent<string>) => {
        markHealthy()
        const job = parsePayload(event.data)
        if (!job) return
        schedule(job)
        if (isTerminal(job.status)) {
          finished = true
          source?.close()
          source = null
        }
      }

      source.onerror = () => {
        if (disposed || finished) return
        clearStable()
        source?.close()
        source = null
        failures += 1
        if (failures >= MAX_SSE_FAILURES) {
          // This will always fail when the agent continues to disconnect: let polling take care of it first, don't reconnect infinitely, and then probe again regularly.
          if (!degraded) console.warn(`[sse] ${jobId} 连续 ${failures} 次未收到数据，降级为轮询`)
          degraded = true
          setStatus('degraded')
          retryTimer = window.setTimeout(connect, SSE_RETRY_MS)
          return
        }
        const delay = Math.min(
          BACKOFF_MAX_MS,
          BACKOFF_BASE_MS * 2 ** Math.min(failures - 1, BACKOFF_MAX_STEPS),
        )
        reconnectTimer = window.setTimeout(connect, delay)
      }
    }

    connect()

    return () => {
      disposed = true
      if (reconnectTimer !== undefined) clearTimeout(reconnectTimer)
      if (retryTimer !== undefined) clearTimeout(retryTimer)
      if (stableTimer !== undefined) clearTimeout(stableTimer)
      if (flushTimer !== undefined) clearTimeout(flushTimer)
      source?.close()
      source = null
    }
  }, [jobId, upsertJob])

  return status
}
