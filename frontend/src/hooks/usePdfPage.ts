/**
 * Take out the `PDFPageProxy` of "page N".
 *
 * Key detail: The returned page is only given if `state.number === pageNumber`. Otherwise, it will appear instantly when turning the page.
 * The misalignment of "the canvas is still the previous page, and the overlay is already this page" - the overlay is absolutely positioned and stacked on the canvas.
 * Once the two are on different pages, the frame will hang to a completely unrelated position.
 */

import { useEffect, useState } from 'react'
import type { PDFPageProxy } from 'pdfjs-dist/legacy/build/pdf.mjs'

import { errorMessage } from '../api/client'
import { loadPdf } from '../lib/pdf'

interface LoadedPage {
  page: PDFPageProxy
  /** The page number corresponding to this page is used to align with the requested pageNumber. */
  number: number
}

export function usePdfPage(url: string, pageNumber: number) {
  const [loaded, setLoaded] = useState<LoadedPage | null>(null)
  const [pageCount, setPageCount] = useState(0)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setError(null)

    loadPdf(url)
      .then(async (doc) => {
        if (cancelled) return
        setPageCount(doc.numPages)
        const target = Math.min(Math.max(1, pageNumber), doc.numPages)
        const page = await doc.getPage(target)
        if (!cancelled) setLoaded({ page, number: target })
      })
      .catch((cause: unknown) => {
        if (!cancelled) setError(errorMessage(cause))
      })

    return () => {
      cancelled = true
    }
  }, [url, pageNumber])

  return {
    page: loaded && loaded.number === pageNumber ? loaded.page : null,
    pageCount,
    error,
  }
}
