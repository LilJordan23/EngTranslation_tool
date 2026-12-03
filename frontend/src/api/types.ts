/**
 * A type aligned verbatim with the backend contract (source: `backend/app/jobs.py::Job.to_dict`,
 * `backend/app/pdf_engine.py::layout_to_dict`, `backend/app/pipeline.py::PipelineStats.as_dict`).
 *
 * These three points must be synchronized when changing any field, otherwise the pitfall of "type safety ≠ runtime safety" will reappear immediately.
 */

export type JobStatus =
  | 'queued'
  | 'running'
  | 'done'
  | 'done_with_warnings'
  | 'failed'
  | 'cancelled'

export type JobStage =
  | 'queued'
  | 'extracting'
  | 'translating'
  | 'rewriting'
  | 'done'
  | 'failed'
  | 'cancelled'

/**
 * The error code of task failure, aligned verbatim with `backend/app/jobs.py::ERROR_CATALOG`; an empty string indicates no error.
 *
 * Only look at this code for branch judgment, do not match `error` Prose: `error` is a description for people to see (with page number and model)
 * The original text returned), the wording may be changed at any time, using it as a judgment is equivalent to turning the UI copy into an interface.
 */
export type JobErrorCode =
  | ''
  | 'api_key_missing'
  | 'api_rejected'
  | 'api_rate_limited'
  | 'api_unavailable'
  | 'context_overflow'
  | 'ocr_required'
  | 'degradation_required'
  | 'cancelled_by_user'
  | 'interrupted'
  | 'interrupted_unresumable'
  | 'shutdown'
  | 'internal'

export const TERMINAL_STATUSES: readonly JobStatus[] = [
  'done',
  'done_with_warnings',
  'failed',
  'cancelled',
]

export function isTerminal(status: JobStatus | undefined): boolean {
  return status !== undefined && TERMINAL_STATUSES.includes(status)
}

/** The product has been generated and can be downloaded: the independent quality inspection will not detain the product even if an alarm is found. */
export const SUCCESS_STATUSES: readonly JobStatus[] = ['done', 'done_with_warnings']

export function isSuccess(status: JobStatus | undefined): boolean {
  return status !== undefined && SUCCESS_STATUSES.includes(status)
}

/** `layout.stats` (`pdf_engine` extraction phase statistics). `skipped` is skip reason → number of blocks. */
export interface ExtractStats {
  blocks: number
  translatable: number
  skipped: Record<string, number>
  registry: Record<string, number>
  /** Pages with large images but almost no text layer (base 0), these pages require OCR to translate. */
  ocr_required_pages?: number[]
  /** The page that was actually filled by OCR (0 base). Works with `ocr_required_pages` to determine `tier`. */
  ocr_pages?: number[]
  /** Low confidence or too small OCR recognition frame, the original image is retained and can be positioned for inspection. */
  ocr_uncertain_blocks?: string[]
  /** Extraction quality level (`text` / `ocr` / `partial`); the old cache lacks this key. */
  tier?: string
}

/** `PipelineStats.as_dict()` (translation phase statistics, requests/tokens are all 0 when executing full cache hit for the second time). */
export interface TranslationStats {
  blocks: number
  translatable: number
  unique_texts: number
  cache_hits: number
  cache_misses: number
  requests: number
  retries: number
  throttled: number
  recovered_by_split: number
  failed: number
  /** The number of terms hit in this round of deduplication text (always 0 when the term list is empty). */
  glossary_terms: number
  /** The term glossary fingerprint that is effective in this round; the empty list is `""`. Changing the glossary means changing the key, and the old translation will not be reused. */
  glossary_fingerprint: string
  prompt_tokens: number
  completion_tokens: number
  tokens_consumed: number
  concurrency_limit: number
  cost_estimate: number
  elapsed_seconds: number
  all_from_cache: boolean
}

/** Backfill phase statistics, `kept_missing_glyph / overflow / untranslated` is a block_id list. */
export interface RewriteStats {
  font: string
  font_source: string
  /** Prompt when automatic mode returns to built-in fonts; clear default failure will directly abort the task. */
  font_warnings: string[]
  written: number
  kept_missing_glyph: string[]
  overflow: string[]
  untranslated: string[]
  /** The inline formula cannot be arranged around, and the original text is retained as a whole block; old tasks do not have this key, press `[]` in the schema to find out. */
  formula_layout_failed: string[]
  order_blocked: string[]
  /** The OCR blocks of the scanned page cannot be arranged/the font size is too small, so the original image is retained; the translation is still in the translation PDF. */
  ocr_layout_failed?: string[]
}

/**
 * Independent quality inspection (`qa.py::QualityReport.as_dict()`) results.
 *
 * The denominator of each `*_ratio` is defined by the backend (untranslated blocks denominator = number of translatable blocks, rest = number of actually written blocks),
 * The frontend is only responsible for display, do not convert by yourself. `non_target_drift` is `null` indicating that this item cannot be measured
 * (The source file cannot be read), not "no problem".
 */
export interface QualityStats {
  source_pages: number
  output_pages: number
  page_count_match: boolean
  translatable: number
  written: number
  untranslated: string[]
  untranslated_ratio: number
  overflow: string[]
  overflow_ratio: number
  missing_glyph: string[]
  min_size_hits: string[]
  min_size_ratio: number
  /** Output a block whose font size is less than 75% of the original block font size; it is found that the layout is compressed earlier than "shrink to minimum font size". */
  font_shrink_hits: string[]
  font_shrink_ratio: number
  /** The formula wraparound fails and the entire block retains the original text; denominator = number of translatable blocks. */
  formula_layout_failed: string[]
  formula_layout_failed_ratio: number
  /**
   * The glyphs in the inline formula reserved area are not left intact in the product (the formula is covered or removed by the translation).
   *
   * `formula_layout_failed` only covers the deliberate safety fallback of "cannot be arranged, keep the original text in its entirety"; the formula is covered
   * The list was empty at that time, and we could only rely on this independent evidence.
   */
  math_zone_drift: string[]
  residual_english: string[]
  residual_english_ratio: number
  placeholder_mismatch: string[]
  placeholder_ok_ratio: number
  /**
   * Three-segment number verification (source → model translation / translation → product / value in, unit loss), the value is the hit block ID.
   * The backend `qa.QualityReport.as_dict()` has been sending these three keys. Previously, the front-end contract was not declared and was stripped off by Zod.
   */
  numbers_rewrite_lost: string[]
  numbers_output_lost: string[]
  numbers_units_lost: string[]
  /** Page without any text after backfill (0 base). */
  blank_pages: number[]
  /** Pages with text but no blocks in the translatable set (0 base): if the failure number is 0, the entire page will still retain the original text. */
  untranslated_pages: number[]
  non_target_drift: number | null
  /**
   * The "same-coordinate word center" drift in the non-target area: when the entire line is squeezed out and misaligned up and down, the word frequency can be exactly the same, so this item can be seen.
   * The same as `non_target_drift` is null, which means the source file cannot be read (cannot be tested), which is not "no problem".
   */
  position_drift: number | null
  file_growth: number
  /**
   * Terminology compliance: The number of terms in the agreed translation should be used (terms hit in the source × blocks actually written into the product).
   *
   * Previously, there was only "how many items injected" in the extraction statistics. The number of injections is not equal to the number of compliances - the model can receive the glossary but still press
   * Written in my own translation. This term is calculated independently on a block basis.
   */
  glossary_terms_expected: number
  /** Details that are not written according to the agreed translation method are in the form of `b4:3 Monte Carlo→Monte Carlo`. */
  glossary_violations: string[]
  /**
   * Term Compliance Rate (`1 - Violation/Should Use`). When the number of terms that should be used is 0 (no glossary is matched, or none of them are hit), it is always
   * 1.0 - There is no agreement to break, which is not the same thing as "checked 0 items".
   */
  glossary_compliance: number
  /** Chinese alarm, the proportion and threshold are included in the copy; if it is not empty, the task status is `done_with_warnings`. */
  warnings: string[]
}

export interface JobStats {
  extract?: ExtractStats
  translate?: TranslationStats
  rewrite?: RewriteStats
  quality?: QualityStats
  /** block_id → Reason for abandonment (retain the original text after placeholder retry and sentence splitting fail). */
  failures?: Record<string, string>
  /** Whether to read back `extracted/*.json` directly in this round (breakpoint continuation is true, saving a page analysis). */
  reused_layout?: boolean
  stage_seconds?: Record<string, number>
  /**
   * block_id → human decision (`keep` / `ignore`).
   *
   * An empty object means "no one has manually intervened in this version of the product"; after `retranslate` is successful, the key of the block will be cleared by the backend.
   * The semantic is "let the quality inspection re-judge based on the new translation". The problem blocks in the list are converged accordingly, and reminders will not be repeated.
   */
  block_decisions?: Record<string, string>
}

export interface Job {
  job_id: string
  filename: string
  /** Absolute path on the server side. The frontend is only used for display and troubleshooting. Do not participate in splicing URLs. */
  source_path: string
  output_path: string
  status: JobStatus
  stage: JobStage
  progress: number
  total: number
  /** The percentage calculated by the backend (when total is 0, the final state is 100), the frontend does not need to calculate it by itself. */
  percent: number
  stats: JobStats
  error: string
  /** The error code of the failure reason (see `JobErrorCode`); an empty string indicates no error. */
  error_code: JobErrorCode
  /** Whether the user has been authorized at the degradation decision point (see `degradation_required`): set when clicking "Continue". */
  allow_degraded: boolean
  cancel_requested: boolean
  /** Which stage to stop before interrupting (only failed/cancelled has a value). */
  failed_stage: string
  /** The backend determines that "there is something to continue running", and the frontend decides whether to display "continue" accordingly. */
  resumable: boolean
  /** Derived from `error_code`: Does it make sense to try the same request again. */
  retryable: boolean
  /** Derived from `error_code`: what the user should do next can be displayed directly. */
  user_action: string
  created_at: string
  updated_at: string
}

/** Single block layout. `bbox` is the PDF user space coordinate `[x0, y0, x1, y1]`, with the origin at the lower left. */
export interface Block {
  block_id: string
  page: number
  index: number
  bbox: [number, number, number, number]
  raw_text: string
  /** The formula/reference has been replaced with the text of `[MATH_n]` / `[REF_n]`, which is the one sent to the model. */
  masked_text: string
  font_size: number
  color: number
  align: string
  kind: string
  line_count: number
  skip_translate: boolean
  skip_reason: string
}

/**
 * `page` starts from 0; +1 when UI is shown.
 *
 * `width/height` is the **unrotated** page size, in the same frame as `blocks[].bbox`; the `/Rotate` of the page itself
 * Place it separately in `rotation`, and it will be processed by the viewport of PDF.js. The frontend does not need to manually rotate the coordinates.
 */
export interface PageLayout {
  page: number
  width: number
  height: number
  blocks: Block[]
  /** 0 / 90 / 180 / 270。 */
  rotation: number
  /** This page has only images, no text layer available, and requires OCR. */
  ocr_required: boolean
}

export interface DocumentLayout {
  doc_id: string
  pdf_path: string
  page_count: number
  pages: PageLayout[]
  /** Placeholder → original text (formula, quote). */
  placeholders: Record<string, string>
  stats: ExtractStats
  /** Always `"pdf"`: all bboxes are in PDF user space. */
  coordinate_space: string
}

/**
 * `GET /api/jobs/{id}/translations`: The current translation of each block, the key is the block number `<page>:<block order>` (both 0-based).
 *
 * Take it separately from `/layout`: the layout will not change after being drawn once, but the translation will be written incrementally block by block as the task progresses. Together they will make the frontend
 * Every time I get a new batch of translations, I have to redo the entire page.
 *
 * **Missing keys are not errors**: Blocks such as chart formulas that were originally not translated, have not yet had their turn, or were skipped due to failure have no keys. The interface is marked by blocks.
 * "Not yet translated." When the entire file does not exist, the backend returns 409 (the task has not yet been translated to this step), and it is not an empty dictionary.
 */
export interface Translations {
  job_id: string
  translations: Record<string, string>
  layout_compatibility?: 'matched' | 'mismatch' | 'unknown'
  comparison?: Record<string, ComparisonSegment[]>
}

export interface ComparisonSegment {
  kind: 'text' | 'formula' | 'reference' | 'unresolved'
  text: string
  preview?: string
}

export interface CancelResult {
  cancelled: boolean
  status: JobStatus
}

export interface ResumeResult {
  resumed: boolean
  status: JobStatus
}

/** `DELETE /api/jobs/{id}`: If the product file cleanup fails, it will not be rolled back. If the task line is deleted, it will be deleted. */
export interface DeleteResult {
  deleted: boolean
  job_id: string
}

/**
 * Single block action.
 *
 * `restore` is "undo": clear this decision and make the placed version of the translation valid again (no need to request the model again).
 */
export type BlockAction = 'keep' | 'retranslate' | 'ignore' | 'restore'

/**
 * `POST /api/jobs/{id}/blocks`: the result of a block-level action.
 *
 * If `rewritten` is true, it means that the product has been reordered in its entirety (the backend only has the entire entry). At this time, the frontend must allow PDF.js
 * The translation cache is invalid, otherwise you will still see the old product.
 */
export interface BlockActionResult {
  job_id: string
  block_id: string
  action: BlockAction
  /** The decision after the action; an empty string indicates that the block has no decision (cancelled, or the backend is cleared after retranslation). */
  decision: string
  status: JobStatus
  rewritten: boolean
}

/** Study a turn in the dialogue. There are only two types of `role`: entries pretending to be `system` will be discarded by the backend. */
export interface ChatTurn {
  role: 'user' | 'assistant'
  content: string
}

/**
 * `POST /api/jobs/{id}/chat`: Reply to a study conversation.
 *
 * The dialogue is calculated in real time and does not fall into the database: the history is saved by the interface itself and brought back with each request, so the response only contains the answers of this round.
 */
export interface EvidenceSource {
  block_id: string
  page: number
  text: string
}

export interface ReadingEvidence {
  sources: EvidenceSource[]
  /** The original PDF page number (1 base) actually attached to the model this time. */
  visual_pages: number[]
  material_warnings: string[]
  invalid_citations: number
  calls: number
  prompt_tokens: number
  completion_tokens: number
  cost_estimate: number
}

/** One-sentence summary and paper-level structured summary of AI Reading Workbench. */
export interface ReadingSummary {
  one_line: string
  problem: string
  method: string
  results: string[]
  contributions: string[]
  limitations: string[]
}

/** A paragraph of AI intensive reading: pin the key points back to the paper by chapter, page number and original block number. */
export interface CloseReading {
  section: string
  page: number
  block_ids: string[]
  points: string[]
}

/** Recursive mind map node. `block_id` is empty, indicating that this is a pure organization node and does not provide jumps. */
export interface MindMapNode {
  label: string
  block_id: string
  detail?: string
  children: MindMapNode[]
}

/**
 * `POST /api/jobs/{id}/reading`: Summary, intensive reading and brain mapping of shared model results.
 *
 * The three pieces of content come from the same bounded request carrying the original page image, so the interface is only fetched once; the model usage is still retained when the cache hits
 * The last real value, `cached` separately indicates that no new expenses were incurred this time.
 */
export interface ReadingResult extends ReadingEvidence {
  job_id: string
  model: string
  summary: ReadingSummary
  close_reading: CloseReading[]
  mind_map: MindMapNode
  truncated: boolean
  cached: boolean
}

export interface ChatReply extends ReadingEvidence {
  job_id: string
  model: string
  /** The original page exceeds the single limit or there is indeed a page rendering failure, and the answer may not cover the full text. */
  truncated: boolean
  /**
   * The text anchor page number for this hit (base 1, ascending).
   *
   * Original page images are also reported by `visual_pages`; text anchors are only used for retrieval and block-level references.
   */
  pages: number[]
  /**
   * The model returns the reply unchanged.
   *
   * The stable address of the reference block is written as `[[b4:3]]` (page: block order, both base 0), and when only talking about the whole page, it is written as `[[p3]]`; two kinds of marks
   * All are rendered by the interface into clickable corner jump pages.
   */
  reply: string
}

/** A section in `GET /api/jobs/{id}/outline`. `paragraphs` contains the title block itself. */
export interface OutlineSection {
  /** The block number of the section title block (`pagenumber:block_order`, both 0-based), which is also the `section_id` of all paragraphs in this section. */
  block_id: string
  page: number
  /** Deduced from the chapter number points in the title: `1` → 1, `2.1` → 2, no number → 1, upper limit 3. */
  level: number
  title: string
  paragraphs: number
}

/**
 * Chapter structure. Only the directory is returned and the text is not returned. The text is retrieved by `/search` and `/focus` on demand.
 *
 * The `section_id` of the paragraph before the title is an empty string, not in `sections`, and belongs to the "preface".
 */
export interface Outline {
  job_id: string
  sections: OutlineSection[]
}

/** A BM25 hit. `block_id` is a stable address (`page:block order`, both 0-based), the first half is the 0-based page number, and the frontend will jump to the page accordingly. */
export interface SearchHit {
  block_id: string
  page: number
  kind: string
  /** The title of the chapter to which it belongs; the paragraph before the title is an empty string. */
  section: string
  score: number
  snippet: string
}

/** `GET /api/jobs/{id}/search`. `query` returns the normalized query string (stripped). */
export interface SearchResult {
  job_id: string
  query: string
  hits: SearchHit[]
}

/**
 * Study action: `explain` explains the selected paragraph, `summarize` summarizes the entire section to which the paragraph belongs.
 *
 * The backend only recognizes these two literals, and the frontend should not choose other names.
 */
export type FocusMode = 'explain' | 'summarize'

/**
 * `POST /api/jobs/{id}/focus`: A reply that explains a paragraph or summarizes a section.
 *
 * If `truncated` is true, it means that the text of this section is too long or the original page is missing.
 * The `[[b4:3]]` in the answer is rendered into a clickable block horn by the interface.
 */
export interface FocusReply extends ReadingEvidence {
  job_id: string
  model: string
  mode: FocusMode
  block_id: string
  truncated: boolean
  reply: string
}

/** `glossary.py::Term`. When `case_sensitive` is true, the upper and lower case must be consistent to count as a hit. */
export interface GlossaryTerm {
  source: string
  target: string
  case_sensitive: boolean
  /** The description attached to the prompt word, such as "fixed translation". */
  note: string
}

/** `glossary.py::glossary_payload()`。 */
export interface GlossaryPayload {
  version: number
  /** The empty table is `""`; the fingerprint is entered into the translation cache key, and the frontend can use this to determine "which version is in effect". */
  fingerprint: string
  entries: GlossaryTerm[]
}

/**
 * `main.py::GET/PUT /api/settings`.
 *
 * The backend **never returns the plaintext key**, so there is only a Boolean state here: `api_key_configured` indicates whether it is currently available,
 * `api_key_unreadable` means that the ciphertext is stored in the workspace but cannot be decrypted by this machine (caused by changing the machine/system user).
 * The two should be handled separately - the latter must prompt the user to refill, rather than treating it as unmatched.
 */
export interface ModelSettings {
  dsh_account: boolean
  api_key_configured: boolean
  api_key_unreadable: boolean
  /** Keystores available on this machine: Windows DPAPI / macOS Keychain / None (keys can only be saved in clear text). */
  secret_storage: 'dpapi' | 'keychain' | 'plain'
  chat_model: string
  reasoner_model: string
  cjk_font_preset: string
  latin_font_preset: string
  cjk_font_path: string
  latin_font_path: string
  cjk_font_presets: FontPresetOption[]
  latin_font_presets: FontPresetOption[]
  cjk_font_runtime: FontRuntimeStatus
  latin_font_runtime: FontRuntimeStatus
}

export interface FontPresetOption {
  value: string
  label: string
  available: boolean
  reason: string
  path: string
}

export interface FontRuntimeStatus {
  requested_preset: string
  available: boolean
  name: string
  source: string
  path: string
  warnings: string[]
  error: string
}

export interface ModelInfo {
  id: string
  name: string
  context_window?: number | null
  max_output_tokens?: number | null
  input_modalities?: string[]
}

export interface ModelCatalog {
  /** `api` = official /models; `cache` = cache within 5 minutes; `builtin` = no Key/cover on failure. */
  source: 'api' | 'cache' | 'builtin'
  models: ModelInfo[]
  configured: Record<string, string>
  error?: string
}

/**
 * `main.py::GET /api/health`.
 *
 * In addition to readiness detection, it also has **version self-certification**: which set of extraction rules is used to calculate the product (`algorithm_version`), and the translation is used
 * Which version of the prompt word (`prompt_version`), when was the packaged product built (`build_time`, the source code runs as
 * `null`). "The changes did not take effect" Let's look at these three items first, without comparing file timestamps.
 */
export interface HealthStatus {
  status: string
  model: string
  reasoner_model: string
  dsh_account: boolean
  api_key_configured: boolean
  cache_entries: boolean
  app_version: string
  algorithm_version: string
  prompt_version: string
  frozen: boolean
  build_time: string | null
}

/**
 * Classification of review comments.
 *
 * The backend `jobs.ANNOTATION_TAGS` only recognizes these three literals. The front-end does not need to choose other names (same as `BlockAction`).
 */
export type AnnotationTag = 'note' | 'issue' | 'suggestion'

/**
 * A review annotation (`jobs.Annotation.to_dict()`).
 *
 * `block_id` and study share the same set of stable addresses (`<page>:<block order>`, both are 0-based): once the two sets of coordinates drift, the annotation will be
 * On other blocks, it cannot be seen in the export report.
 */
export interface Annotation {
  annotation_id: string
  job_id: string
  block_id: string
  body: string
  tag: AnnotationTag
  created_at: string
  updated_at: string
}

/** `GET /api/jobs/{id}/annotations`: Sort by the order of blocks in the document, and by writing time within the same block. */
export interface AnnotationList {
  job_id: string
  annotations: Annotation[]
}

/** `DELETE /api/jobs/{id}/annotations/{annotation_id}`: The backend returns 404 when the annotation does not exist. */
export interface AnnotationDeleteResult {
  deleted: boolean
  annotation_id: string
}

/** The format of the annotation report: `markdown` is for people to read, `csv` is for tables. Go to the download address without going through `fetch`. */
export type AnnotationExportFormat = 'markdown' | 'csv'

/** Typesetting of bilingual versions; the backend `reports.BILINGUAL_MODES` only recognizes these two literals. */
export type BilingualMode = 'side' | 'stack'
