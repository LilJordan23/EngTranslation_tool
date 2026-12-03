/**
 * Verbatim alignment of the **runtime** schema with `types.ts` (plan.md P2-⑪/process.md s11-2).
 *
 * Why do we need to write it again in addition to the type: `interface` is completely erased after compilation, the original
 * `(await response.json()) as Job` is just an assertion - the backend sends one less field and misspells one key.
 * There is no response during compilation, and bad data will flow all the way to the UI before being rendered as "undefined as blank/progress bar NaN"
 * Exposed in the form of (exactly the same type of pitfall in GUI project bug #18 "The log says success, but the product is actually wrong").
 *
 * The consistency is guaranteed by the compiler: each schema is marked as `z.ZodType<corresponding type>`, so
 * "Schema missing fields" and "types.ts multiple fields" will **directly fail to compile** and will not drift quietly.
 *
 * Validation strategy: The unknown key of the object is **stripped** by Zod by default - new fields in the backend are not considered destructive changes;
 * However, if a required field is missing or the type does not match, `ApiError` will be thrown immediately and the path to the erroneous field will be pointed out.
 */

import type { ZodType } from 'zod'
import { z } from 'zod'

import type {
  Annotation,
  AnnotationDeleteResult,
  AnnotationList,
  AnnotationTag,
  Block,
  BlockAction,
  BlockActionResult,
  CancelResult,
  ChatReply,
  DeleteResult,
  DocumentLayout,
  ExtractStats,
  FocusMode,
  FocusReply,
  GlossaryPayload,
  GlossaryTerm,
  HealthStatus,
  Job,
  JobErrorCode,
  JobStage,
  JobStats,
  JobStatus,
  CloseReading,
  MindMapNode,
  ModelCatalog,
  ModelSettings,
  Outline,
  OutlineSection,
  PageLayout,
  QualityStats,
  ReadingResult,
  ReadingSummary,
  ResumeResult,
  RewriteStats,
  SearchHit,
  SearchResult,
  TranslationStats,
  Translations,
} from './types'

/** Schema of `Record<string, number>`; extracted just to avoid duplication in two places. */
const numberMap: ZodType<Record<string, number>> = z.record(z.string(), z.number())
const stringMap: ZodType<Record<string, string>> = z.record(z.string(), z.string())

export const JobStatusSchema: ZodType<JobStatus> = z.enum([
  'queued',
  'running',
  'done',
  'done_with_warnings',
  'failed',
  'cancelled',
])

export const JobStageSchema: ZodType<JobStage> = z.enum([
  'queued',
  'extracting',
  'translating',
  'rewriting',
  'done',
  'failed',
  'cancelled',
])

export const JobErrorCodeSchema: ZodType<JobErrorCode> = z.enum([
  '',
  'api_key_missing',
  'api_rejected',
  'api_rate_limited',
  'api_unavailable',
  'context_overflow',
  'ocr_required',
  'degradation_required',
  'cancelled_by_user',
  'interrupted',
  'interrupted_unresumable',
  'shutdown',
  'internal',
])

export const ExtractStatsSchema: ZodType<ExtractStats> = z.object({
  blocks: z.number(),
  translatable: z.number(),
  skipped: numberMap,
  registry: numberMap,
  // Appears only when there is an image page. If it is missing, it means "there is no page that requires OCR".
  ocr_required_pages: z.array(z.number()).optional(),
  ocr_pages: z.array(z.number()).optional(),
  tier: z.string().optional(),
  ocr_uncertain_blocks: z.array(z.string()).default([]),
})

export const TranslationStatsSchema: ZodType<TranslationStats> = z.object({
  blocks: z.number(),
  translatable: z.number(),
  unique_texts: z.number(),
  cache_hits: z.number(),
  cache_misses: z.number(),
  requests: z.number(),
  retries: z.number(),
  throttled: z.number(),
  recovered_by_split: z.number(),
  failed: z.number(),
  glossary_terms: z.number(),
  glossary_fingerprint: z.string(),
  prompt_tokens: z.number(),
  completion_tokens: z.number(),
  tokens_consumed: z.number(),
  concurrency_limit: z.number(),
  cost_estimate: z.number(),
  elapsed_seconds: z.number(),
  all_from_cache: z.boolean(),
})

export const RewriteStatsSchema: ZodType<RewriteStats> = z.object({
  font: z.string(),
  font_source: z.string(),
  font_warnings: z.array(z.string()).default([]),
  written: z.number(),
  kept_missing_glyph: z.array(z.string()),
  overflow: z.array(z.string()),
  untranslated: z.array(z.string()),
  formula_layout_failed: z.array(z.string()).default([]),
  order_blocked: z.array(z.string()).default([]),
  ocr_layout_failed: z.array(z.string()).default([]),
})

export const QualityStatsSchema: ZodType<QualityStats> = z.object({
  source_pages: z.number(),
  output_pages: z.number(),
  page_count_match: z.boolean(),
  translatable: z.number(),
  written: z.number(),
  untranslated: z.array(z.string()),
  untranslated_ratio: z.number(),
  overflow: z.array(z.string()),
  overflow_ratio: z.number(),
  missing_glyph: z.array(z.string()),
  min_size_hits: z.array(z.string()),
  min_size_ratio: z.number(),
  font_shrink_hits: z.array(z.string()).default([]),
  font_shrink_ratio: z.number().default(0),
  // Use `.default(...)` in the following two places instead of bare necessity: `stats` is a hard-coded historical snapshot when the task is completed, it only increases but does not decrease.
  // `formula_layout_failed` and `untranslated_pages` are both added indicators later. These two were not included in the previously dropped tasks.
  // key - pressing required validation will cause "an old record" to declare the entire `/api/jobs` list as contract inconsistent (the input side of `.default`
  // It is `T | undefined`, which can still be assigned to `ZodType<T>` in zod v4, and the compile-time field list is still aligned).
  // The semantics are consistent with `quality.get(...) or []` of `tools/acceptance.py`: old records are read as "0".
  formula_layout_failed: z.array(z.string()).default([]),
  formula_layout_failed_ratio: z.number().default(0),
  //Added indicator: font check in the formula reserved area. Tasks dropped earlier do not have this key (same as the `.default` description above).
  math_zone_drift: z.array(z.string()).default([]),
  residual_english: z.array(z.string()),
  residual_english_ratio: z.number(),
  placeholder_mismatch: z.array(z.string()),
  placeholder_ok_ratio: z.number(),
  // The backend has been sending these three keys, but the front-end contract was not declared before and was stripped off by Zod; the reason for using `.default([])` is
  // `stats` is a historical snapshot (same as `untranslated_pages` below): tasks dropped earlier do not have these three keys.
  // Required verification will cause an old record to judge the entire `/api/jobs` as inconsistent with the contract.
  numbers_rewrite_lost: z.array(z.string()).default([]),
  numbers_output_lost: z.array(z.string()).default([]),
  numbers_units_lost: z.array(z.string()).default([]),
  // Page numbers are always based on 0 (same caliber as the block_id prefix); "Page N" in the warnings copy is written to the user based on 1.
  blank_pages: z.array(z.number()),
  //Added indicator: 2026-09-16 Tasks that were previously dropped into the library do not have this key (see the description of `.default` above).
  untranslated_pages: z.array(z.number()).default([]),
  // null means "this item cannot be measured" (the source file cannot be read), not "no problem", so null must be allowed.
  non_target_drift: z.number().nullable(),
  //Added indicator: word center drift at the same coordinate in the non-target area. The old task does not have this key. Press "Unmeasured" to read.
  position_drift: z.number().nullable().default(null),
  file_growth: z.number(),
  //Added indicator: term compliance rate. Tasks dropped earlier do not have these three keys (see the description of `.default` above).
  // The compliance rate is set as 1 instead of 0: the old records have not checked the terminology, and if you press 0 to read it, you will get a bunch of "no compliance".
  glossary_terms_expected: z.number().default(0),
  glossary_violations: z.array(z.string()).default([]),
  glossary_compliance: z.number().default(1),
  warnings: z.array(z.string()),
})

export const JobStatsSchema: ZodType<JobStats> = z.object({
  extract: ExtractStatsSchema.optional(),
  translate: TranslationStatsSchema.optional(),
  rewrite: RewriteStatsSchema.optional(),
  quality: QualityStatsSchema.optional(),
  failures: stringMap.optional(),
  reused_layout: z.boolean().optional(),
  stage_seconds: z.record(z.string(), z.number()).optional(),
  //Added field after this: The task before this change did not have this key, press `undefined` to read (same as `failures`).
  block_decisions: stringMap.optional(),
})

export const JobSchema: ZodType<Job> = z.object({
  job_id: z.string(),
  filename: z.string(),
  source_path: z.string(),
  output_path: z.string(),
  status: JobStatusSchema,
  stage: JobStageSchema,
  progress: z.number(),
  total: z.number(),
  percent: z.number(),
  stats: JobStatsSchema,
  error: z.string(),
  error_code: JobErrorCodeSchema,
  allow_degraded: z.boolean(),
  cancel_requested: z.boolean(),
  failed_stage: z.string(),
  resumable: z.boolean(),
  retryable: z.boolean(),
  user_action: z.string(),
  created_at: z.string(),
  updated_at: z.string(),
})

export const BlockSchema: ZodType<Block> = z.object({
  block_id: z.string(),
  page: z.number(),
  index: z.number(),
  bbox: z.tuple([z.number(), z.number(), z.number(), z.number()]),
  raw_text: z.string(),
  masked_text: z.string(),
  font_size: z.number(),
  color: z.number(),
  align: z.string(),
  kind: z.string(),
  line_count: z.number(),
  skip_translate: z.boolean(),
  skip_reason: z.string(),
})

export const PageLayoutSchema: ZodType<PageLayout> = z.object({
  page: z.number(),
  width: z.number(),
  height: z.number(),
  blocks: z.array(BlockSchema),
  rotation: z.number(),
  ocr_required: z.boolean(),
})

export const DocumentLayoutSchema: ZodType<DocumentLayout> = z.object({
  doc_id: z.string(),
  pdf_path: z.string(),
  page_count: z.number(),
  pages: z.array(PageLayoutSchema),
  placeholders: stringMap,
  stats: ExtractStatsSchema,
  coordinate_space: z.string(),
})

export const TranslationsSchema: ZodType<Translations> = z.object({
  job_id: z.string(),
  translations: stringMap,
  layout_compatibility: z.enum(['matched', 'mismatch', 'unknown']).optional(),
  comparison: z.record(z.string(), z.array(z.object({
    kind: z.enum(['text', 'formula', 'reference', 'unresolved']),
    text: z.string(),
    preview: z.string().optional(),
  }))).optional(),
})

export const CancelResultSchema: ZodType<CancelResult> = z.object({
  cancelled: z.boolean(),
  status: JobStatusSchema,
})

export const ResumeResultSchema: ZodType<ResumeResult> = z.object({
  resumed: z.boolean(),
  status: JobStatusSchema,
})

export const DeleteResultSchema: ZodType<DeleteResult> = z.object({
  deleted: z.boolean(),
  job_id: z.string(),
})

export const BlockActionSchema: ZodType<BlockAction> = z.enum([
  'keep',
  'retranslate',
  'ignore',
  'restore',
])

export const BlockActionResultSchema: ZodType<BlockActionResult> = z.object({
  job_id: z.string(),
  block_id: z.string(),
  action: BlockActionSchema,
  // The empty string is a legal value (no decision), so it can only be `z.string()`, not `BlockActionSchema`.
  decision: z.string(),
  status: JobStatusSchema,
  rewritten: z.boolean(),
})

const EvidenceFields = {
  sources: z.array(z.object({ block_id: z.string(), page: z.number(), text: z.string() })).default([]),
  visual_pages: z.array(z.number()).default([]),
  material_warnings: z.array(z.string()).default([]),
  invalid_citations: z.number().default(0),
  calls: z.number().default(0),
  prompt_tokens: z.number().default(0),
  completion_tokens: z.number().default(0),
  cost_estimate: z.number().default(0),
}

export const ChatReplySchema: ZodType<ChatReply> = z.object({
  job_id: z.string(),
  model: z.string(),
  truncated: z.boolean(),
  pages: z.array(z.number()),
  reply: z.string(),
  ...EvidenceFields,
})

export const ReadingSummarySchema: ZodType<ReadingSummary> = z.object({
  one_line: z.string(),
  problem: z.string(),
  method: z.string(),
  results: z.array(z.string()),
  contributions: z.array(z.string()),
  limitations: z.array(z.string()),
})

export const CloseReadingSchema: ZodType<CloseReading> = z.object({
  section: z.string(),
  page: z.number(),
  block_ids: z.array(z.string()),
  points: z.array(z.string()),
})

export const MindMapNodeSchema: ZodType<MindMapNode> = z.lazy(() =>
  z.object({
    label: z.string(),
    block_id: z.string(),
    detail: z.string().optional().default(''),
    children: z.array(MindMapNodeSchema),
  }),
)

export const ReadingResultSchema: ZodType<ReadingResult> = z.object({
  job_id: z.string(),
  model: z.string(),
  summary: ReadingSummarySchema,
  close_reading: z.array(CloseReadingSchema),
  mind_map: MindMapNodeSchema,
  truncated: z.boolean(),
  cached: z.boolean(),
  ...EvidenceFields,
})

export const OutlineSectionSchema: ZodType<OutlineSection> = z.object({
  block_id: z.string(),
  page: z.number(),
  level: z.number(),
  title: z.string(),
  paragraphs: z.number(),
})

export const OutlineSchema: ZodType<Outline> = z.object({
  job_id: z.string(),
  sections: z.array(OutlineSectionSchema),
})

export const SearchHitSchema: ZodType<SearchHit> = z.object({
  block_id: z.string(),
  page: z.number(),
  kind: z.string(),
  section: z.string(),
  score: z.number(),
  snippet: z.string(),
})

export const SearchResultSchema: ZodType<SearchResult> = z.object({
  job_id: z.string(),
  query: z.string(),
  hits: z.array(SearchHitSchema),
})

export const FocusModeSchema: ZodType<FocusMode> = z.enum(['explain', 'summarize'])

export const FocusReplySchema: ZodType<FocusReply> = z.object({
  job_id: z.string(),
  model: z.string(),
  mode: FocusModeSchema,
  block_id: z.string(),
  truncated: z.boolean(),
  reply: z.string(),
  ...EvidenceFields,
})

export const GlossaryTermSchema: ZodType<GlossaryTerm> = z.object({
  source: z.string(),
  target: z.string(),
  case_sensitive: z.boolean(),
  note: z.string(),
})

export const GlossaryPayloadSchema: ZodType<GlossaryPayload> = z.object({
  version: z.number(),
  fingerprint: z.string(),
  entries: z.array(GlossaryTermSchema),
})

export const ModelSettingsSchema: ZodType<ModelSettings> = z.object({
  dsh_account: z.boolean().default(false),
  api_key_configured: z.boolean(),
  api_key_unreadable: z.boolean(),
  secret_storage: z.enum(['dpapi', 'keychain', 'plain']),
  chat_model: z.string(),
  reasoner_model: z.string(),
  cjk_font_preset: z.string(),
  latin_font_preset: z.string(),
  cjk_font_path: z.string(),
  latin_font_path: z.string(),
  cjk_font_presets: z.array(
    z.object({
      value: z.string(),
      label: z.string(),
      available: z.boolean(),
      reason: z.string(),
      path: z.string(),
    }),
  ),
  latin_font_presets: z.array(
    z.object({
      value: z.string(),
      label: z.string(),
      available: z.boolean(),
      reason: z.string(),
      path: z.string(),
    }),
  ),
  cjk_font_runtime: z.object({
    requested_preset: z.string(),
    available: z.boolean(),
    name: z.string(),
    source: z.string(),
    path: z.string(),
    warnings: z.array(z.string()),
    error: z.string(),
  }),
  latin_font_runtime: z.object({
    requested_preset: z.string(),
    available: z.boolean(),
    name: z.string(),
    source: z.string(),
    path: z.string(),
    warnings: z.array(z.string()),
    error: z.string(),
  }),
})

export const ModelCatalogSchema: ZodType<ModelCatalog> = z.object({
  source: z.enum(['api', 'cache', 'builtin']),
  models: z.array(
    z.object({
      id: z.string(),
      name: z.string(),
      context_window: z.number().nullable().optional(),
      max_output_tokens: z.number().nullable().optional(),
      input_modalities: z.array(z.string()).optional(),
    }),
  ),
  configured: stringMap,
  error: z.string().optional(),
})

export const HealthStatusSchema: ZodType<HealthStatus> = z.object({
  status: z.string(),
  model: z.string(),
  reasoner_model: z.string(),
  dsh_account: z.boolean().default(false),
  api_key_configured: z.boolean(),
  cache_entries: z.boolean(),
  app_version: z.string(),
  algorithm_version: z.string(),
  prompt_version: z.string(),
  frozen: z.boolean(),
  // There is no "build time" when running source code; the backend of older versions does not send this field, and it is treated as unknown by default.
  build_time: z.string().nullable().default(null),
})

export const AnnotationTagSchema: ZodType<AnnotationTag> = z.enum([
  'note',
  'issue',
  'suggestion',
])

export const AnnotationSchema: ZodType<Annotation> = z.object({
  annotation_id: z.string(),
  job_id: z.string(),
  block_id: z.string(),
  body: z.string(),
  // The backend `_clean_annotation_tag` only lets `note / issue / suggestion` fall into the library, so this is an enumeration instead of
  // Naked `z.string()`; If the fourth code does appear, it would rather report an error on the spot than let the category in the report become blank silently.
  tag: AnnotationTagSchema,
  created_at: z.string(),
  updated_at: z.string(),
})

export const AnnotationListSchema: ZodType<AnnotationList> = z.object({
  job_id: z.string(),
  annotations: z.array(AnnotationSchema),
})

export const AnnotationDeleteResultSchema: ZodType<AnnotationDeleteResult> = z.object({
  deleted: z.boolean(),
  annotation_id: z.string(),
})
