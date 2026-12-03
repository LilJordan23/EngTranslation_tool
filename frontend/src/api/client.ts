/**
 * HTTP client.
 *
 * Three hard constraints (plan.md §6.3, P2-⑪):
 * 1. Only use relative path `/api`, never hardcode `localhost:port`;
 * 2. Each request accepts `AbortSignal`. When switching tasks, the previous request must be canceled to prevent the old response from overwriting the new status;
 * 3. The response body must pass schema verification - `schema` is a **required** parameter, and there is no bypass of "skipping verification and asserting directly".
 * Otherwise `as Job` will swallow the missing fields in the backend into blanks in the UI.
 */

import type { ZodType } from 'zod'

const configuredBase =
  import.meta.env.VITE_API_BASE ??
  (import.meta.env.VITE_PLUGIN_BUILD === '1' ? '/scitrans' : '')

const BASE = `${configuredBase.replace(/\/$/, '')}/api`

export class ApiError extends Error {
  readonly status: number
  readonly detail: unknown

  constructor(message: string, status: number, detail: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

export function apiUrl(path: string): string {
  return `${BASE}${path.startsWith('/') ? path : `/${path}`}`
}

/** The error body of FastAPI is `{"detail": "..."}`; here, a unified commission is drawn for the displayable copy. */
async function toApiError(response: Response): Promise<ApiError> {
  let detail: unknown = null
  try {
    detail = await response.json()
  } catch {
    detail = await response.text().catch(() => '')
  }
  let message = ''
  if (detail && typeof detail === 'object' && 'detail' in detail) {
    const raw = (detail as { detail: unknown }).detail
    message = typeof raw === 'string' ? raw : JSON.stringify(raw)
  } else if (typeof detail === 'string') {
    message = detail
  }
  return new ApiError(message || `HTTP ${response.status} ${response.statusText}`, response.status, detail)
}

export async function request<T>(
  path: string,
  init: RequestInit,
  schema: ZodType<T>,
): Promise<T> {
  const response = await fetch(apiUrl(path), init)
  if (!response.ok) {
    throw await toApiError(response)
  }
  if (response.status === 204) {
    return undefined as T
  }
  const data: unknown = await response.json()
  const parsed = schema.safeParse(data)
  if (!parsed.success) {
    // Schema drift means the frontend and backend disagree. Keep the response body so the mismatch is debuggable.
    const { issues } = parsed.error
    const shown = issues
      .slice(0, 3)
      .map((issue) => `${issue.path.map(String).join('.') || '(根)'}：${issue.message}`)
    throw new ApiError(
      `响应格式与前端契约不符（${path}）：${shown.join('；')}` +
        (issues.length > shown.length ? `（共 ${issues.length} 处）` : ''),
      response.status,
      data,
    )
  }
  return parsed.data
}

/** The cancellation request (AbortError) should not be reported to the user as a business failure. */
export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message
  return String(error)
}
