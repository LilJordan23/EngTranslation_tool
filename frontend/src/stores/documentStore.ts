import { create } from 'zustand'

import type { DocumentLayout, Job } from '../api/types'

/**
 * Document state: local copy of server-side facts (task list, current task, layout structure).
 *
 * Only "things that have been calculated by the server" are stored here. The progress is not calculated in another image on the frontend - see plan.md §6.2
 * State separation constraints (C2.1/C4.2). View states (zoom, page number, selected block) are in `useViewStore`.
 */
interface DocumentState {
  jobs: Record<string, Job>
  /** Task number order, most recently uploaded first. */
  jobOrder: string[]
  layouts: Record<string, DocumentLayout>
  activeJobId: string | null
  /**
   * Task → Product version number. Only "Entire article rearrangement" will +1, which is to change the URL of `/download`:
   * When the product content changes but the address remains the same, PDF.js's URL cache and browser cache will continue to serve the old file.
   */
  artifactVersions: Record<string, number>

  upsertJob: (job: Job) => void
  setJobs: (jobs: Job[]) => void
  setLayout: (jobId: string, layout: DocumentLayout) => void
  removeJob: (jobId: string) => void
  selectJob: (jobId: string | null) => void
  bumpArtifactVersion: (jobId: string) => void
}

export const useDocumentStore = create<DocumentState>()((set) => ({
  jobs: {},
  jobOrder: [],
  layouts: {},
  activeJobId: null,
  artifactVersions: {},

  upsertJob: (job) =>
    set((state) => ({
      jobs: { ...state.jobs, [job.job_id]: job },
      jobOrder: state.jobs[job.job_id]
        ? state.jobOrder
        : [job.job_id, ...state.jobOrder.filter((id) => id !== job.job_id)],
    })),

  setJobs: (jobs) =>
    set((state) => {
      // The list interface may be slower than SSE, so keep the latest version of the locally updated version (press updated_at to get the latest).
      const merged = { ...state.jobs }
      for (const job of jobs) {
        const known = merged[job.job_id]
        if (!known || known.updated_at <= job.updated_at) {
          merged[job.job_id] = job
        }
      }
      const ids = jobs.map((job) => job.job_id)
      const order = [...new Set([...ids, ...state.jobOrder])]
      return { jobs: merged, jobOrder: order }
    }),

  setLayout: (jobId, layout) =>
    set((state) => ({ layouts: { ...state.layouts, [jobId]: layout } })),

  removeJob: (jobId) =>
    set((state) => {
      const jobs = { ...state.jobs }
      delete jobs[jobId]
      const layouts = { ...state.layouts }
      delete layouts[jobId]
      const jobOrder = state.jobOrder.filter((id) => id !== jobId)
      // When the deleted item happens to be the currently selected item, it will be postponed to the next item: otherwise the right panel and reading area will stop at a task that no longer exists.
      const activeJobId = state.activeJobId === jobId ? (jobOrder[0] ?? null) : state.activeJobId
      return { jobs, layouts, jobOrder, activeJobId }
    }),

  selectJob: (jobId) => set({ activeJobId: jobId }),

  bumpArtifactVersion: (jobId) =>
    set((state) => ({
      artifactVersions: { ...state.artifactVersions, [jobId]: (state.artifactVersions[jobId] ?? 0) + 1 },
    })),
}))
