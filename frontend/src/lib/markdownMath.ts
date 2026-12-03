const FORMULA_LANGUAGES = new Set(['latex', 'tex', 'math', 'katex'])
const FENCED_BLOCK = /^([ \t]*)(`{3,}|~{3,})([^\n]*)\n([\s\S]*?)\n\1\2[ \t]*$/gm
const INLINE_MATH = /\$(?!\$)((?:\\.|[^$\n\\])+)\$(?!\$)([，,。.;；:：]?)/g
const BLOCK_FORMULA_COMMAND = /\\(?:frac|dfrac|tfrac|sum|prod|coprod|int|iint|iiint|oint|sqrt|begin|end|substack|overbrace|underbrace)\b/
const STRUCTURAL_MATH = /\\(?:left|right|operatorname|mathrm|mathbf|mathbb|mathcal|text)|[_^]/g
const MULTILINE_MATH_ENV = /\\begin\{(?:aligned|gathered|split|array|cases|[pbvBV]?matrix|align\*?|gather\*?|multline\*?)\}/
const DISPLAY_BREAK_COMMAND = /^\\(?:sum|prod|coprod|int|iint|iiint|oint|overbrace|underbrace)\b/
const DISPLAY_BREAK_SYMBOL = /^[Σ∑∏∫∬∭∮]$/
const DISPLAY_LINE_COST = 110
const EQUATION_SEPARATOR = /\\(?:quad|qquad)\b|;/

function looksLikeFormula(body: string): boolean {
  if (/[\u3400-\u9fff]/.test(body)) return false
  const cues = body.match(/\\[A-Za-z]+|[_^=]|[Σ∑Ωλμσ∈≤≥→]/g)?.length ?? 0
  return cues >= 3 && /\\[A-Za-z]+|\b[A-Za-z][A-Za-z0-9]*\s*=/.test(body)
}

function isComplexFormula(formula: string): boolean {
  const trimmed = formula.trim()
  if (BLOCK_FORMULA_COMMAND.test(trimmed)) return true
  if (trimmed.length > 90) return true
  if (/\\left|\\right/.test(trimmed) && trimmed.length > 40) return true
  const structuralParts = trimmed.match(STRUCTURAL_MATH)?.length ?? 0
  return trimmed.length > 55 && structuralParts >= 3
}

function commandAt(text: string, index: number): { end: number; name: string } | null {
  if (text[index] !== '\\') return null
  const match = /^\\([A-Za-z]+)/.exec(text.slice(index))
  return match ? { end: index + match[0].length, name: match[1] } : null
}

function equationSeparatorAt(text: string, index: number): number {
  const command = commandAt(text, index)
  if (command && EQUATION_SEPARATOR.test(text.slice(index, command.end))) return command.end
  return text[index] === ';' ? index + 1 : index
}

function isUnarySign(text: string, index: number): boolean {
  const before = text.slice(0, index).trimEnd().at(-1)
  return !before || /[=+\-*/^_<>{[(,;:]/.test(before)
}

/** A top-level equals sign after a comma starts a new equation, not another argument. */
function startsEquationAt(text: string, start: number): boolean {
  let braces = 0
  let brackets = 0
  let parentheses = 0

  for (let index = start; index < text.length; index += 1) {
    const char = text[index]
    if (char === '\\') {
      const command = commandAt(text, index)
      if (command) index = command.end - 1
      continue
    }
    if (char === '{') braces += 1
    else if (char === '}') braces = Math.max(0, braces - 1)
    else if (char === '[') brackets += 1
    else if (char === ']') brackets = Math.max(0, brackets - 1)
    else if (char === '(') parentheses += 1
    else if (char === ')') parentheses = Math.max(0, parentheses - 1)
    else if (braces === 0 && brackets === 0 && parentheses === 0) {
      if (char === '=') return true
      if (char === ',') return false
    }
  }
  return false
}

/**
 * Models often write two equations as `A=B,\quad C=D` or `A=B;\qquad C=D`.
 * Split only when a new equals sign follows the top-level separator; commas and
 * semicolons inside function arguments stay unchanged.
 */
function separatorStartsEquation(text: string, index: number): boolean {
  const separator = equationSeparatorAt(text, index)
  if (separator === index) return false
  return startsEquationAt(text, separator)
}

function displayBreakpoints(formula: string): {
  lines: number[]
  major: number[]
  equations: number[]
} {
  const points: number[] = []
  const major: number[] = []
  const equations: number[] = []
  let braces = 0
  let brackets = 0
  let parentheses = 0

  for (let index = 0; index < formula.length; index += 1) {
    const char = formula[index]
    if (char === '\\') {
      const command = commandAt(formula, index)
      if (!command) {
        index += 1
        continue
      }
      if (braces === 0 && brackets === 0 && parentheses === 0 && DISPLAY_BREAK_COMMAND.test(formula.slice(index, command.end))) {
        points.push(index)
        major.push(index)
      }
      if (braces === 0 && brackets === 0 && parentheses === 0 && separatorStartsEquation(formula, index)) {
        points.push(index)
        equations.push(index)
      }
      index = command.end - 1
      continue
    }
    if (char === '{') braces += 1
    else if (char === '}') braces = Math.max(0, braces - 1)
    else if (char === '[') brackets += 1
    else if (char === ']') brackets = Math.max(0, brackets - 1)
    else if (char === '(') parentheses += 1
    else if (char === ')') parentheses = Math.max(0, parentheses - 1)
    else if (braces === 0 && brackets === 0 && parentheses === 0) {
      if (DISPLAY_BREAK_SYMBOL.test(char)) {
        points.push(index)
        major.push(index)
      } else if ((char === '+' || char === '-') && !isUnarySign(formula, index)) {
        points.push(index)
      } else if (char === ',') {
        points.push(index + 1)
        if (startsEquationAt(formula, index + 1)) {
          major.push(index + 1)
          equations.push(index + 1)
        }
      } else if (char === ';' && separatorStartsEquation(formula, index)) {
        points.push(index)
        equations.push(index)
      }
    }
  }
  return {
    lines: [...new Set(points)].sort((left, right) => left - right),
    major: [...new Set(major)].sort((left, right) => left - right),
    equations: [...new Set(equations)].sort((left, right) => left - right),
  }
}

/** Estimate rendered width; LaTeX commands are shorter than their output, and super/subscripts are wider than plain text. */
function formulaCost(source: string): number {
  let cost = source
    .replace(/\\(?:left|right|bigl|bigr|Bigl|Bigr|quad|qquad)(?![A-Za-z])|\\[!,;:]/g, '')
    .replace(/\\[A-Za-z]+/g, 'x')
    .replace(/[{}]/g, '')
    .length
  cost += (source.match(DISPLAY_BREAK_COMMAND)?.length ?? 0) * 4
  return cost
}

function trimMathSpacing(source: string): string {
  return source
    .trim()
    .replace(/^(?:(?:\\(?:quad|qquad|enspace|thinspace|medspace|thickspace)(?![A-Za-z]))|\\[,;:! ]|[;,])+\s*/, '')
}

/**
 * In bare formulas, `L_anchor` and `Ω_c^am` only raise the next character, so
 * the rest drops back to the baseline. Wrap multi-character scripts in braces
 * without touching existing groups.
 */
function normalizeBareScripts(formula: string): string {
  return formula
    .replace(/(?<!\\)_([A-Za-z][A-Za-z0-9]*)(?![A-Za-z0-9])/g, (match, script: string) =>
      script.length > 1 ? `_{\\text{${script}}}` : match)
    .replace(/(?<!\\)\^([A-Za-z][A-Za-z0-9]*)(?![A-Za-z0-9])/g, (match, script: string) =>
      script.length > 1 ? `^{\\text{${script}}}` : match)
}

function splitAt(formula: string, cuts: number[]): string[] {
  const bounds = [0, ...cuts.filter((point) => point > 0 && point < formula.length), formula.length]
  return bounds.slice(0, -1)
    .map((start, index) => trimMathSpacing(formula.slice(start, bounds[index + 1])))
    .filter(Boolean)
}

function packDisplayChunks(chunks: string[]): string[] {
  const lines: string[] = []
  let current = ''

  for (const chunk of chunks) {
    const candidate = current ? `${current} ${chunk}` : chunk
    if (current && formulaCost(candidate) > DISPLAY_LINE_COST) {
      lines.push(current)
      current = chunk
    } else {
      current = candidate
    }
  }
  if (current) lines.push(current)
  return lines
}

function splitDisplayFormula(formula: string): string[] {
  const breaks = displayBreakpoints(formula)
  // When a formula block contains two comma-separated equations, split them even
  // if the total width is short so scaling terms do not crowd the main equation.
  if (breaks.equations.length) {
    return splitAt(formula, breaks.equations)
      .flatMap((segment) => packDisplayChunks(splitAt(segment, displayBreakpoints(segment).lines)))
  }
  // Separate sums and integrals are natural semantic boundaries. Start each major
  // term after the first on a new line without isolating \sum or splitting its
  // arguments and fractions.
  if (breaks.major.length >= 2 && formulaCost(formula) > DISPLAY_LINE_COST * 0.72) {
    return splitAt(formula, breaks.major.slice(1))
      .flatMap((segment) => packDisplayChunks(splitAt(segment, displayBreakpoints(segment).lines)))
  }
  return packDisplayChunks(splitAt(formula, breaks.lines))
}

function alignFirstEquals(line: string): string {
  let braces = 0
  let brackets = 0
  let parentheses = 0
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index]
    if (char === '\\') {
      const command = commandAt(line, index)
      if (command) {
        index = command.end - 1
        continue
      }
    }
    if (char === '{') braces += 1
    else if (char === '}') braces = Math.max(0, braces - 1)
    else if (char === '[') brackets += 1
    else if (char === ']') brackets = Math.max(0, brackets - 1)
    else if (char === '(') parentheses += 1
    else if (char === ')') parentheses = Math.max(0, parentheses - 1)
    else if (char === '=' && braces === 0 && brackets === 0 && parentheses === 0) {
      return `${line.slice(0, index)}&=${line.slice(index + 1)}`
    }
  }
  return ''
}

/**
 * Split very long single-line formulas into aligned rows at terms, operators and
 * fractions. KaTeX does not wrap automatically, and horizontal scrolling hides
 * the right side of the equation.
 */
export function formatDisplayMath(formula: string): string {
  const trimmed = normalizeBareScripts(formula.trim())
  if (!trimmed || MULTILINE_MATH_ENV.test(trimmed)) return trimmed

  const tagMatch = /\\tag\*?\{[^{}]*\}\s*$/.exec(trimmed)
  const tag = tagMatch ? tagMatch[0] : ''
  const body = tagMatch ? trimmed.slice(0, tagMatch.index).trimEnd() : trimmed
  const normalized = body.replace(/\s*\n\s*/g, ' ')
  const equationGroups = normalized.split(/,\s*\\quad\s*/)
  const lines = equationGroups.flatMap((group, index) => {
    const line = splitDisplayFormula(group)
    if (index < equationGroups.length - 1 && line.length) line[line.length - 1] += ','
    return line
  })
  if (lines.length < 2) return trimmed

  const aligned = alignFirstEquals(lines[0])
  const firstLine = aligned || `&${lines[0]}`
  const continuation = lines.slice(1).map((line) => `&\\quad ${line}`)
  return [
    '\\begin{aligned}',
    [firstLine, ...continuation].join(' \\\\[0.65em]\n'),
    '\\end{aligned}',
  ].join('\n') + (tag ? ` ${tag}` : '')
}

function formatDisplayBlocks(text: string): string {
  const lines = text.split('\n')
  const output: string[] = []
  let buffer: string[] = []
  let inFence = false

  const flush = () => {
    if (!buffer.length) return
    const segment = buffer.join('\n')
    output.push(segment.split(/(`+[^`\n]*`+)/).map((part, index) => (
      index % 2 === 0
        ? part.replace(/\$\$([\s\S]*?)\$\$/g, (_match, formula: string) =>
            `\n\n$$\n${formatDisplayMath(formula)}\n$$\n\n`)
        : part
    )).join(''))
    buffer = []
  }

  for (const line of lines) {
    if (/^\s*(?:```|~~~)/.test(line)) {
      if (!inFence) flush()
      output.push(line)
      inFence = !inFence
    } else if (inFence) {
      output.push(line)
    } else {
      buffer.push(line)
    }
  }
  flush()
  return output.join('\n')
}

function mapOutsideCode(text: string, transform: (line: string) => string): string {
  let inFence = false
  return text.split('\n').map((line) => {
    if (/^\s*(?:```|~~~)/.test(line)) {
      inFence = !inFence
      return line
    }
    if (inFence) return line

    // Dollar signs in inline code are examples or commands and should not be interpreted as mathematical formulas.
    const parts = line.split(/(`+[^`]*`+)/)
    return parts.map((part, index) => index % 2 === 0 ? transform(part) : part).join('')
  }).join('\n')
}

function escapePunctuation(punctuation: string): string {
  return /[，。；：]/.test(punctuation) ? `\\text{${punctuation}}` : punctuation
}

/**
 * Models often wrap a formula in a ```latex code block. KaTeX only handles math
 * delimiters, so unwrap explicit formula blocks while leaving normal code and
 * Chinese explanations unchanged.
 */
export function unwrapFormulaFences(text: string): string {
  return text.replace(FENCED_BLOCK, (match, _indent: string, _fence: string, label: string, body: string) => {
    const language = label.trim().split(/\s+/, 1)[0].toLowerCase()
    if (!FORMULA_LANGUAGES.has(language) && !looksLikeFormula(body)) return match

    const formula = body.trim()
    if (!formula) return match
    if (/^\$[\s\S]*\$$/.test(formula)) return `\n\n${formula}\n\n`
    return `\n\n$$\n${formula}\n$$\n\n`
  })
}

/**
 * KaTeX only recognizes `$...$` / `$$...$$`. The model sometimes outputs the native LaTeX `\(...\)`
 * and `\[...\]` are first unified into Markdown mathematical delimiters.
 */
export function normalizeMathDelimiters(text: string): string {
  return text
    .replace(/\\\[([\s\S]*?)\\\]/g, (_match, formula: string) =>
      `\n\n$$\n${formula.trim()}\n$$\n\n`)
    .replace(/\\\(([\s\S]*?)\\\)/g, (_match, formula: string) =>
      `$${formula.trim()}$`)
}

/**
 * Putting fractions, sums, integrals, and matrices inline will make the right column look crowded. Change complex inline formulas into independent blocks.
 * Simple variables remain in the sentence; they are incorporated into the formula immediately following the punctuation of the formula to avoid falling to the beginning of the next paragraph after being divided into blocks.
 */
export function promoteComplexInlineMath(text: string): string {
  return mapOutsideCode(text, (line) => line.replace(INLINE_MATH, (match, formula: string, punctuation: string) => {
    if (!isComplexFormula(formula)) return match
    const suffix = punctuation ? escapePunctuation(punctuation) : ''
    return `\n\n$$\n${formula.trim()}${suffix}\n$$\n\n`
  }))
}

/**
 * Compatible with whole-line formulas without delimiters in old answers, such as `L_anchor = Σ_c...`.
 * Only process "full lines with equal signs, dense mathematical symbols, no Chinese characters, and not code blocks" to avoid mistaking normal text for formulas.
 */
export function wrapLooseFormulaLines(text: string): string {
  let inFence = false
  return text.split('\n').map((line) => {
    const trimmed = line.trim()
    if (trimmed.startsWith('```')) {
      inFence = !inFence
      return line
    }
    if (inFence || !trimmed || trimmed.includes('$') || trimmed.startsWith('|')) return line
    if (/[\u3400-\u9fff]/.test(trimmed) || !/\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9{]+)?\s*=/.test(trimmed)) {
      return line
    }
    const cues = trimmed.match(/\\[A-Za-z]+|[_^]|[Σ∑Ωλμσ∈≤≥→]/g)?.length ?? 0
    if (cues < 2 || trimmed.length > 600) return line
    return `\n$$\n${normalizeBareScripts(trimmed)}\n$$\n`
  }).join('\n')
}

export function prepareChatMath(text: string): string {
  const prepared = wrapLooseFormulaLines(promoteComplexInlineMath(normalizeMathDelimiters(unwrapFormulaFences(text))))
  return formatDisplayBlocks(prepared).replace(/\n{3,}/g, '\n\n').trimEnd()
}
