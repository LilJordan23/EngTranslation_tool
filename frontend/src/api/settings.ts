import { request } from './client'
import { ModelCatalogSchema, ModelSettingsSchema } from './schemas'
import type { ModelCatalog, ModelSettings } from './types'

/**
 * Model access settings (`/api/settings` of `backend/app/api/system.py`).
 *
 * The key is stored in `settings.json` in the workspace. On Windows, it is encrypted with DPAPI and then downloaded to the disk. When writing the ciphertext binding
 * Windows users, so **can't unlock it after changing machines and need to refill it on this machine** - this is a design behavior, not a bug.
 *
 * Writing is merge semantics: omitting a field means "no change". Therefore, do not send `api_key` when only changing the model name.
 * Otherwise, the empty string will clear the existing key.
 */

export function getSettings(signal?: AbortSignal): Promise<ModelSettings> {
  return request('/settings', { signal }, ModelSettingsSchema)
}

/** Official `/models`: The translation model and inference model drop-downs are taken from here to avoid typing in the model name. */
export function getModels(signal?: AbortSignal): Promise<ModelCatalog> {
  return request('/models', { signal }, ModelCatalogSchema)
}

export interface SettingsPatch {
  /** Omitted = do not change the saved key; empty string = clear (return to environment variables after clearing). */
  api_key?: string
  /** Model for translation/dialogue. */
  chat_model?: string
  /** The model used by `/api/llm/reasoning`; defaults to the same as the translation model. */
  reasoner_model?: string
  /** Chinese font default value; path is required for `custom`. */
  cjk_font_preset?: string
  latin_font_preset?: string
  cjk_font_path?: string
  latin_font_path?: string
}

export function putSettings(patch: SettingsPatch, signal?: AbortSignal): Promise<ModelSettings> {
  return request(
    '/settings',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
      signal,
    },
    ModelSettingsSchema,
  )
}
