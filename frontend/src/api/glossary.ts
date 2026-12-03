import { request } from './client'
import { GlossaryPayloadSchema } from './schemas'
import type { GlossaryPayload, GlossaryTerm } from './types'

/**
 * Glossary reading and writing (`/api/glossary` of `backend/app/main.py`).
 *
 * Writing covers the entire table: the backend will discard empty entries and deduplicate them according to the original text, but will not retain unsent entries for you.
 * Therefore, the frontend must send the complete form, not just the changed row.
 */

export function getGlossary(signal?: AbortSignal): Promise<GlossaryPayload> {
  return request('/glossary', { signal }, GlossaryPayloadSchema)
}

export function putGlossary(
  entries: GlossaryTerm[],
  signal?: AbortSignal,
): Promise<GlossaryPayload> {
  return request(
    '/glossary',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries }),
      signal,
    },
    GlossaryPayloadSchema,
  )
}
