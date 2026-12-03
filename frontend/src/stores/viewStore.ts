import { create } from 'zustand'

export type ViewMode = 'dual' | 'source' | 'target'

export const MIN_SCALE = 0.4
export const MAX_SCALE = 3

function clampScale(value: number): number {
  return Math.min(MAX_SCALE, Math.max(MIN_SCALE, Math.round(value * 100) / 100))
}

/**
 * View state: Pure UI state (page number, zoom, selected block) that has nothing to do with document content.
 *
 * A separate store to avoid triggering document state subscriber re-rendering when dragging/scrolling (plan.md §6.2 C1.2/C2.1).
 */
interface ViewState {
  mode: ViewMode
  page: number
  pageCount: number
  /** When fitWidth is true, this value is ignored and the value is adapted according to the width of the container. */
  scale: number
  fitWidth: boolean
  showOverlay: boolean
  selectedBlockId: string | null
  /**
   * Block number hit by frame selection (drag a rectangle on the page), in layout order; an empty array means "no frame selection".
   *
   * Separate from `selectedBlockId`: single block selection determines "which block of details/annotations are attached", and box selection is responsible for highlighting on the PDF at the same time
   *Multiple blocks. Both can exist at the same time (5 blocks are framed, then click on one to see the details, the highlight should not be cleared).
   */
  selectedBlockIds: string[]

  setMode: (mode: ViewMode) => void
  setPage: (page: number) => void
  setPageCount: (count: number) => void
  setScale: (scale: number) => void
  zoomBy: (delta: number) => void
  setFitWidth: (fit: boolean) => void
  toggleOverlay: () => void
  selectBlock: (blockId: string | null) => void
  setSelection: (blockIds: string[]) => void
  /**
   * Locate a certain block: the page number and selected block are written in one go.
   *
   * Cannot be written as `setPage(p)` + `selectBlock(id)` called twice - "Clear after turning the page" in `PdfPageViewer`
   * The effect of "not selected block on this page" will erase the newly selected block in the middle rendering, which will appear as "no response when clicking on the question".
   * `page` is the UI caliber (starting from 1).
   */
  focusBlock: (page: number, blockId: string) => void
  /** Reset the view when switching tasks to avoid inheriting the zoom and page numbers of the previous document. */
  reset: () => void
}

export const useViewStore = create<ViewState>()((set) => ({
  mode: 'dual',
  page: 1,
  pageCount: 1,
  scale: 1.25,
  fitWidth: true,
  // The layout frame is not drawn by default: the blue frame will cover the original text and is not used for normal reading; you need to check the block division and check it in the toolbar.
  showOverlay: false,
  selectedBlockId: null,
  selectedBlockIds: [],

  setMode: (mode) => set({ mode }),
  setPage: (page) => set({ page: Math.max(1, page) }),
  setPageCount: (count) =>
    set((state) => {
      const pageCount = Math.max(1, count)
      return pageCount === state.pageCount
        ? state
        : { pageCount, page: Math.min(state.page, pageCount) }
    }),
  setScale: (scale) => set({ scale: clampScale(scale), fitWidth: false }),
  zoomBy: (delta) => set((state) => ({ scale: clampScale(state.scale + delta), fitWidth: false })),
  setFitWidth: (fitWidth) => set({ fitWidth }),
  toggleOverlay: () => set((state) => ({ showOverlay: !state.showOverlay })),
  selectBlock: (selectedBlockId) => set({ selectedBlockId }),
  setSelection: (selectedBlockIds) => set({ selectedBlockIds }),
  focusBlock: (page, selectedBlockId) => set({ page: Math.max(1, page), selectedBlockId }),
  reset: () =>
    set({
      page: 1,
      pageCount: 1,
      scale: 1.25,
      fitWidth: true,
      selectedBlockId: null,
      selectedBlockIds: [],
    }),
}))
