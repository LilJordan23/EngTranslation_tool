/**
 * Details of the selected block: Make "what is different before and after the mask" visible.
 *
 * The placeholder backfill relationship is not done by guessing the format on the frontend, but by using the keys of `layout.placeholders` in `masked_text`
 * Contains judgment - the placeholder naming rules are back-end implementation details, and the front-end table lookup according to the dictionary will not be interrupted by format changes.
 *
 * The bottom of the panel is the "processing action" of this block (retain the original text/retranslate/ignore/undo): the action is only responsible for converting the user's intention
 * Hand it over to the processor of `App`, where requests, refresh statistics, and destruction of product cache are all done to avoid writing each button again.
 *
 * There is also "Study" under the processing action (explain this paragraph/summarize this section): it only reads the original text and can be used even before the task is finished, so
 *Separate section; answers are included in the study session in the right column and can be followed up later.
 */

import { Fragment } from 'react'

import type { Block, BlockAction, FocusMode } from '../api/types'

/** The fixed order and copy of the action buttons; the order is fixed, and the interface will not change due to changes in decision-making. */
const ACTIONS: readonly { action: BlockAction; label: string; title: string }[] = [
  { action: 'keep', label: '保留原文', title: '重排产物时剔除这一块，版面上留原文' },
  { action: 'retranslate', label: '重译', title: '跳过缓存，重新请求模型翻译这一块' },
  { action: 'ignore', label: '忽略', title: '只记下「这条警告我知道了」，不改产物' },
]

function decisionLabel(decision: string | undefined): string {
  if (decision === 'keep') return '已保留原文'
  if (decision === 'ignore') return '已忽略'
  return ''
}

interface Props {
  block: Block | null
  placeholders: Record<string, string>
  /** The reason for the quality inspection problem hit by this block (backend list + model abandonment), an empty array indicates that no problem was found. */
  issues?: readonly string[]
  /** The current manual decision of this block: `keep` / `ignore`, an empty string means no decision. */
  decision?: string
  /** Execute block-level actions; `null` means that the task has not finished yet and the single block cannot be processed temporarily. */
  onAction?: ((action: BlockAction) => void) | null
  /** Request model explanation for this section / Summarize this section; `null` means that the layout has not been extracted yet and cannot be retrieved. */
  onFocus?: ((mode: FocusMode) => void) | null
  /** The request is in progress: the buttons are all disabled to avoid double-clicking to re-translate (those are two real-money requests). */
  busy?: boolean
  actionError?: string | null
}

export function BlockDetail({
  block,
  placeholders,
  issues = [],
  decision = '',
  onAction = null,
  onFocus = null,
  busy = false,
  actionError = null,
}: Props) {
  if (!block) {
    return (
      <section className="panel">
        <h2 className="panel-title">块详情</h2>
        <p className="muted">在左侧页面上点击任意色块查看掩码前后的文本。</p>
      </section>
    )
  }

  const used = Object.keys(placeholders).filter((key) => block.masked_text.includes(key))
  const decided = decisionLabel(decision)

  return (
    <section className="panel">
      <h2 className="panel-title">块详情</h2>
      <dl className="stat-grid">
        <dt>block_id</dt>
        <dd className="mono">{block.block_id}</dd>
        <dt>页码</dt>
        <dd>
          {block.page + 1} · 第 {block.index + 1} 块
        </dd>
        <dt>类型 / 对齐</dt>
        <dd>
          {block.kind} / {block.align}
        </dd>
        <dt>字号 / 行数</dt>
        <dd>
          {block.font_size.toFixed(2)} / {block.line_count}
        </dd>
        <dt>可翻译</dt>
        <dd>
          {block.skip_translate ? `否（${block.skip_reason || '未说明'}）` : '是'}
        </dd>
      </dl>

      {/* The reason is placed on the evidence (original text/mask text/font size): when entering from the quality inspection question point, first see "Why was named",
          Check the specific text further down. */}
      {issues.length ? (
        <>
          <h3 className="stat-title">质检问题</h3>
          <ul className="issue-list">
            {issues.map((reason) => (
              <li className="issue-reason" key={reason}>
                {reason}
              </li>
            ))}
          </ul>
        </>
      ) : null}

      {onAction ? (
        <div className="stat-section">
          <h3 className="stat-title">单块处理{decided ? ` · ${decided}` : ''}</h3>
          <div className="btn-row">
            {ACTIONS.map((item) => (
              <button
                key={item.action}
                type="button"
                className="btn btn-ghost"
                title={item.title}
                // For blocks that are not translated in the first place, "retain the original text/retranslate" is out of the question; "ignore" is the only meaningful action.
                disabled={busy || (block.skip_translate && item.action !== 'ignore')}
                onClick={() => onAction(item.action)}
              >
                {item.label}
              </button>
            ))}
            {decision ? (
              <button
                type="button"
                className="btn btn-ghost"
                title="清掉这一块的决策，让落盘的译文重新生效"
                disabled={busy}
                onClick={() => onAction('restore')}
              >
                撤销
              </button>
            ) : null}
          </div>
          {block.skip_translate ? (
            <p className="muted">
              该块本来就不翻译（{block.skip_reason || '未说明'}），只能「忽略」这条警告。
            </p>
          ) : null}
          {actionError ? <p className="alert alert-error">{actionError}</p> : null}
        </div>
      ) : null}

      {/* Study and "single block processing" are divided into two sections: study only reads the original text (you can use it after the layout is finished), and single block processing to modify the product (you have to wait for the task
          finish running). When combined into one section, it doesn't make sense "why it can be clicked here but not there". */}
      {onFocus ? (
        <div className="stat-section">
          <h3 className="stat-title">研读</h3>
          <div className="btn-row">
            <button
              type="button"
              className="btn btn-ghost"
              title="让模型讲解这一段原文，背景与相关概念也会一并讲；正文事实的答复里会附可点击的块号"
              disabled={busy}
              onClick={() => onFocus('explain')}
            >
              解释这一段
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              title="让模型总结这一段所属的整节；整节超长时只取前若干段"
              disabled={busy}
              onClick={() => onFocus('summarize')}
            >
              总结这一节
            </button>
          </div>
          {block.skip_translate ? (
            <p className="muted">图表、公式等本来就不翻译的块，一般不在研读范围内。</p>
          ) : null}
        </div>
      ) : null}

      <h3 className="stat-title">原文</h3>
      <pre className="text-box">{block.raw_text || '—'}</pre>

      <h3 className="stat-title">送模型的掩码文本</h3>
      <pre className="text-box">{block.masked_text || '—'}</pre>

      {used.length ? (
        <>
          <h3 className="stat-title">占位符还原</h3>
          <dl className="stat-grid">
            {used.map((key) => (
              <Fragment key={key}>
                <dt className="mono">{key}</dt>
                <dd className="mono">{placeholders[key]}</dd>
              </Fragment>
            ))}
          </dl>
        </>
      ) : null}
    </section>
  )
}
