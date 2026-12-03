/**
 * Layout block overlay.
 *
 * Only pointer events (`pointer-events: auto`) are hung on this layer, and the PDF canvas below remains
 * `pointer-events: none` - Separating the interaction layer from the drawing layer is a fixed practice for canvas overlay in bug statistics.md.
 *
 * Two operations coexist: click to select a block (the placement point of details/annotations), left-click and drag a rectangular frame to select several blocks and highlight them on the PDF.
 * During dragging, the selection box is only drawn on this layer of canvas (bug statistics.md A2.1: There must be real-time feedback during dragging), and the result is handed over to the upper layer only when you let go.
 * Do not write any global status halfway.
 *
 * All rectangles are scaled from PDF user space via `bboxToRect`, never handwritten `(x - offset) / scale`.
 */

import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'

import type { Block } from '../api/types'
import { bboxToRect, blocksInRect, hitTestBlock, type MarqueeRect, type Viewport } from '../lib/coords'

/** The pointer needs to move more than this many CSS pixels to be considered a box selection; shaking the hand by one or two pixels should not turn a click into a box selection. */
const DRAG_THRESHOLD = 4

interface Props {
  blocks: readonly Block[]
  viewport: Viewport
  selectedBlockId: string | null
  /** The block number (possibly multiple blocks) hit by the box selection; these blocks are drawn in the same selected color as `selectedBlockId`. */
  selectedBlockIds?: readonly string[]
  visible: boolean
  onSelect: (block: Block | null) => void
  /** Callback the hit block after dragging out the rectangle (in layout order); an empty array means there are no blocks in the box. */
  onSelectRect?: (blocks: Block[], bbox: [number, number, number, number]) => void
}

/** The process state of a drag: starting point + whether it has crossed the threshold (it will no longer return to click after crossing). */
interface DragState {
  startX: number
  startY: number
  moved: boolean
}

const COLOR_SKIP = 'rgba(148, 163, 184, 0.30)'
const COLOR_TRANSLATABLE = 'rgba(59, 130, 246, 0.26)'
const COLOR_SELECTED = 'rgba(249, 115, 22, 0.35)'
const STROKE_SKIP = 'rgba(148, 163, 184, 0.85)'
const STROKE_TRANSLATABLE = 'rgba(37, 99, 235, 0.85)'
const STROKE_SELECTED = 'rgba(234, 88, 12, 1)'

/** Two diagonal points → normalized rectangle (align left, right, top and bottom according to min/max, reverse drag can also be used). */
function marqueeOf(drag: DragState, x: number, y: number): MarqueeRect {
  return {
    left: Math.min(drag.startX, x),
    top: Math.min(drag.startY, y),
    right: Math.max(drag.startX, x),
    bottom: Math.max(drag.startY, y),
  }
}

export function BlockOverlay({
  blocks,
  viewport,
  selectedBlockId,
  selectedBlockIds = [],
  visible,
  onSelect,
  onSelectRect,
}: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const dragRef = useRef<DragState | null>(null)
  const [marquee, setMarquee] = useState<MarqueeRect | null>(null)

  // The blocks hit by the box selection will light up during the dragging process: first see "which blocks have been drawn", and then let go, to avoid not knowing whether you made a mistake.
  // Use useMemo instead of calculating a new Set directly: Set is a new object every time it is rendered, and adding effect dependency will cause the effect to be redrawn.
  // Rerun every frame (contrary to its original intention of "only drawing when the input changes").
  const framedIds = useMemo(() => {
    const ids = new Set<string>(selectedBlockIds)
    if (marquee) {
      for (const block of blocksInRect(blocks, viewport, marquee)) ids.add(block.block_id)
    }
    return ids
  }, [blocks, viewport, selectedBlockIds, marquee])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const context = canvas.getContext('2d')
    if (!context) return

    const dpr = window.devicePixelRatio || 1
    // Same caliber as PdfCanvas: the bitmap size is rounded and then the CSS size is deduced to ensure `device pixels / CSS pixels === dpr`
    // Strictly established to avoid the overlay falling on half a pixel and the misalignment of the selection frame and the text.
    canvas.width = Math.max(1, Math.round(viewport.width * dpr))
    canvas.height = Math.max(1, Math.round(viewport.height * dpr))
    canvas.style.width = `${canvas.width / dpr}px`
    canvas.style.height = `${canvas.height / dpr}px`

    context.setTransform(dpr, 0, 0, dpr, 0, 0)
    context.clearRect(0, 0, viewport.width, viewport.height)
    // Normally, no frame is drawn (the blue frame will cover the text), but the selected block must be drawn: if you cannot see a frame when clicking in from the quality inspection question list,
    // "Jump page highlighting" means it didn't happen. A layer of overlay is hung on each side, using the same selectedBlockId, so the original text is the same as
    // The translation will light up at the same time; the blocks selected by the frame must also be drawn in the same way.
    if (!visible && !selectedBlockId && framedIds.size === 0 && !marquee) return

    for (const block of blocks) {
      const rect = bboxToRect(block.bbox, viewport)
      if (rect.width <= 0 || rect.height <= 0) continue
      const selected = block.block_id === selectedBlockId || framedIds.has(block.block_id)
      if (!selected && !visible) continue
      context.fillStyle = selected
        ? COLOR_SELECTED
        : block.skip_translate
          ? COLOR_SKIP
          : COLOR_TRANSLATABLE
      context.strokeStyle = selected
        ? STROKE_SELECTED
        : block.skip_translate
          ? STROKE_SKIP
          : STROKE_TRANSLATABLE
      context.lineWidth = selected ? 2 : 1
      context.fillRect(rect.left, rect.top, rect.width, rect.height)
      context.strokeRect(rect.left + 0.5, rect.top + 0.5, rect.width - 1, rect.height - 1)
    }

    if (marquee) {
      const width = Math.max(1, marquee.right - marquee.left)
      const height = Math.max(1, marquee.bottom - marquee.top)
      context.fillStyle = 'rgba(37, 99, 235, 0.12)'
      context.strokeStyle = STROKE_TRANSLATABLE
      context.lineWidth = 1
      context.setLineDash([5, 3])
      context.fillRect(marquee.left, marquee.top, width, height)
      context.strokeRect(marquee.left + 0.5, marquee.top + 0.5, width - 1, height - 1)
      // Reset: If the block frame is redrawn in the next frame with a dotted line, the block frame will become dotted.
      context.setLineDash([])
    }
  }, [blocks, viewport, selectedBlockId, selectedBlockIds, visible, marquee, framedIds])

  /**
   * DOM event coordinates → canvas viewport coordinates.
   *
   * CSS pixel → Canvas CSS pixel ratio is normalized, and external scaling/transform can also be supported by it.
   */
  function toViewportPoint(event: ReactPointerEvent<HTMLCanvasElement>): [number, number] | null {
    const canvas = canvasRef.current
    if (!canvas) return null
    const bounds = canvas.getBoundingClientRect()
    if (bounds.width === 0 || bounds.height === 0) return null
    return [
      (event.clientX - bounds.left) * (viewport.width / bounds.width),
      (event.clientY - bounds.top) * (viewport.height / bounds.height),
    ]
  }

  const handlePointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    // Only the left click is recognized: the right click is reserved for the browser menu, the middle click is for automatic scrolling, and it should not become a frame selection.
    if (event.button !== 0) return
    const point = toViewportPoint(event)
    if (!point) return
    dragRef.current = { startX: point[0], startY: point[1], moved: false }
    //Capture the pointer: Dragging outside the canvas (such as dragging to the right column) must still receive move/up, otherwise the selection box will be stuck on the screen and will not disappear.
    event.currentTarget.setPointerCapture(event.pointerId)
  }

  const handlePointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current
    if (!drag) return
    const point = toViewportPoint(event)
    if (!point) return
    if (!drag.moved) {
      const far =
        Math.abs(point[0] - drag.startX) >= DRAG_THRESHOLD ||
        Math.abs(point[1] - drag.startY) >= DRAG_THRESHOLD
      if (!far) return
      drag.moved = true
    }
    setMarquee(marqueeOf(drag, point[0], point[1]))
  }

  const handlePointerUp = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    const drag = dragRef.current
    dragRef.current = null
    setMarquee(null)
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId)
    }
    if (!drag) return
    const point = toViewportPoint(event)
    if (!point) return
    if (drag.moved) {
      const rect = marqueeOf(drag, point[0], point[1])
      const a = viewport.convertToPdfPoint(Math.max(0, rect.left), Math.max(0, rect.top))
      const b = viewport.convertToPdfPoint(Math.min(viewport.width, rect.right), Math.min(viewport.height, rect.bottom))
      onSelectRect?.(blocksInRect(blocks, viewport, rect), [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])])
      return
    }
    onSelect(hitTestBlock(blocks, viewport, point[0], point[1]))
  }

  // When the pointer is snatched away by the system (touch gesture, drag out of the window and then release), only the status is cleared: it is not submitted, nor is it treated as a click.
  const handlePointerCancel = () => {
    dragRef.current = null
    setMarquee(null)
  }

  return (
    <canvas
      className="pdf-overlay"
      ref={canvasRef}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerCancel={handlePointerCancel}
    />
  )
}
