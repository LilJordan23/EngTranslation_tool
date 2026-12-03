/**
 * PDF.js loading layer.
 *
 * Three things that must be done correctly (worker/canvas issues in bug statistics.md):
 * 1. The worker uses Vite’s `?url` resource without CDN, otherwise the offline intranet environment will directly display a blank screen;
 * 2. **Must be built with `legacy/`**: `build/pdf.mjs` unconditionally calls `Map.prototype.getOrInsertComputed`,
 * This API is Baseline 2026 (Chrome/Edge 145+), Chrome ≤144 will throw when rendering
 * `TypeError: this[#t].getOrInsertComputed is not a function` directly white screen;
 * The legacy build has the corresponding polyfill for core-js built-in, at the cost of a larger size;
 * 3. The `PDFDocumentLoadingTask` is cached instead of the document object - it can only be released through the task
 * `destroy()` recycles worker-side resources, otherwise the memory will increase along the way when switching tasks.
 */

import {
  GlobalWorkerOptions,
  getDocument,
  type PDFDocumentLoadingTask,
  type PDFDocumentProxy,
} from 'pdfjs-dist/legacy/build/pdf.mjs'
import workerSrc from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'

GlobalWorkerOptions.workerSrc = workerSrc

const cache = new Map<string, PDFDocumentLoadingTask>()

/** The original text and the translated text are two different URLs, so there are naturally two PDF.js documents for the same task without interfering with each other. */
export function loadPdf(url: string): Promise<PDFDocumentProxy> {
  const hit = cache.get(url)
  if (hit) return hit.promise

  const task = getDocument({ url })
  cache.set(url, task)
  // Don't leave a "poison cache" if loading fails, otherwise you will always get the same rejected promise when you try again.
  task.promise.catch(() => cache.delete(url))
  return task.promise
}

export async function releasePdf(url: string): Promise<void> {
  const task = cache.get(url)
  if (!task) return
  cache.delete(url)
  try {
    await task.destroy()
  } catch {
    // Destroyed or never loaded successfully, no processing required.
  }
}
