/** The Chinese copywriting and color matching of the stage/status are shared by JobList and ProgressPanel to avoid mismatch between the two. */

import type { JobStage, JobStatus } from '../api/types'

export const STATUS_LABEL: Record<JobStatus, string> = {
  queued: '排队中',
  running: '处理中',
  done: '已完成',
  done_with_warnings: '完成（有告警）',
  failed: '失败',
  cancelled: '已取消',
}

export const STAGE_LABEL: Record<JobStage, string> = {
  queued: '排队',
  extracting: '版面抽取',
  translating: '模型翻译',
  rewriting: '回填排版',
  done: '完成',
  failed: '失败',
  cancelled: '已取消',
}

export function statusLabel(status: JobStatus): string {
  return STATUS_LABEL[status] ?? status
}

/** Collect `string`: `job.failed_stage` is the interruption stage returned by the backend, and is not a `JobStage` union member in type. */
export function stageLabel(stage: string): string {
  return STAGE_LABEL[stage as JobStage] ?? stage
}

/**
 * Stable address `4:3` → `P5·#4` on the interface (block number 0 base, display base 1); if it cannot be parsed, it will be displayed as it is.
 *
 * The annotations, comparisons, and search subscripts all show the same set of block numbers. Sooner or later, one of the block numbers will not match up when writing each one - that is "anchor drift"
 * The beginning of this kind of problem (the comment is attached to another block, but it cannot be seen in the report).
 */
export function blockLabel(blockId: string): string {
  const [page, index] = blockId.split(':')
  const pageNumber = Number(page)
  const blockIndex = Number(index)
  if (!Number.isFinite(pageNumber) || !Number.isFinite(blockIndex)) return blockId
  return `P${pageNumber + 1}·#${blockIndex + 1}`
}
