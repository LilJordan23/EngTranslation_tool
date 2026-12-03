/**
 * Central reading area: toolbar + original/translated double columns.
 *
 * Double columns are two independent PDF.js documents (original text goes to `/source`, translation goes to `/download`), one for each
 * PdfCanvas - they each hold viewport internally, and coordinate conversion does not interfere with each other.
 *
 * Draw on both sides of the overlay, which is the implementation of "double column highlighting". The bbox of the block belongs to the user space of the original document, and the translation product is
 * Rewrite the original document in place and then save it (`pdf_engine` directly calls `save()` on the same `doc`), the page size is the same as
 * No change in rotation, so the same bbox falls to the same position on the translation page under the same viewport zoom. If you only draw the original text side,
 * Skipping from the quality inspection question, you can only see "what's wrong with the original text" but not "what happened in the translated text". Half of the closed loop is missing.
 */

import { useEffect } from 'react'
import { useShallow } from 'zustand/react/shallow'

import { downloadUrl, sourceUrl } from '../api/jobs'
import { isSuccess, type Block, type DocumentLayout, type Job } from '../api/types'
import { releasePdf } from '../lib/pdf'
import { useDocumentStore } from '../stores/documentStore'
import { MAX_SCALE, MIN_SCALE, useViewStore } from '../stores/viewStore'
import { BlockOverlay } from './BlockOverlay'
import { PdfCanvas } from './PdfCanvas'

interface Props {
  job: Job
  layout: DocumentLayout | null
}

export function PdfPageViewer({ job, layout }: Props) {
  const { mode, page, pageCount, scale, fitWidth, showOverlay, selectedBlockId, selectedBlockIds } =
    useViewStore(
      useShallow((state) => ({
        mode: state.mode,
        page: state.page,
        pageCount: state.pageCount,
        scale: state.scale,
        fitWidth: state.fitWidth,
        showOverlay: state.showOverlay,
        selectedBlockId: state.selectedBlockId,
        selectedBlockIds: state.selectedBlockIds,
      })),
    )
  const setMode = useViewStore((state) => state.setMode)
  const setPage = useViewStore((state) => state.setPage)
  const setPageCount = useViewStore((state) => state.setPageCount)
  const zoomBy = useViewStore((state) => state.zoomBy)
  const setFitWidth = useViewStore((state) => state.setFitWidth)
  const toggleOverlay = useViewStore((state) => state.toggleOverlay)
  const selectBlock = useViewStore((state) => state.selectBlock)
  const setSelection = useViewStore((state) => state.setSelection)
  // After the entire article is rearranged, the version number is +1, and the translation URL changes accordingly - this is the only way for PDF.js to discard the old product and pull a new one.
  const artifactVersion = useDocumentStore((state) => state.artifactVersions[job.job_id] ?? 0)

  // Release the previous original document when switching tasks, otherwise the memory on the worker side will increase all the way.
  useEffect(() => {
    const jobId = job.job_id
    return () => {
      void releasePdf(sourceUrl(jobId))
    }
  }, [job.job_id])

  // The translation is released separately: the URL is changed as soon as the version number changes. No one will refer to the old version anymore. If it is kept, it will be a pure leak.
  // Cannot be put into the same effect as the original text - then every time it is rearranged, the original document will be destroyed, but the original URL will not change.
  // It will not be reloaded and the original text column will be blank.
  useEffect(() => {
    const url = downloadUrl(job.job_id, artifactVersion)
    return () => {
      void releasePdf(url)
    }
  }, [job.job_id, artifactVersion])

  // page is 0-based, UI starts from 1.
  const pageLayout = layout?.pages.find((item) => item.page === page - 1) ?? null
  const blocks: readonly Block[] = pageLayout?.blocks ?? []
  const translated = isSuccess(job.status)

  // After turning the page, the originally selected block is no longer on the current page. Keeping it will make the details on the right point to other pages and clear it directly.
  // The criterion must be "this page does not have this block" rather than "the page number has changed": it is the same state when clicking in from the quality inspection question list
  // During the update, both the page change and the blocks on this page are selected. Clearing by the page number will erase the newly selected blocks.
  useEffect(() => {
    if (selectedBlockId && !blocks.some((block) => block.block_id === selectedBlockId)) {
      selectBlock(null)
    }
    // The same applies to frame selection: clear the entire batch of blocks when they are not on this page, otherwise the right column will always list the comparisons from the previous page, making it look like it belongs to the current page.
    if (selectedBlockIds.length > 0 && !blocks.some((block) => selectedBlockIds.includes(block.block_id))) {
      setSelection([])
    }
  }, [blocks, selectedBlockId, selectedBlockIds, selectBlock, setSelection])

  const handleSelect = (block: Block | null) => {
    selectBlock(block ? block.block_id : null)
    // Click on the blank space = "Uncheck": Clear the box selection together with it, otherwise the comparison list in the right column will remain there.
    // Click on a block to change only the details, and select the box to retain it - it is normal usage to frame 5 blocks and then click on one of them to see the details.
    if (!block) setSelection([])
  }

  const handleSelectRect = (hits: Block[]) => {
    setSelection(hits.map((block) => block.block_id))
    // Frame selection remains on the PDF as multi-block highlighting; the right column no longer serves as the translation workbench.
  }

  return (
    <div className="viewer">
      <div className="toolbar">
        <div className="seg">
          {(['dual', 'source', 'target'] as const).map((value) => (
            <button
              key={value}
              type="button"
              className={`seg-btn${mode === value ? ' is-on' : ''}`}
              onClick={() => setMode(value)}
            >
              {value === 'dual' ? '双栏' : value === 'source' ? '原文' : '译文'}
            </button>
          ))}
        </div>

        <div className="toolbar-group">
          <button
            type="button"
            className="btn btn-ghost"
            disabled={page <= 1}
            onClick={() => setPage(page - 1)}
          >
            上一页
          </button>
          <input
            className="page-input"
            type="number"
            min={1}
            max={Math.max(1, pageCount)}
            value={page}
            onChange={(event) => setPage(Number(event.target.value) || 1)}
          />
          <span className="muted">/ {pageCount}</span>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={page >= pageCount}
            onClick={() => setPage(page + 1)}
          >
            下一页
          </button>
        </div>

        <div className="toolbar-group">
          <button
            type="button"
            className="btn btn-ghost"
            disabled={!fitWidth && scale <= MIN_SCALE}
            onClick={() => zoomBy(-0.1)}
          >
            缩小
          </button>
          <span className="muted">{fitWidth ? '适合宽度' : `${Math.round(scale * 100)}%`}</span>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={!fitWidth && scale >= MAX_SCALE}
            onClick={() => zoomBy(0.1)}
          >
            放大
          </button>
          <button
            type="button"
            className={`btn btn-ghost${fitWidth ? ' is-on' : ''}`}
            onClick={() => setFitWidth(true)}
          >
            适合宽度
          </button>
        </div>

        <label className="checkbox">
          <input type="checkbox" checked={showOverlay} onChange={toggleOverlay} />
          显示版面框
        </label>
      </div>

      <div className={`panes panes-${mode}`}>
        {mode !== 'target' ? (
          <div className="pane">
            <header className="pane-head">原文</header>
            <PdfCanvas
              url={sourceUrl(job.job_id)}
              pageNumber={page}
              fitWidth={fitWidth}
              zoom={scale}
              onPageCount={setPageCount}
            >
              {(viewport) => (
                <BlockOverlay
                  blocks={blocks}
                  viewport={viewport}
                  selectedBlockId={selectedBlockId}
                  selectedBlockIds={selectedBlockIds}
                  visible={showOverlay}
                  onSelect={handleSelect}
                  onSelectRect={handleSelectRect}
                />
              )}
            </PdfCanvas>
          </div>
        ) : null}

        {mode !== 'source' ? (
          <div className="pane">
            <header className="pane-head">译文</header>
            {translated ? (
              <PdfCanvas
                url={downloadUrl(job.job_id, artifactVersion)}
                pageNumber={page}
                fitWidth={fitWidth}
                zoom={scale}
                //The page number is reported by "the column currently being rendered": the original text column is not rendered in pure translation mode. If there is no link here
                // onPageCount, viewStore.pageCount will always stop at the initial value 1, and the "next page" will never be clicked.
                onPageCount={mode === 'target' ? setPageCount : undefined}
              >
                {(viewport) => (
                  <BlockOverlay
                    blocks={blocks}
                    viewport={viewport}
                    selectedBlockId={selectedBlockId}
                    selectedBlockIds={selectedBlockIds}
                    visible={showOverlay}
                    onSelect={handleSelect}
                    onSelectRect={handleSelectRect}
                  />
                )}
              </PdfCanvas>
            ) : (
              <p className="muted pane-hint">任务完成后这里显示译文 PDF。</p>
            )}
          </div>
        ) : null}
      </div>
    </div>
  )
}
