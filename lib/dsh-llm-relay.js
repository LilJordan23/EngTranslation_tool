import { randomBytes, timingSafeEqual } from 'node:crypto'
import { createServer } from 'node:http'

const PROVIDER = 'deepseek-account'
const MAX_BODY_BYTES = 64 * 1024 * 1024
const IMAGE_MIME_TYPES = new Map([
  ['image/jpeg', 'jpg'],
  ['image/png', 'png'],
  ['image/webp', 'webp'],
  ['image/gif', 'gif'],
])
const BASE64 = /^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/

class RelayError extends Error {
  constructor(status, message, code = 'relay_error') {
    super(message)
    this.status = status
    this.code = code
  }
}

function providerId(value) {
  if (typeof value === 'string') return value
  return String(value?.id || value?.provider || value?.name || '')
}

function modelId(value) {
  if (typeof value === 'string') return value
  return String(value?.id || value?.model || value?.name || '')
}

function modelList(value) {
  if (Array.isArray(value)) return value
  if (Array.isArray(value?.models)) return value.models
  if (Array.isArray(value?.data)) return value.data
  if (value && typeof value === 'object') {
    return Object.entries(value).map(([id, item]) => (
      typeof item === 'object' && item !== null ? { id, ...item } : { id, name: String(item) }
    ))
  }
  return []
}

function contentText(value) {
  if (typeof value === 'string') return value
  if (!Array.isArray(value)) return ''
  return value.map((part) => {
    if (typeof part === 'string') return part
    if (part?.type === 'text') return String(part.text ?? part.value ?? '')
    return ''
  }).join('')
}

function modelInputModalities(value) {
  const raw = value?.inputModalities ?? value?.input_modalities
  if (!Array.isArray(raw)) return null
  return raw.map((item) => String(item || '').toLowerCase()).filter(Boolean)
}

function hasImagePart(value) {
  return Array.isArray(value) && value.some((part) => part?.type === 'image_url' || part?.type === 'image')
}

function imagePart(part, index) {
  const source = typeof part?.image_url === 'string' ? part.image_url : part?.image_url?.url
  if (typeof source !== 'string' || !source.startsWith('data:')) {
    throw new RelayError(400, '图片必须使用 base64 data URL', 'invalid_image')
  }
  const comma = source.indexOf(',')
  if (comma < 0) throw new RelayError(400, '图片 data URL 格式无效', 'invalid_image')
  const header = source.slice(5, comma)
  const match = header.match(/^([^;,]+);base64$/i)
  if (!match) throw new RelayError(400, '图片 data URL 必须声明 base64 编码', 'invalid_image')
  const mediaType = match[1].toLowerCase()
  if (!IMAGE_MIME_TYPES.has(mediaType)) {
    throw new RelayError(400, '仅支持 JPEG、PNG、WebP 和 GIF 图片', 'unsupported_image_type')
  }
  const data = source.slice(comma + 1)
  if (!data || data.length % 4 !== 0 || !BASE64.test(data)
    || Buffer.from(data, 'base64').toString('base64') !== data) {
    throw new RelayError(400, '图片 base64 数据无效', 'invalid_image')
  }
  return {
    type: 'image',
    mediaType,
    data,
    name: `page-${String(index + 1).padStart(3, '0')}.${IMAGE_MIME_TYPES.get(mediaType)}`,
  }
}

function dshContent(value, { role, index, lastIndex }) {
  if (typeof value === 'string') {
    return { text: value, content: value ? [{ type: 'text', text: value }] : [] }
  }
  if (!Array.isArray(value)) {
    throw new RelayError(400, '消息内容必须是字符串或内容数组')
  }
  const content = []
  const text = []
  let images = 0
  for (const part of value) {
    if (typeof part === 'string') {
      if (part) {
        text.push(part)
        content.push({ type: 'text', text: part })
      }
      continue
    }
    if (part?.type === 'text') {
      const value = String(part.text ?? part.value ?? '')
      if (value) {
        text.push(value)
        content.push({ type: 'text', text: value })
      }
      continue
    }
    if (part?.type === 'image_url') {
      if (role !== 'user' || index !== lastIndex) {
        throw new RelayError(400, '图片只能出现在最后一条 user 消息', 'invalid_image_position')
      }
      content.push(imagePart(part, images))
      images += 1
      continue
    }
    throw new RelayError(400, `不支持的内容类型：${String(part?.type || 'unknown')}`, 'unsupported_content')
  }
  if (!content.length) throw new RelayError(400, '消息内容不能为空')
  return { text: text.join(''), content }
}

function textFromBlock(block) {
  if (typeof block === 'string') return block
  if (!block || typeof block !== 'object') return ''
  return contentText(block.content) || String(block.text ?? '')
}

function safeEqual(left, right) {
  const a = Buffer.from(String(left || ''))
  const b = Buffer.from(String(right || ''))
  return a.length === b.length && timingSafeEqual(a, b)
}

function bearerToken(req) {
  const header = req.headers?.authorization
  if (typeof header !== 'string') return ''
  const match = header.match(/^Bearer\s+(.+)$/i)
  return match?.[1]?.trim() || ''
}

function writeJson(res, status, payload) {
  if (res.destroyed || res.writableEnded) return
  const body = Buffer.from(JSON.stringify(payload))
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': String(body.length),
    'cache-control': 'no-store',
  })
  res.end(body)
}

/**
 * A loopback OpenAI-compatible bridge to the LLM already authenticated by DSH.
 * The Python backend never receives the user's DSH credential, only a short-lived
 * random token that is valid for this process-local relay.
 */
export class DshLlmRelay {
  constructor({ llm, attachments } = {}) {
    this.llm = llm
    this.attachments = attachments
    this.server = null
    this.url = ''
    this.token = ''
    this.models = []
    this.sockets = new Set()
  }

  async start() {
    if (!this.llm || typeof this.llm.listProviders !== 'function'
      || typeof this.llm.listModels !== 'function' || typeof this.llm.stream !== 'function') {
      return null
    }

    let providers
    try {
      providers = await this.llm.listProviders()
    } catch {
      return null
    }
    if (!Array.isArray(providers) || !providers.some((item) => providerId(item) === PROVIDER)) {
      return null
    }

    let listed
    try {
      listed = modelList(await this.llm.listModels(PROVIDER))
    } catch {
      return null
    }
    this.models = listed.map((item) => ({
      id: modelId(item),
      name: String(item?.name || modelId(item)),
      context_window: item?.context_window ?? item?.contextWindow ?? null,
      max_output_tokens: item?.max_output_tokens ?? item?.maxOutputTokens ?? null,
      input_modalities: modelInputModalities(item),
    })).filter((item) => item.id)
    if (!this.models.length) return null

    this.token = randomBytes(32).toString('base64url')
    this.server = createServer((req, res) => {
      void this._handle(req, res)
    })
    this.server.on('connection', (socket) => {
      this.sockets.add(socket)
      socket.once('close', () => this.sockets.delete(socket))
    })

    try {
      await new Promise((resolve, reject) => {
        this.server.once('error', reject)
        this.server.listen(0, '127.0.0.1', resolve)
      })
    } catch {
      await this.stop()
      return null
    }
    const address = this.server.address()
    const port = typeof address === 'object' && address ? address.port : 0
    if (!port) {
      await this.stop()
      return null
    }
    this.url = 'http://127.0.0.1:' + port + '/v1'
    return { url: this.url, token: this.token }
  }

  async stop() {
    const server = this.server
    this.server = null
    this.url = ''
    this.token = ''
    this.models = []
    if (server) {
      await new Promise((resolve) => {
        server.close(() => resolve())
        for (const socket of this.sockets) socket.destroy()
        this.sockets.clear()
      })
    }
  }

  async _handle(req, res) {
    res.setHeader('connection', 'close')
    if (!safeEqual(bearerToken(req), this.token)) {
      writeJson(res, 401, { error: { message: '无效的本地代理凭据', type: 'authentication_error' } })
      return
    }

    const url = new URL(req.url || '/', 'http://127.0.0.1')
    if (req.method === 'GET' && url.pathname === '/v1/models') {
      writeJson(res, 200, {
        object: 'list',
        data: this.models.map((item) => ({
          ...item,
          object: 'model',
          created: 0,
          owned_by: PROVIDER,
        })),
      })
      return
    }
    if (req.method !== 'POST' || url.pathname !== '/v1/chat/completions') {
      writeJson(res, 404, { error: { message: '接口不存在', type: 'not_found' } })
      return
    }

    let body
    try {
      body = await this._readJson(req)
    } catch (error) {
      const status = error instanceof RelayError ? error.status : 400
      writeJson(res, status, { error: { message: String(error?.message || error), type: 'invalid_request' } })
      return
    }

    const aborter = new AbortController()
    let finished = false
    const abort = () => {
      if (!finished) aborter.abort()
    }
    req.once('aborted', abort)
    res.once('close', abort)
    try {
      const response = await this._completion(body, aborter.signal)
      finished = true
      writeJson(res, 200, response)
    } catch (error) {
      finished = true
      const normalized = this._httpError(error)
      writeJson(res, normalized.status, {
        error: { message: normalized.message, type: normalized.code },
      })
    } finally {
      req.off('aborted', abort)
      res.off('close', abort)
    }
  }

  _readJson(req) {
    return new Promise((resolve, reject) => {
      let size = 0
      let settled = false
      const chunks = []
      const fail = (error) => {
        if (settled) return
        settled = true
        req.removeListener('data', onData)
        req.removeListener('end', onEnd)
        req.removeListener('error', fail)
        reject(error)
      }
      const onData = (chunk) => {
        size += chunk.length
        if (size > MAX_BODY_BYTES) {
          fail(new RelayError(413, '请求体超过 64 MB'))
          req.resume()
          return
        }
        chunks.push(chunk)
      }
      const onEnd = () => {
        if (settled) return
        settled = true
        try {
          const payload = JSON.parse(Buffer.concat(chunks).toString('utf8'))
          if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
            throw new RelayError(400, '请求体必须是 JSON 对象')
          }
          resolve(payload)
        } catch (error) {
          reject(error instanceof RelayError ? error : new RelayError(400, '请求体不是有效 JSON'))
        }
      }
      req.on('data', onData)
      req.once('end', onEnd)
      req.once('error', fail)
    })
  }

  async _toDshRequest(body) {
    if (typeof body.model !== 'string' || !body.model.trim()) {
      throw new RelayError(400, 'model 必须是非空字符串')
    }
    if (!Array.isArray(body.messages) || !body.messages.length) {
      throw new RelayError(400, 'messages 必须是非空数组')
    }
    const system = []
    const conversation = []
    const lastIndex = body.messages.length - 1
    let imageCount = 0
    for (const [index, message] of body.messages.entries()) {
      const role = message?.role
      if (role === 'system') {
        if (hasImagePart(message.content)) {
          throw new RelayError(400, 'system 消息不能包含图片', 'invalid_image_position')
        }
        const text = contentText(message.content)
        if (text) system.push(text)
        continue
      }
      if (role !== 'user' && role !== 'assistant') {
        throw new RelayError(400, 'messages 只支持 system、user、assistant 角色')
      }
      const parsed = dshContent(message.content, { role, index, lastIndex })
      imageCount += parsed.content.filter((part) => part.type === 'image').length
      conversation.push({ role, ...parsed })
    }
    if (!conversation.length) throw new RelayError(400, '至少需要一条 user 或 assistant 消息')

    // DSH's low-level API only accepts untracked user inputs. Persisted assistant
    // messages require a DSH id/source/replay envelope that OpenAI clients cannot supply.
    const messages = conversation.some((message) => message.role === 'assistant')
      ? [{
          role: 'user',
          content: [
            {
              type: 'text',
              text: conversation
                .map((message) => `${message.role === 'user' ? '用户' : '助手'}：\n${message.text}`)
                .join('\n\n'),
            },
            ...conversation.at(-1).content.filter((part) => part.type === 'image'),
          ],
        }]
      : conversation.map((message) => ({
          role: message.role,
          content: message.content,
        }))

    const temperature = body.temperature == null ? 0.1 : Number(body.temperature)
    if (!Number.isFinite(temperature) || temperature < 0 || temperature > 2) {
      throw new RelayError(400, 'temperature 必须在 0 到 2 之间')
    }
    const maxTokens = body.max_tokens == null ? 2048 : Number(body.max_tokens)
    if (!Number.isInteger(maxTokens) || maxTokens < 1) {
      throw new RelayError(400, 'max_tokens 必须是正整数')
    }
    let stop
    if (typeof body.stop === 'string' && body.stop) stop = [body.stop]
    else if (Array.isArray(body.stop)) stop = body.stop.filter((item) => typeof item === 'string')

    if (imageCount) {
      const selected = this.models.find((item) => item.id === body.model.trim())
      const modalities = selected?.input_modalities
      if (Array.isArray(modalities) && !modalities.includes('image')) {
        throw new RelayError(400, '当前模型不支持图片输入', 'unsupported_modality')
      }
      if (!this.attachments || typeof this.attachments.admitPromptContent !== 'function') {
        throw new RelayError(503, 'DSH 图片附件服务不可用', 'attachments_unavailable')
      }
      for (const message of messages) {
        if (!message.content.some((part) => part.type === 'image')) continue
        try {
          const admitted = await this.attachments.admitPromptContent(message.content)
          if (!Array.isArray(admitted)) {
            throw new Error('admitPromptContent 没有返回内容数组')
          }
          message.content = admitted
        } catch (error) {
          throw new RelayError(
            400,
            `图片附件处理失败：${String(error?.message || error)}`,
            'invalid_image',
          )
        }
      }
    }

    return {
      provider: PROVIDER,
      model: body.model.trim(),
      messages,
      system: system.length ? system.join('\n\n') : undefined,
      temperature,
      maxTokens,
      reasoningEffort: body.thinking?.type === 'disabled' ? 'off' : undefined,
      stop: stop?.length ? stop : undefined,
    }
  }

  async _completion(body, signal) {
    const request = await this._toDshRequest(body)
    let stream
    try {
      stream = await this.llm.stream({ ...request, signal })
    } catch (error) {
      throw this._upstreamError(error)
    }
    if (!stream || typeof stream[Symbol.asyncIterator] !== 'function') {
      throw new RelayError(502, 'DSH 账号模型没有返回可读取的流', 'upstream_error')
    }

    const blocks = new Map()
    let usage = null
    let finish = ''
    try {
      for await (const chunk of stream) {
        if (!chunk || typeof chunk !== 'object') continue
        if (chunk.type === 'text-delta') {
          const index = Number(chunk.index || 0)
          const block = blocks.get(index) || { text: '', sawDelta: false }
          block.text += String(chunk.text ?? '')
          block.sawDelta = true
          blocks.set(index, block)
        } else if (chunk.type === 'block-start') {
          const index = Number(chunk.index || 0)
          if (!blocks.has(index)) blocks.set(index, { text: '', sawDelta: false })
        } else if (chunk.type === 'block-end') {
          const index = Number(chunk.index || 0)
          const block = blocks.get(index) || { text: '', sawDelta: false }
          if (!block.sawDelta) block.text += textFromBlock(chunk.block)
          blocks.set(index, block)
        } else if (chunk.type === 'usage') {
          usage = chunk.usage || chunk
        } else if (chunk.type === 'finish') {
          const reason = chunk.reason || chunk.finishReason
          const kind = typeof reason === 'object' && reason !== null
            ? String(reason.kind || '')
            : String(reason || '')
          if (kind === 'error' || kind === 'aborted') {
            throw this._upstreamError(
              reason?.failure || chunk.error || new Error(kind === 'aborted' ? '请求已中止' : 'DSH 账号模型调用失败'),
            )
          }
          finish = kind
        } else if (chunk.type === 'error' || chunk.type === 'aborted') {
          throw this._upstreamError(chunk.error || new Error(chunk.message || chunk.type))
        }
      }
    } catch (error) {
      throw this._upstreamError(error)
    }

    const text = [...blocks.entries()]
      .sort(([left], [right]) => left - right)
      .map(([, block]) => block.text)
      .join('')
    if (!text.trim()) {
      throw new RelayError(502, 'DSH 账号模型返回了空内容', 'empty_response')
    }
    const finishReason = {
      stop: 'stop',
      'max-tokens': 'length',
      length: 'length',
      'tool-calls': 'tool_calls',
      tool_calls: 'tool_calls',
    }[finish] || 'stop'

    return {
      id: 'chatcmpl-scitrans-' + randomBytes(12).toString('hex'),
      object: 'chat.completion',
      created: Math.floor(Date.now() / 1000),
      model: request.model,
      choices: [{
        index: 0,
        message: { role: 'assistant', content: text },
        finish_reason: finishReason,
      }],
      usage: this.toOpenAiUsage(usage),
    }
  }

  toOpenAiUsage(usage) {
    const input = Number(usage?.inputTokens ?? usage?.promptTokens ?? 0) || 0
    const cacheRead = Number(usage?.cacheReadTokens ?? 0) || 0
    const cacheWrite = Number(usage?.cacheWriteTokens ?? 0) || 0
    const output = Number(usage?.outputTokens ?? usage?.completionTokens ?? 0) || 0
    const prompt = input + cacheRead + cacheWrite
    const total = Number(usage?.totalTokens ?? 0) || prompt + output
    return {
      prompt_tokens: prompt,
      completion_tokens: output,
      total_tokens: total,
      prompt_cache_hit_tokens: cacheRead,
      prompt_cache_miss_tokens: Math.max(0, prompt - cacheRead),
    }
  }

  _upstreamError(error) {
    if (error instanceof RelayError) return error
    const code = String(error?.code || error?.type || '')
    const message = String(error?.message || error || 'DSH 账号模型调用失败')
    if (/ACCOUNT_SIGN_IN_REQUIRED|SIGN_IN|UNAUTHENTICATED|401/i.test(code + ' ' + message)) {
      return new RelayError(401, 'DSH 账号未登录，请先在 DeepSeek Harness 中登录', 'account_sign_in_required')
    }
    if (/RATE_LIMIT|TOO_MANY|429/i.test(code + ' ' + message)) {
      return new RelayError(429, 'DSH 账号请求过于频繁，请稍后重试', 'rate_limited')
    }
    return new RelayError(502, message, code || 'upstream_error')
  }

  _httpError(error) {
    return error instanceof RelayError
      ? error
      : new RelayError(502, String(error?.message || error), 'upstream_error')
  }
}

export { MAX_BODY_BYTES, PROVIDER }
