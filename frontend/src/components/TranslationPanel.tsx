import type { DocumentLayout, Job } from '../api/types'
import { ComparePanel } from './ComparePanel'
import { SelectionPanel, type Selection } from './SelectionPanel'

export type TranslationMode = 'selection' | 'full'

export function TranslationPanel({
  job,
  layout,
  selection,
  mode,
  selectedBlockId,
  selectedBlockIds,
  onModeChange,
  onBlock,
  onJumpToBlock,
}: {
  job: Job | null
  layout: DocumentLayout | null
  selection: Selection | null
  mode: TranslationMode
  selectedBlockId: string | null
  selectedBlockIds: readonly string[]
  onModeChange: (mode: TranslationMode) => void
  onBlock: (blockId: string) => void
  onJumpToBlock: ((blockId: string) => void) | null
}) {
  return (
    <div className="translation-shell">
      <div className="seg compare-mode" role="tablist" aria-label="翻译范围">
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'selection'}
          className={mode === 'selection' ? 'seg-btn is-on' : 'seg-btn'}
          onClick={() => onModeChange('selection')}
        >
          当前选区
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'full'}
          className={mode === 'full' ? 'seg-btn is-on' : 'seg-btn'}
          onClick={() => onModeChange('full')}
        >
          全文对照
        </button>
      </div>

      <div className="translation-view" hidden={mode !== 'selection'}>
        <SelectionPanel
          jobId={job?.job_id ?? null}
          selection={selection}
          onBlock={onBlock}
        />
      </div>

      <div className="translation-view" hidden={mode !== 'full'}>
        <ComparePanel
          job={job}
          layout={layout}
          scope="full"
          selectedBlockId={selectedBlockId}
          selectedBlockIds={selectedBlockIds}
          onJumpToBlock={onJumpToBlock}
        />
      </div>
    </div>
  )
}
