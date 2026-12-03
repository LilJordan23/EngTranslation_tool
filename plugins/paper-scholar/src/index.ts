/**
 * SciTrans DSH plugin: registers section lookup and formula explanation tools.
 *
 * query_paper_section -> GET {fastApiEndpoint}/api/papers/{paperId}/sections?query=...
 * explain_math_derivation -> POST {fastApiEndpoint}/api/llm/reasoning
 *
 * This file runs under DSH and depends on `cordis` plus `@deepseek-ai/dsh-tools`. The desktop
 * executable does not load it. The tools are read-only and call the local FastAPI service.
 */

import { Context, Schema } from 'cordis'
import { defineTool } from '@deepseek-ai/dsh-tools'

export interface Config {
  fastApiEndpoint: string
  requestTimeoutMs: number
}

export const Config: Schema<Config> = Schema.object({
  fastApiEndpoint: Schema.string().default('http://127.0.0.1:8000'),
  requestTimeoutMs: Schema.number().default(120_000),
})

export const name = 'paper-scholar'
// ctx.tools is provided by the DSH tools runtime.
export const inject = ['tools']

interface SectionArgs {
  paperId: string
  sectionQuery: string
}

interface ExplainArgs {
  formulaLatex: string
  contextPremise: string
}

async function fetchJson(url: string, init: RequestInit): Promise<unknown> {
  const response = await fetch(url, init)
  if (!response.ok) {
    const detail = await response.text().catch(() => '')
    throw new Error(
      `${response.status} ${response.statusText}${detail ? `：${detail.slice(0, 300)}` : ''}`,
    )
  }
  return response.json()
}

export function apply(ctx: Context, config: Config): void {
  ctx.logger('paper-scholar').info('Paper Scholar 插件装载就绪')

  // 1. Chapter retrieval: locate sections, return to the original text and protected formulas to avoid stuffing the entire article into the context.
  ctx.tools.register(
    defineTool({
      name: 'query_paper_section',
      description:
        '通过章节标题或关键词提取论文对应小节的原文与被保护公式，用于局部定向研读。',
      parameters: {
        paperId: {
          type: 'string',
          required: true,
          description: '任务号（上传 PDF 时返回的 job_id），不是文件名',
        },
        sectionQuery: {
          type: 'string',
          required: true,
          description: '章节名称或关键词，例如 "Methodology" 或 "4.1"',
        },
      },
      output: {
        schema: { type: 'object' },
        render: (_args: SectionArgs, value: unknown) => [
          { type: 'text', text: JSON.stringify(value) },
        ],
      },
      async execute(args: SectionArgs, exec: { signal: AbortSignal }) {
        const url =
          `${config.fastApiEndpoint}/api/papers/${encodeURIComponent(args.paperId)}/sections` +
          `?query=${encodeURIComponent(args.sectionQuery)}`
        try {
          return await fetchJson(url, { signal: exec.signal })
        } catch (error) {
          throw new Error(`章节检索失败：${(error as Error).message}`)
        }
      },
    }),
  )

  // 2. Formula derivation: handed over to the reasoner model configured on the server side, the plug-in is only responsible for spelling out the context.
  ctx.tools.register(
    defineTool({
      name: 'explain_math_derivation',
      description: '针对论文中的核心公式进行数学推导展开，分析前置假设与收敛边界条件。',
      parameters: {
        formulaLatex: {
          type: 'string',
          required: true,
          description: '被还原的原始 LaTeX 公式表达式',
        },
        contextPremise: {
          type: 'string',
          required: true,
          description: '该公式上文出现的符号定义与数学假设',
        },
      },
      output: {
        schema: { type: 'string' },
        render: (_args: ExplainArgs, value: string) => [{ type: 'text', text: value }],
      },
      async execute(args: ExplainArgs, exec: { signal: AbortSignal }) {
        const body = {
          model: 'deepseek-reasoner',
          messages: [
            {
              role: 'system',
              content:
                '你是一名理论计算机科学与数学同行评审专家。请严格逐步推导用户指定的公式演进过程，' +
                '指出其物理收敛条件与潜在假设缺陷。',
            },
            {
              role: 'user',
              content: `前置假设与符号上下文：${args.contextPremise}\n目标推导公式：${args.formulaLatex}`,
            },
          ],
        }
        try {
          const data = (await fetchJson(`${config.fastApiEndpoint}/api/llm/reasoning`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal: exec.signal,
          })) as { analysis?: unknown }
          return typeof data.analysis === 'string' ? data.analysis : JSON.stringify(data)
        } catch (error) {
          throw new Error(`公式推导失败：${(error as Error).message}`)
        }
      },
    }),
  )
}
