import { request } from './client'
import { HealthStatusSchema } from './schemas'
import type { HealthStatus } from './types'

/**
 * Exploration + version self-certification (`/api/health` of `backend/app/main.py`).
 *
 * The panel displays three items: "Extraction Rules/Prompt Words/Building Time" in order to answer a question: **Is the modified code implemented?
 * This exe**; open the panel to check the version information.
 */
export function getHealth(signal?: AbortSignal): Promise<HealthStatus> {
  return request('/health', { signal }, HealthStatusSchema)
}
