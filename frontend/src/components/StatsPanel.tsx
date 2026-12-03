/**
 * Statistics panel: Expand the backend `job.stats` as it is.
 *
 * Only for display, without any secondary calculations (such as percentages, time-consuming estimates) - the numerical caliber must be uniquely defined by the backend,
 * Otherwise, problems such as "the number of tokens displayed on the interface does not match the bill" will appear repeatedly.
 *
 * The list of quality inspection problem blocks also follows this article: the problem list is passed in by `App` after summarizing from `job.stats`, which is only responsible for rendering and
 * Hand over the clicks to avoid deriving one copy of the "Statistics Panel" and "Block Details" each and deviating from the caliber.
 */

import type { ReactNode } from 'react'

import type { JobStats } from '../api/types'

/** One item in the QA issue list: block ID + human-readable reason. */
export interface BlockIssue {
  blockId: string
  reason: string
}

interface Props {
  stats: JobStats
  /** The union of various block-level issue lists in the backend (after deduplication). */
  issues: readonly BlockIssue[]
  /** When clicking on a question, jump to the page and select the block; `null` means that the layout has not been loaded yet, and the list has become unclickable. */
  onJumpToBlock: ((blockId: string) => void) | null
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="stat-section">
      <h3 className="stat-title">{title}</h3>
      <dl className="stat-grid">{children}</dl>
    </div>
  )
}

function Item({ label, value }: { label: string; value: string | number }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </>
  )
}

/** The backend gives a ratio of 0~1. Only percent formatting is done here without changing the caliber. */
function percent(ratio: number): string {
  return `${(ratio * 100).toFixed(1)}%`
}

/**
 * Clickable list of question blocks.
 *
 * The problem block ID is `p12-b7`. For a machine with this caliber, it is very difficult to use it directly. Click to jump to that page and highlight it to close the loop.
 * First step. The jump ability comes from the layout data. When `onJump` is null (the layout is not loaded), it will only be displayed read-only and no false buttons will be given.
 */
function IssueList({ items, onJump }: { items: readonly BlockIssue[]; onJump: Props['onJumpToBlock'] }) {
  return (
    <ul className="issue-list">
      {items.map(({ blockId, reason }) => (
        <li key={`${blockId}|${reason}`}>
          <button
            type="button"
            className="issue-btn"
            disabled={!onJump}
            title={onJump ? '跳到这一块' : '版面还没加载，暂时无法定位'}
            onClick={() => onJump?.(blockId)}
          >
            <span className="issue-id mono">{blockId}</span>
            <span className="issue-reason">{reason}</span>
          </button>
        </li>
      ))}
    </ul>
  )
}

export function StatsPanel({ stats, issues, onJumpToBlock }: Props) {
  const { extract, translate, rewrite, quality, failures, block_decisions: decisions } = stats
  // Blocks that have been processed by "Keep original text/Ignore" will no longer be reminded repeatedly (the list of quality inspection problem blocks is also converged in `App`).
  // Filter the decision given by the read-only server and do not re-determine "should the reminder be given" here.
  const failureIds = failures
    ? Object.keys(failures).filter((blockId) => !decisions?.[blockId])
    : []
  const ocrPages = extract?.ocr_required_pages ?? []
  // The difference between the pages missing the text layer and the pages "really filled in by OCR": Only the pages in the difference set are really missing content. The backend stopped
  // That question (`degradation_required`) also asked about these pages. Let’s explain it truthfully here, without generalizing about “requires OCR”.
  const doneOcr = extract?.ocr_pages ?? []
  const missingPages = ocrPages.filter((page) => !doneOcr.includes(page))

  const hasAny = Boolean(extract || translate || rewrite || quality || failureIds.length)
  if (!hasAny) {
    return (
      <section className="panel">
        <h2 className="panel-title">统计</h2>
        <p className="muted">任务开始后才有数据。</p>
      </section>
    )
  }

  return (
    <section className="panel">
      <h2 className="panel-title">统计</h2>

      {stats.stage_seconds ? (
        <Section title="阶段耗时">
          {([['extract', '版面抽取'], ['translate', '翻译'], ['rewrite', '回填'], ['audit', '质检']] as const)
            .filter(([key]) => stats.stage_seconds?.[key] !== undefined)
            .map(([key, label]) => <Item key={key} label={label} value={`${stats.stage_seconds?.[key]} 秒`} />)}
        </Section>
      ) : null}

      {extract ? (
        <Section title="版面抽取">
          <Item label="文本块" value={extract.blocks} />
          <Item label="可翻译" value={extract.translatable} />
          {Object.entries(extract.skipped).map(([reason, count]) => (
            <Item key={reason} label={`跳过 · ${reason}`} value={count} />
          ))}
          {Object.entries(extract.registry).map(([key, count]) => (
            <Item key={key} label={`占位符 · ${key}`} value={count} />
          ))}
        </Section>
      ) : null}

      {missingPages.length ? (
        <p className="alert alert-warn">
          第 {missingPages.map((page) => page + 1).join('、')} 页没有文本层，也没能补上 OCR；
          这些页的内容不会出现在译文里。
        </p>
      ) : null}

      {ocrPages.length && !missingPages.length ? (
        <p className="muted">
          第 {ocrPages.map((page) => page + 1).join('、')} 页没有文本层，已用 OCR 补上；
          这些页的文本来自图像识别，可能存在误差。
        </p>
      ) : null}

      {translate ? (
        <Section title="模型翻译">
          <Item label="去重文本" value={translate.unique_texts} />
          <Item label="缓存命中" value={translate.cache_hits} />
          <Item label="缓存未命中" value={translate.cache_misses} />
          <Item label="请求次数" value={translate.requests} />
          <Item label="重试" value={translate.retries} />
          <Item label="限流命中" value={translate.throttled} />
          <Item label="拆句救回" value={translate.recovered_by_split} />
          <Item label="放弃" value={translate.failed} />
          <Item label="命中术语" value={translate.glossary_terms} />
          {translate.glossary_fingerprint ? (
            <Item label="术语表版本" value={translate.glossary_fingerprint} />
          ) : null}
          <Item label="prompt tokens" value={translate.prompt_tokens} />
          <Item label="completion tokens" value={translate.completion_tokens} />
          <Item label="计费 tokens" value={translate.tokens_consumed} />
          <Item label="费用估算(元)" value={translate.cost_estimate} />
          <Item label="并发上限" value={translate.concurrency_limit} />
          <Item label="耗时(秒)" value={translate.elapsed_seconds} />
          <Item label="全部命中缓存" value={translate.all_from_cache ? '是' : '否'} />
        </Section>
      ) : null}

      {rewrite ? (
        <Section title="回填排版">
          <Item label="字体" value={rewrite.font || '—'} />
          <Item label="字体来源" value={rewrite.font_source || '—'} />
          <Item label="已写入" value={rewrite.written} />
          <Item label="缺字形保留原文" value={rewrite.kept_missing_glyph.length} />
          <Item label="溢出" value={rewrite.overflow.length} />
          <Item label="未翻译" value={rewrite.untranslated.length} />
          <Item label="公式绕排失败" value={rewrite.formula_layout_failed.length} />
          <Item label="公式顺序待核对" value={rewrite.order_blocked.length} />
        </Section>
      ) : null}

      {quality ? (
        <>
          <Section title="质检">
            <Item
              label="页数一致"
              value={
                quality.page_count_match
                  ? `是（${quality.output_pages} 页）`
                  : `否（${quality.source_pages} → ${quality.output_pages}）`
              }
            />
            <Item label="已写入" value={quality.written} />
            <Item
              label="残留英文"
              value={`${quality.residual_english.length} · ${percent(quality.residual_english_ratio)}`}
            />
            <Item
              label="缩到最小字号"
              value={`${quality.min_size_hits.length} · ${percent(quality.min_size_ratio)}`}
            />
            <Item
              label="字号明显缩小"
              value={`${quality.font_shrink_hits.length} · ${percent(quality.font_shrink_ratio)}`}
            />
            <Item
              label="公式绕排失败"
              value={`${quality.formula_layout_failed.length} · ${percent(quality.formula_layout_failed_ratio)}`}
            />
            {/* There is no scale for glyph checking in the formula reserved area: the number of hit blocks is the result, and the count is displayed as is. */}
            <Item label="公式字形被改动" value={quality.math_zone_drift.length} />
            <Item
              label="溢出"
              value={`${quality.overflow.length} · ${percent(quality.overflow_ratio)}`}
            />
            <Item
              label="未翻译"
              value={`${quality.untranslated.length} · ${percent(quality.untranslated_ratio)}`}
            />
            <Item label="占位符完整率" value={percent(quality.placeholder_ok_ratio)} />
            {/* The digital three-segment check only has the number of hit blocks and no ratio. The count is displayed as it is and is not converted here. */}
            <Item label="数字被改写" value={quality.numbers_rewrite_lost.length} />
            <Item label="数字没落进产物" value={quality.numbers_output_lost.length} />
            <Item label="单位丢失" value={quality.numbers_units_lost.length} />
            {/* Term compliance: `complied/should be used · compliance rate`. The backend should be used when the number of terms is 0 (no glossary or no hits)
                Hengbao is 100%. At this time, it reads "there is no agreement to violate", not "everything is correct after checking". */}
            <Item
              label="术语遵守"
              value={`${quality.glossary_terms_expected - quality.glossary_violations.length}/${
                quality.glossary_terms_expected
              } · ${percent(quality.glossary_compliance)}`}
            />
            <Item
              label="非目标区域变化"
              value={quality.non_target_drift === null ? '未测' : percent(quality.non_target_drift)}
            />
            <Item
              label="非目标区域位移"
              value={quality.position_drift === null ? '未测' : percent(quality.position_drift)}
            />
            <Item label="体积比" value={`${quality.file_growth.toFixed(2)}×`} />
            <Item label="空白页" value={quality.blank_pages.length} />
            <Item label="整页未译" value={quality.untranslated_pages.length} />
          </Section>

          {quality.warnings.map((warning) => (
            <p className="alert alert-warn" key={warning}>
              {warning}
            </p>
          ))}

          {issues.length ? (
            <div className="stat-section">
              <h3 className="stat-title">
                质检问题块（{issues.length}）
                {onJumpToBlock ? ' · 点击定位' : ''}
              </h3>
              <IssueList items={issues} onJump={onJumpToBlock} />
            </div>
          ) : null}
        </>
      ) : null}

      {failureIds.length ? (
        <div className="stat-section">
          <h3 className="stat-title">
            放弃的块（{failureIds.length}）
            {onJumpToBlock ? ' · 点击定位' : ''}
          </h3>
          <IssueList
            items={failureIds.map((blockId) => ({ blockId, reason: failures?.[blockId] ?? '' }))}
            onJump={onJumpToBlock}
          />
        </div>
      ) : null}
    </section>
  )
}
