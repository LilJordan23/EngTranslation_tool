/**
 * Column width separator bar: drag it to adjust the width of the left and right columns.
 *
 * Use Pointer Capture instead of hanging mousemove on the window: the event still returns when the pointer throws out the thin gap of a few pixels.
 * Here, dragging will not break even if you drag it fast (the category of "dropping the pointer when dragging, and still following after letting go" in the bug statistics of GUI projects).
 */

import { useRef } from 'react'

interface Props {
  /** When the pointer is dragged to the right, the `left` column becomes wider and the `right` column becomes narrower. */
  side: 'left' | 'right'
  width: number
  min: number
  max: number
  onChange: (width: number) => void
  hidden?: boolean
}

export function ColumnSplitter({ side, width, min, max, onChange, hidden = false }: Props) {
  const origin = useRef<{ x: number; width: number } | null>(null)

  const clamp = (value: number) => Math.min(max, Math.max(min, Math.round(value)))

  return (
    <div
      className={`splitter splitter-${side}`}
      hidden={hidden}
      role="separator"
      aria-orientation="vertical"
      onPointerDown={(event) => {
        event.currentTarget.setPointerCapture(event.pointerId)
        origin.current = { x: event.clientX, width }
      }}
      onPointerMove={(event) => {
        if (!origin.current) return
        const delta = event.clientX - origin.current.x
        onChange(clamp(origin.current.width + (side === 'left' ? delta : -delta)))
      }}
      onPointerUp={(event) => {
        origin.current = null
        event.currentTarget.releasePointerCapture(event.pointerId)
      }}
      onPointerCancel={() => {
        origin.current = null
      }}
    />
  )
}
