import assert from 'node:assert/strict'
import test from 'node:test'

import {
  formatDisplayMath,
  normalizeMathDelimiters,
  prepareChatMath,
  promoteComplexInlineMath,
  unwrapFormulaFences,
} from '../frontend/src/lib/markdownMath.ts'

const ANCHOR_LOSS = String.raw`\mathcal{L}_{\text{anchor}} =
  \sum_{c\in\{\text{fg},\text{bg}\}} \lambda_c
  \frac{1}{|\Omega_c^{\text{am}}|}
  \sum_{x\in\Omega_c^{\text{am}}}
  \operatorname{softplus}\!\left(
    d(\tilde{\mathbf{f}}_x,\mathbf{p}_c)
    - d(\tilde{\mathbf{f}}_x,\mathbf{p}_{\bar{c}}) + m
  \right) \tag{7}`

test('把 latex 代码块展开成独立公式', () => {
  const markdown = unwrapFormulaFences(`模型定义如下：\n\n\`\`\`latex\n${ANCHOR_LOSS}\n\`\`\`\n\n其中 m 是间隔。`)

  assert.match(markdown, /^\s*模型定义如下：/m)
  assert.match(markdown, /\$\$\n\\mathcal\{L\}/)
  assert.doesNotMatch(markdown, /```/)
})

test('兼容 LaTeX 原生定界符', () => {
  assert.equal(
    normalizeMathDelimiters(String.raw`行内 \(x^2\)，独立 \[y = x + 1\]`),
    '行内 $x^2$，独立 \n\n$$\ny = x + 1\n$$\n\n',
  )
})

test('旧回答中的裸公式行也能被包裹', () => {
  const markdown = prepareChatMath(
    '锚定损失：\nL_anchor = Σ_c λ_c (1/|Ω_c^am|) Σ_{x∈Ω_c^am} softplus(d(f_x,p_c) - d(f_x,p_cbar) + m)',
  )

  assert.match(markdown, /\$\$\n\\begin\{aligned\}/)
  assert.match(markdown, /L_\{\\text\{anchor\}\} &=\s*Σ_c/)
  assert.match(markdown, /Ω_c\^\{\\text\{am\}\}/)
  assert.match(markdown, /p_\{\\text\{cbar\}\}/)
  assert.match(markdown, /\+ m\)\n\\end\{aligned\}\n\$\$/)
})

test('复杂行内公式提升为独立公式块', () => {
  const formula = String.raw`\mathbf{p}_c = \operatorname{sg}\left(\frac{\frac{1}{|\Omega_c^{st}|}\sum_{x\in\Omega_c^{st}}\mathbf{f}_x}{\left\|\frac{1}{|\Omega_c^{st}|}\sum_{x\in\Omega_c^{st}}\tilde{\mathbf{f}}_x\right\|_2}\right)`
  const markdown = promoteComplexInlineMath(`原型定义为 $${formula}$，其中 stop-gradient 防止原型漂移。`)

  assert.match(markdown, /^原型定义为 \n\n\$\$\n/m)
  assert.match(markdown, /\\text\{，\}\n\$\$\n\n其中 stop-gradient/)
})

test('超长损失公式在主要项前拆成对齐的多行', () => {
  const formatted = formatDisplayMath(ANCHOR_LOSS)

  assert.match(formatted, /^\\begin\{aligned\}/)
  assert.match(formatted, /&=/)
  assert.match(formatted, /\\\\\[0\.65em\]/)
  assert.match(formatted, /\\end\{aligned\} \\tag\{7\}$/)
  assert.match(formatted, /\\frac\{1\}\{\|\\Omega_c\^\{\\text\{am\}\}\|\}/)
  assert.match(formatted, /\\frac\{1\}\{\|\\Omega_c\^\{\\text\{am\}\}\|\} \\\\\[0\.65em\]/)
  assert.match(formatted, /&\s*\\quad\s*\\sum_\{x\\in\\Omega_c\^\{\\text\{am\}\}\}/)
  assert.doesNotMatch(formatted, /&\s*\\quad\s*\\sum_\{x[^\n]*\\\\\[0\.65em\][^\n]*softplus/)
  assert.ok(formatted.split('\n').length >= 4)
})

test('注意力公式在逗号处分行，简单残差公式保持单行', () => {
  const attention = formatDisplayMath(String.raw`\operatorname{Attn}(Q,K,V)=\operatorname{softmax}\left(\frac{QK^\top}{\sqrt{d_h}}\right)V,\quad d_h=C_4/h`)
  const wideSpacing = formatDisplayMath(String.raw`\operatorname{Attn}(Q,K,V)=\operatorname{softmax}\left(\frac{QK^\top}{\sqrt{d_h}}\right)V,\qquad d_h=C_4/h`)
  const residual = formatDisplayMath(String.raw`z_\ell^{out}=z_\ell+z_\ell^{local}+z_\ell^{global}`)

  assert.match(attention, /\\begin\{aligned\}/)
  assert.match(attention, /V,[^\n]*\\\\\[0\.65em\]\n&\\quad d_h=C_4\/h/)
  assert.match(wideSpacing, /\\begin\{aligned\}/)
  assert.match(wideSpacing, /V,[^\n]*\\\\\[0\.65em\]\n&\\quad d_h=C_4\/h/)
  assert.equal(residual, String.raw`z_\ell^{out}=z_\ell+z_\ell^{local}+z_\ell^{global}`)
})

test('顶层 quad 或分号分隔的第二条等式也单独成行', () => {
  const quad = formatDisplayMath(String.raw`a=b\qquad c=d`)
  const semicolon = formatDisplayMath(String.raw`a=b;\quad c=d`)

  for (const formatted of [quad, semicolon]) {
    assert.match(formatted, /^\\begin\{aligned\}/)
    assert.match(formatted, /a&=b[^\n]*\\\\\[0\.65em\]\n&\\quad c=d/)
  }
})

test('函数参数里的分号和多字符上下标不会被误拆', () => {
  const formatted = formatDisplayMath(String.raw`y=\operatorname{f}\left(a;b\right);\quad d_h=C_4/h`)

  assert.match(formatted, /a;b\\right\)/)
  assert.match(formatted, /a;b\\right\)[^\n]*\\\\\[0\.65em\]\n&\\quad d_h=C_4\/h/)
})

test('已有 aligned 公式和代码块中的美元符号不被再次改写', () => {
  const aligned = String.raw`\begin{aligned}a&=b\\c&=d\end{aligned}`
  assert.equal(formatDisplayMath(aligned), aligned)

  const source = '```js\nconst expr = "$$x = 1$$"\n```'
  assert.equal(prepareChatMath(source), source)
})

test('简单行内变量保持在同一句话里', () => {
  assert.equal(
    promoteComplexInlineMath('实验取 $m=0.3$，其余设置不变。'),
    '实验取 $m=0.3$，其余设置不变。',
  )
})

test('行内代码中的美元符号保持原样', () => {
  assert.equal(
    promoteComplexInlineMath(String.raw`示例 \`$\frac{1}{2}$\` 不应排版。`),
    String.raw`示例 \`$\frac{1}{2}$\` 不应排版。`,
  )
})

test('普通代码块保持原样', () => {
  const source = '```js\nconst score = total / count;\n```'
  assert.equal(prepareChatMath(source), source)
})
