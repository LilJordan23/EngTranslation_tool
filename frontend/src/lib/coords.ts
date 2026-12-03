/**
 * The only entrance to coordinate conversion (plan.md §6.2).
 *
 * Disable handwriting `(pos - offset) / scale`: PDF user space origin is at the lower left, y-axis upward, CSS/viewport pixels
 * The origin is at the upper left, the y-axis is downward, and rotation and userUnit are sandwiched in the middle. Handwritten formulas are bound to be wrong on a rotated page,
 * Therefore, pairwise conversion is always done through `convertToViewportPoint` / `convertToPdfPoint` of PDF.js.
 */

import type { Block } from '../api/types'

/** Structural subset of `PageViewport`: avoids tying components to specific types of a certain pdfjs version, and also facilitates single testing. */
export interface Viewport {
  readonly width: number
  readonly height: number
  readonly scale: number
  convertToViewportPoint(x: number, y: number): number[]
  convertToPdfPoint(x: number, y: number): number[]
}

export interface Rect {
  left: number
  top: number
  width: number
  height: number
}

/**
 * PDF user space bbox `[x0, y0, x1, y1]` (bottom left of origin) → viewport rectangle (top left of origin, unit CSS pixels).
 *
 * Take two diagonal points, convert them separately and then re-take min/max, so that no matter the rotation is 0/90/180/270, you can get
 * Correct axis-aligned bounding box, no need to branch by rotation angle.
 */
export function bboxToRect(bbox: readonly number[], viewport: Viewport): Rect {
  const [bx0, by0, bx1, by1] = bbox
  const left = Math.min(bx0, bx1)
  const right = Math.max(bx0, bx1)
  const bottom = Math.min(by0, by1)
  const top = Math.max(by0, by1)

  const p1 = viewport.convertToViewportPoint(left, bottom)
  const p2 = viewport.convertToViewportPoint(right, top)

  const x0 = Math.min(p1[0], p2[0])
  const x1 = Math.max(p1[0], p2[0])
  const y0 = Math.min(p1[1], p2[1])
  const y1 = Math.max(p1[1], p2[1])

  return { left: x0, top: y0, width: x1 - x0, height: y1 - y0 }
}

/** Viewport coordinates → PDF user space coordinates (both hit testing and "positioning on PDF" go here). */
export function pointToPdf(viewport: Viewport, x: number, y: number): [number, number] {
  const [px, py] = viewport.convertToPdfPoint(x, y)
  return [px, py]
}

/**
 * Hit test: Given a point in the viewport, find which block it falls in.
 *
 * When overlapping, choose the one with the smallest area - the outer large block (whole paragraph/whole column) often surrounds the small block, and the smallest area is used to meet the requirement.
 * The intuition of “choose wherever you click”.
 */
export function hitTestBlock(
  blocks: readonly Block[],
  viewport: Viewport,
  x: number,
  y: number,
): Block | null {
  const [px, py] = pointToPdf(viewport, x, y)
  let best: Block | null = null
  let bestArea = Number.POSITIVE_INFINITY

  for (const block of blocks) {
    const [bx0, by0, bx1, by1] = block.bbox
    const left = Math.min(bx0, bx1)
    const right = Math.max(bx0, bx1)
    const bottom = Math.min(by0, by1)
    const top = Math.max(by0, by1)
    if (px < left || px > right || py < bottom || py > top) continue

    const area = (right - left) * (top - bottom)
    if (area < bestArea) {
      best = block
      bestArea = area
    }
  }
  return best
}

/** Selection rectangle (viewport coordinates, CSS pixels, origin upper left). Left and right/top and bottom may be equal, not a normalized `Rect`. */
export interface MarqueeRect {
  left: number
  top: number
  right: number
  bottom: number
}

/**
 * Frame selection hit: Given a rectangle in the viewport, find all the blocks that intersect with it and return them in the order they are passed in (the reading order in the layout).
 *
 * Different from `hitTestBlock`'s "click where to choose", this is deliberately **loose**: as long as the rectangle overlaps with the block, it counts as a hit.
 * Not required to include proportions. Paragraphs are often a little taller or shorter than the dragged box, and what users want is "just within the range of the previous and next sentences."
 * The overlapping ratio of cards will only cause "the draw is clearly made but it does not come out".
 */
export function blocksInRect(
  blocks: readonly Block[],
  viewport: Viewport,
  rect: MarqueeRect,
): Block[] {
  const hits: Block[] = []
  for (const block of blocks) {
    const box = bboxToRect(block.bbox, viewport)
    if (box.width <= 0 || box.height <= 0) continue
    if (box.left >= rect.right || box.left + box.width <= rect.left) continue
    if (box.top >= rect.bottom || box.top + box.height <= rect.top) continue
    hits.push(block)
  }
  return hits
}

/** The scaling ratio when adapting to the width of the container; the upper limit is consistent with `MAX_SCALE` to prevent low-resolution pages from being blurred. */
export function fitWidthScale(pageWidth: number, availableWidth: number): number {
  if (pageWidth <= 0 || availableWidth <= 0) return 1
  return Math.min(3, availableWidth / pageWidth)
}
