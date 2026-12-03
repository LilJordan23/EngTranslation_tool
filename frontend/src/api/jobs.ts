import type { ZodType } from 'zod'
import { z } from 'zod'

import { apiUrl, request } from './client'
import {
  AnnotationDeleteResultSchema,
  AnnotationListSchema,
  AnnotationSchema,
  BlockActionResultSchema,
  CancelResultSchema,
  ChatReplySchema,
  DeleteResultSchema,
  DocumentLayoutSchema,
  FocusReplySchema,
  JobSchema,
  OutlineSchema,
  ReadingResultSchema,
  ResumeResultSchema,
  SearchResultSchema,
  TranslationsSchema,
} from './schemas'
import type {
  Annotation,
  AnnotationDeleteResult,
  AnnotationExportFormat,
  AnnotationList,
  AnnotationTag,
  BilingualMode,
  BlockAction,
  BlockActionResult,
  CancelResult,
  ChatReply,
  ChatTurn,
  DeleteResult,
  DocumentLayout,
  FocusMode,
  FocusReply,
  Job,
  Outline,
  ReadingResult,
  ResumeResult,
  SearchResult,
  Translations,
} from './types'

const RawJobListSchema: ZodType<unknown[]> = z.array(z.unknown())

/** Upload the PDF and get the job immediately after success (the backend runs extraction → translation → backfill in the background). */
export function uploadDocument(file: File, signal?: AbortSignal): Promise<Job> {
  const form = new FormData()
  form.append('file', file)
  // Do not set Content-Type manually, leave it to the browser to set the boundary.
  return request('/documents', { method: 'POST', body: form, signal }, JobSchema)
}

/**
 * Validate the task list item by item instead of using the array schema in `request()`.
 *
 * `stats` is a historical snapshot: fields are added over time, so old rows may legitimately lack
 * newer keys. One stale row should not hide the rest of the task list (GUI bugs #36/#38).
 * Skip invalid rows, log the schema error, and keep the valid tasks visible.
 */
export async function listJobs(limit = 50, signal?: AbortSignal): Promise<Job[]> {
  const raw = await request(`/jobs?limit=${limit}`, { signal }, RawJobListSchema)
  const jobs: Job[] = []
  for (const item of raw) {
    const parsed = JobSchema.safeParse(item)
    if (parsed.success) {
      jobs.push(parsed.data)
      continue
    }
    const shown = parsed.error.issues
      .slice(0, 3)
      .map((issue) => `${issue.path.map(String).join('.') || '(根)'}：${issue.message}`)
    console.error(`[jobs] 跳过一条不符合契约的任务记录：${shown.join('；')}`, item)
  }
  return jobs
}

export function getJob(jobId: string, signal?: AbortSignal): Promise<Job> {
  return request(`/jobs/${jobId}`, { signal }, JobSchema)
}

/** The layout is available after extraction. The backend returns 409 while extraction is incomplete. */
export function getLayout(jobId: string, signal?: AbortSignal): Promise<DocumentLayout> {
  return request(`/jobs/${jobId}/layout`, { signal }, DocumentLayoutSchema)
}

/**
 * Get the current translation by block, the key is the block number `<page>:<block sequence>` (both base 0).
 *
 * Kept separate from `getLayout`: the layout is stable after extraction, while translations arrive
 * incrementally as the job advances. Combining them would make each update rebuild the whole layout.
 *
 * Missing keys are valid: formulas, blocks not yet processed, and failed blocks may not have a
 * translation. A 409 means the translation file is not available yet; it does not mean an empty map.
 */
export function getTranslations(jobId: string, signal?: AbortSignal): Promise<Translations> {
  return request(`/jobs/${jobId}/translations`, { signal }, TranslationsSchema)
}

/**
 * Generate or read paper-level AI reading results (summary, intensive reading, brain map).
 *
 * The backend sends bounded evidence to the model and caches the result in the workspace. Reopening
 * the same layout, model, and prompt version uses the cache, so switching tabs does not bill again.
 */
export function getReading(jobId: string, signal?: AbortSignal): Promise<ReadingResult> {
  return request(`/jobs/${jobId}/reading`, { method: 'POST', signal }, ReadingResultSchema)
}

export function formulaPreviewUrl(jobId: string, blockId: string, placeholder: string): string {
  const params = new URLSearchParams({ block_id: blockId, placeholder })
  return apiUrl(`/jobs/${encodeURIComponent(jobId)}/formula-preview?${params}`)
}

export function cancelJob(jobId: string): Promise<CancelResult> {
  return request(`/jobs/${jobId}/cancel`, { method: 'POST' }, CancelResultSchema)
}

/**
 * Resume from the last interrupted stage (reuse the extracted layout JSON and translation cache); if it cannot be continued, the backend will return `resumed: false`.
 *
 * `allowDegraded` is the authorization given by the user at the degradation decision point: the task stopped due to `degradation_required` (several pages
 * When there is neither a text layer nor an OCR layer, click "Continue" to bring it in, which means "you don't need to omit those pages that are missing content."
 */
export function resumeJob(jobId: string, allowDegraded = false): Promise<ResumeResult> {
  return request(
    `/jobs/${jobId}/resume`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ allow_degraded: allowDegraded }),
    },
    ResumeResultSchema,
  )
}

/** Delete tasks and their products (original/translated/layout JSON); running tasks are stopped and then deleted by the backend. */
export function deleteJob(jobId: string): Promise<DeleteResult> {
  return request(`/jobs/${jobId}`, { method: 'DELETE' }, DeleteResultSchema)
}

/**
 * AI study dialogue: The backend reads the text of the page and replies with a stable address mark for this question.
 *
 * `[[b4:3]]` (page: block order, both 0-based) in the reply is the block address, `[[p3]]` is the page number, both are rendered clickable by the interface
 * The corner mark jumps to the page; the block address can only be taken from the text mark fed to the model by the backend, and the model itself will fail.
 *
 * Not in the task life cycle, nor in the library - the history is saved by the interface itself and brought back with the request in each round; if the same task is repeated,
 * Ask the model again.
 */
export function chatWithJob(
  jobId: string,
  question: string,
  history: ChatTurn[],
  signal?: AbortSignal,
): Promise<ChatReply> {
  return request(
    `/jobs/${jobId}/chat`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, history }),
      signal,
    },
    ChatReplySchema,
  )
}

/**
 * Execute "Keep original text / Retranslate / Ignore / Undo" for a single forum block.
 *
 * The block number is in the form of `4:3` (page number: block sequence, both 0-based), with a colon - putting it in the path segment will be decoded/rewritten by the agent, so the request body is used.
 * "Ignore" only records the accounting and does not rearrange the product; the other three actions will rearrange the entire product (the backend only has the entire entry).
 */
export function blockAction(
  jobId: string,
  blockId: string,
  action: BlockAction,
): Promise<BlockActionResult> {
  return request(
    `/jobs/${jobId}/blocks`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ block_id: blockId, action }),
    },
    BlockActionResultSchema,
  )
}

/** Chapter structure (title level). The layout structure is generated after the extraction is completed. If it is not completed, the backend returns 409. */
export function getOutline(jobId: string, signal?: AbortSignal): Promise<Outline> {
  return request(`/jobs/${jobId}/outline`, { signal }, OutlineSchema)
}

/**
 * BM25 full-text search (the backend is calculated on the page block and does not fall into the index).
 *
 * `q` must use `encodeURIComponent` when querying the query string - if Chinese keywords are spelled in directly, they will be truncated/rewritten by the proxy.
 * If the empty query backend returns 422, the caller must block the empty string first.
 */
export function searchParagraphs(
  jobId: string,
  q: string,
  limit = 5,
  signal?: AbortSignal,
): Promise<SearchResult> {
  const query = encodeURIComponent(q)
  return request(`/jobs/${jobId}/search?q=${query}&limit=${limit}`, { signal }, SearchResultSchema)
}

/**
 * Study blocks: `explain` explains this paragraph, `summarize` summarizes this section.
 *
 * The block number goes into the request body (same as `blockAction`, the identity with colon placed in the path segment will be decoded/rewritten by the proxy).
 * The address format is incorrect and 422 is returned. `mode` is illegal and 422 is returned. The address is legal but there is no such block in the layout and 409 is returned;
 * The `[[b4:3]]` in the answer is rendered into a clickable block number by the interface.
 */
export function focusBlock(
  jobId: string,
  blockId: string,
  mode: FocusMode,
  signal?: AbortSignal,
): Promise<FocusReply> {
  return request(
    `/jobs/${jobId}/focus`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ block_id: blockId, mode }),
      signal,
    },
    FocusReplySchema,
  )
}

/** Original PDF (PDF.js eats this address directly and uses Vite proxy). */
export function sourceUrl(jobId: string): string {
  return apiUrl(`/jobs/${jobId}/source`)
}

/**
 * Translation PDF; this address returns 409 when the task is not completed, so the translation bar is only rendered after done.
 *
 * `version` is the product version number: after the entire article is rearranged, the product content has changed but the address has not changed. PDF.js and browser caching will continue.
 * For old files (similar to GUI bug #18), so rearrange with a new version number to change the URL.
 */
export function downloadUrl(jobId: string, version = 0): string {
  return apiUrl(`/jobs/${jobId}/download${version > 0 ? `?v=${version}` : ''}`)
}

/**
 * The review comments for a certain task have been arranged in blocks in the document.
 *
 * The order is determined by the backend (the block number is "page:block order", and `10:2` will be sorted before `9:3` when sorted by string). The frontend does not need to sort it again.
 */
export function listAnnotations(jobId: string, signal?: AbortSignal): Promise<AnnotationList> {
  return request(`/jobs/${jobId}/annotations`, { signal }, AnnotationListSchema)
}

/**
 * Write a comment on a block (`tag` defaults to `note`).
 *
 * The block number goes into the request body (same as `blockAction`: the identity with colon placed in the path segment will be decoded/rewritten by the proxy). Block number format error returns 422,
 * If there is no such block in the layout, 409 will be returned - once the annotation is saved, it is the basis for exporting the report. Pointing to a non-existent block will only make the report unreadable.
 */
export function createAnnotation(
  jobId: string,
  blockId: string,
  body: string,
  tag: AnnotationTag = 'note',
): Promise<Annotation> {
  return request(
    `/jobs/${jobId}/annotations`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ block_id: blockId, body, tag }),
    },
    AnnotationSchema,
  )
}

/**
 * Change the text or category of a comment; the anchor block number cannot be changed (changing a block is equivalent to changing a comment, and rewriting one will make it clearer).
 *
 * Only send the fields that are really specified: `JSON.stringify` will lose `undefined`, which is exactly the same as the backend "body and tag must be given at least
 * "One" verification - when neither is given, the backend returns 422 instead of quietly changing it to empty.
 */
export function updateAnnotation(
  jobId: string,
  annotationId: string,
  patch: { body?: string; tag?: AnnotationTag },
): Promise<Annotation> {
  return request(
    `/jobs/${jobId}/annotations/${annotationId}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    },
    AnnotationSchema,
  )
}

/** Delete a comment. If you delete a comment that does not exist, the backend will return 404, and the frontend will prompt "Deleted" accordingly, instead of treating it as a success. */
export function deleteAnnotation(
  jobId: string,
  annotationId: string,
): Promise<AnnotationDeleteResult> {
  return request(
    `/jobs/${jobId}/annotations/${annotationId}`,
    { method: 'DELETE' },
    AnnotationDeleteResultSchema,
  )
}

/**
 * Download address of the annotation report (Markdown for people to read / CSV for tables).
 *
 * The report is generated on-site and not placed on the disk, so only the address is given and downloaded through the browser instead of `fetch`. The backend remains the same when the layout or translation is missing
 * Submit a report** and state the reasons on the header (only when the extraction is completed, all comments are still with the original text, but there is no translation comparison).
 */
export function annotationsExportUrl(
  jobId: string,
  fmt: AnnotationExportFormat = 'markdown',
): string {
  return apiUrl(`/jobs/${jobId}/annotations/export?fmt=${fmt}`)
}

/**
 * Original text/translated text comparison PDF address (`side` means side by side, `stack` means alternating pages).
 *
 * On-site synthesis, no buffering: the backend returns 409 when the task is not completed, or 404 when the original file or translation is missing, so it is only rendered after `done`
 * Entrance (same as `downloadUrl`); does not downgrade when only one side is left - it is just a copy of the other side.
 */
export function bilingualUrl(jobId: string, mode: BilingualMode = 'side'): string {
  return apiUrl(`/jobs/${jobId}/bilingual?mode=${mode}`)
}
