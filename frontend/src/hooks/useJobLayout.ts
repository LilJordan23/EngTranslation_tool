/**
 * The layout structure (`/api/jobs/{id}/layout`) is pulled on demand.
 *
 * The backend only downloads the layout file during the extraction stage. Requests made earlier than this stage will return 409 - this is not an error, it is just "not ready yet".
 * Therefore, 409 will be retried regularly, and other errors will be stopped immediately (to avoid retrying 404/500 until the backend is full).
 */

import { useEffect } from 'react'

import { ApiError, errorMessage, isAbortError } from '../api/client'
import { getLayout } from '../api/jobs'
import { useDocumentStore } from '../stores/documentStore'

const RETRY_MS = 1500
const MAX_RETRIES = 12

export function useJobLayout(jobId: string | null, ready: boolean): void {
  const setLayout = useDocumentStore((state) => state.setLayout)

  useEffect(() => {
    if (!jobId || !ready) return
    if (useDocumentStore.getState().layouts[jobId]) return

    const controller = new AbortController()
    let retries = 0
    let timer: number | undefined

    const attempt = async () => {
      try {
        const layout = await getLayout(jobId, controller.signal)
        setLayout(jobId, layout)
      } catch (error) {
        if (isAbortError(error)) return
        const notReady = error instanceof ApiError && error.status === 409
        if (notReady && retries < MAX_RETRIES) {
          retries += 1
          timer = window.setTimeout(() => void attempt(), RETRY_MS)
          return
        }
        if (!notReady) console.warn(`[layout] ${jobId} 拉取失败：${errorMessage(error)}`)
      }
    }

    void attempt()

    return () => {
      controller.abort()
      if (timer !== undefined) clearTimeout(timer)
    }
  }, [jobId, ready, setLayout])
}
