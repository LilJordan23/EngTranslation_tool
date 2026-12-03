/**
 * Single page PDF canvas.
 *
 * Responsible for three things (all corresponding to high-frequency pits in bug statistics.md):
 * 1. DPR: `width/height` of canvas is device pixels, `style.width/height` is CSS pixels, both must
 * Separate settings, otherwise the pages will be cluttered on the high-resolution screen;
 * 2. Rendering task cancellation: `page.render()` returns the RenderTask `cancel()` when dependencies change/uninstall,
 * Otherwise, rapid page turning will throw RenderingCancelledException and leave half a frame on the canvas;
 * 3. Container width adaptation: ResizeObserver monitors the scrolling container (not the canvas itself) to avoid "the canvas becomes wider → the container
 * widen → count again" observer infinite loop.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react'

import { usePdfPage } from '../hooks/usePdfPage'
import { fitWidthScale, type Viewport } from '../lib/coords'

interface Props {
  url: string
  pageNumber: number
  fitWidth: boolean
  zoom: number
  onPageCount?: (count: number) => void
  /** The overlay takes the viewport from the rendering prop and ensures that it uses the same transformation as the canvas. */
  children?: (viewport: Viewport) => ReactNode
}

export function PdfCanvas({ url, pageNumber, fitWidth, zoom, onPageCount, children }: Props) {
  const scrollRef = useRef<HTMLDivElement | null>(null)
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const [containerWidth, setContainerWidth] = useState(0)
  const [viewport, setViewport] = useState<Viewport | null>(null)
  //DPR is held by state: drag across monitors/re-render after changing system scaling, otherwise the canvas will stay at the old magnification and become blurry.
  const [dpr, setDpr] = useState(() => window.devicePixelRatio || 1)
  const { page, pageCount, error } = usePdfPage(url, pageNumber)

  //Put the callback into ref: the parent component usually passes the inline function. If it is added to the dependency list, the rendering effect will be rerun every frame.
  const pageCountRef = useRef(onPageCount)
  pageCountRef.current = onPageCount

  useEffect(() => {
    const element = scrollRef.current
    if (!element) return
    setContainerWidth(element.clientWidth)
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width
      if (typeof width === 'number') setContainerWidth(width)
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    if (pageCount > 0) pageCountRef.current?.(pageCount)
  }, [pageCount])

  // Monitor device pixel ratio changes: When dragging to another screen or the system changes the zoom, `devicePixelRatio` changes will not trigger any
  // React updates, the canvas will always be rendered at the old magnification (it looks blurry on a 1x screen). Use matchMedia probe + resize to find out.
  useEffect(() => {
    const media = window.matchMedia(`(resolution: ${dpr}dppx)`)
    const onChange = () => setDpr(window.devicePixelRatio || 1)
    media.addEventListener('change', onChange)
    window.addEventListener('resize', onChange)
    return () => {
      media.removeEventListener('change', onChange)
      window.removeEventListener('resize', onChange)
    }
  }, [dpr])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!page || !canvas) return
    const context = canvas.getContext('2d')
    if (!context) return

    const base = page.getViewport({ scale: 1 })
    const scale =
      fitWidth && containerWidth > 0 ? fitWidthScale(base.width, containerWidth) : zoom
    const next = page.getViewport({ scale })

    //The bitmap size is rounded and then the CSS size is deduced to ensure that `device pixels / CSS pixels === dpr` is strictly true.
    // If `floor(width*dpr)` and `floor(width)` are separated, the ratio of the two under fractional magnification such as 1.25/1.5
    // It will deviate slightly from dpr, and `transform:[dpr,...]` of pdf.js will fall on half a pixel - the source of the entire page being blurry.
    canvas.width = Math.max(1, Math.round(next.width * dpr))
    canvas.height = Math.max(1, Math.round(next.height * dpr))
    canvas.style.width = `${canvas.width / dpr}px`
    canvas.style.height = `${canvas.height / dpr}px`

    setViewport(next)

    const task = page.render({
      canvas,
      canvasContext: context,
      viewport: next,
      transform: dpr === 1 ? undefined : [dpr, 0, 0, dpr, 0, 0],
    })
    task.promise.catch((cause: unknown) => {
      // Canceling is a normal process (page turning/zooming/uninstalling), do not log it as an error.
      if ((cause as { name?: string } | null)?.name === 'RenderingCancelledException') return
      console.error('[pdf] 渲染失败', cause)
    })

    return () => {
      task.cancel()
    }
  }, [page, fitWidth, zoom, containerWidth, dpr])

  return (
    <div className="pdf-scroll" ref={scrollRef}>
      <div className="pdf-center">
        <div
          className="pdf-stage"
          style={
            viewport
              ? { width: `${Math.floor(viewport.width)}px`, height: `${Math.floor(viewport.height)}px` }
              : undefined
          }
        >
          <canvas className="pdf-canvas" ref={canvasRef} />
          {viewport ? children?.(viewport) : null}
        </div>
      </div>
      {error ? <p className="pdf-error">{error}</p> : null}
    </div>
  )
}
