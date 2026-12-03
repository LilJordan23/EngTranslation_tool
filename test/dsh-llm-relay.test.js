import assert from 'node:assert/strict'
import { createConnection } from 'node:net'
import test from 'node:test'

import { DshLlmRelay } from '../lib/dsh-llm-relay.js'

function fakeLlm(events = [], options = {}) {
  const calls = []
  return {
    calls,
    async listProviders() {
      return options.providers ?? [{ id: 'deepseek-account', name: 'DSH account' }]
    },
    async listModels(provider) {
      assert.equal(provider, 'deepseek-account')
      return options.models ?? [{ id: 'deepseek-flash', name: 'DeepSeek Flash' }]
    },
    async *stream(request) {
      calls.push(request)
      for (const event of events) yield event
    },
  }
}

async function activeRelay(t, llm) {
  const relay = new DshLlmRelay({ llm })
  const credentials = await relay.start()
  assert.ok(credentials)
  t.after(() => relay.stop())
  return { relay, credentials }
}

test('does not start without the DSH account provider', async () => {
  const relay = new DshLlmRelay({ llm: fakeLlm([], { providers: [] }) })
  assert.equal(await relay.start(), null)
})

test('rejects a bad bearer token before waiting for the request body', async (t) => {
  const { credentials } = await activeRelay(t, fakeLlm())
  const url = new URL(credentials.url)
  const response = await new Promise((resolve, reject) => {
    const socket = createConnection(Number(url.port), '127.0.0.1')
    let data = ''
    socket.setEncoding('utf8')
    socket.setTimeout(2000, () => reject(new Error('relay did not reject the request')))
    socket.on('connect', () => {
      socket.write(
        'POST /v1/chat/completions HTTP/1.1\r\n'
        + 'Host: 127.0.0.1\r\n'
        + 'Authorization: Bearer wrong-token\r\n'
        + 'Content-Type: application/json\r\n'
        + 'Content-Length: 1048576\r\n'
        + 'Connection: close\r\n\r\n',
      )
    })
    socket.on('data', (chunk) => { data += chunk })
    socket.on('end', () => {
      socket.destroy()
      resolve(data)
    })
    socket.on('error', reject)
  })
  assert.match(response, /^HTTP\/1\.1 401/)
  assert.match(response, /authentication_error/)
})

test('lists models and returns an OpenAI completion from DSH chunks', async (t) => {
  const llm = fakeLlm([
    { type: 'block-start', index: 0 },
    { type: 'text-delta', index: 0, text: 'Hello' },
    { type: 'block-end', index: 0, block: { type: 'text', text: 'Hello' } },
    { type: 'text-delta', index: 1, text: ' world' },
    { type: 'usage', usage: {
      inputTokens: 10,
      outputTokens: 2,
      cacheReadTokens: 3,
      cacheWriteTokens: 1,
    } },
    { type: 'finish', reason: 'stop' },
  ])
  const { credentials } = await activeRelay(t, llm)
  const headers = { authorization: 'Bearer ' + credentials.token }

  const models = await fetch(credentials.url + '/models', { headers }).then((r) => r.json())
  assert.equal(models.object, 'list')
  assert.equal(models.data[0].id, 'deepseek-flash')

  const response = await fetch(credentials.url + '/chat/completions', {
    method: 'POST',
    headers: { ...headers, 'content-type': 'application/json' },
    body: JSON.stringify({
      model: 'deepseek-flash',
      messages: [
        { role: 'system', content: 'You translate papers.' },
        { role: 'user', content: [{ type: 'text', text: 'Translate this.' }] },
      ],
      temperature: 0.2,
      max_tokens: 512,
      thinking: { type: 'disabled' },
    }),
  })
  assert.equal(response.status, 200)
  const payload = await response.json()
  assert.equal(payload.choices[0].message.content, 'Hello world')
  assert.equal(payload.choices[0].finish_reason, 'stop')
  assert.deepEqual(payload.usage, {
    prompt_tokens: 14,
    completion_tokens: 2,
    total_tokens: 16,
    prompt_cache_hit_tokens: 3,
    prompt_cache_miss_tokens: 11,
  })
  assert.equal(llm.calls[0].provider, 'deepseek-account')
  assert.equal(llm.calls[0].model, 'deepseek-flash')
  assert.equal(llm.calls[0].system, 'You translate papers.')
  assert.equal(llm.calls[0].reasoningEffort, 'off')
  assert.deepEqual(llm.calls[0].messages, [
    { role: 'user', content: [{ type: 'text', text: 'Translate this.' }] },
  ])
})

test('maps disabled thinking and validates the OpenAI request', async () => {
  const relay = new DshLlmRelay()
  const request = await relay._toDshRequest({
    model: 'deepseek-flash',
    messages: [
      { role: 'system', content: 'A' },
      { role: 'system', content: [{ type: 'text', text: 'B' }] },
      { role: 'user', content: 'C' },
    ],
    max_tokens: 64,
    temperature: 0,
    thinking: { type: 'disabled' },
    stop: 'END',
  })
  assert.equal(request.system, 'A\n\nB')
  assert.equal(request.reasoningEffort, 'off')
  assert.deepEqual(request.stop, ['END'])
  await assert.rejects(
    () => relay._toDshRequest({ model: '', messages: [{ role: 'user', content: 'x' }] }),
    /model/,
  )
})

test('folds assistant history into a valid DSH user request', async () => {
  const relay = new DshLlmRelay()
  const request = await relay._toDshRequest({
    model: 'deepseek-flash',
    messages: [
      { role: 'system', content: 'Answer questions about the paper.' },
      { role: 'user', content: 'What is the main contribution?' },
      { role: 'assistant', content: 'It introduces a lightweight segmentation model.' },
      { role: 'user', content: 'What evidence supports that?' },
    ],
  })

  assert.deepEqual(request.messages, [{
    role: 'user',
    content: [{
      type: 'text',
      text: [
        '用户：\nWhat is the main contribution?',
        '助手：\nIt introduces a lightweight segmentation model.',
        '用户：\nWhat evidence supports that?',
      ].join('\n\n'),
    }],
  }])
  assert.equal(request.system, 'Answer questions about the paper.')
})

test('admits original-page images only from the final user message', async () => {
  const admissions = []
  const relay = new DshLlmRelay({
    attachments: {
      async admitPromptContent(content) {
        admissions.push(content)
        return content.map((part) => part.type === 'image'
          ? {
              type: 'image',
              attachment: {
                attachmentId: 'stored-page',
                mediaType: part.mediaType,
                bytes: 1,
                width: 1,
                height: 1,
              },
            }
          : part)
      },
    },
  })
  relay.models = [{ id: 'vision-model', input_modalities: ['text', 'image'] }]

  const request = await relay._toDshRequest({
    model: 'vision-model',
    messages: [{
      role: 'user',
      content: [
        { type: 'text', text: 'Read the attached page.' },
        {
          type: 'image_url',
          image_url: { url: 'data:image/jpeg;base64,AA==' },
        },
      ],
    }],
  })

  assert.equal(admissions.length, 1)
  assert.deepEqual(admissions[0][1], {
    type: 'image',
    mediaType: 'image/jpeg',
    data: 'AA==',
    name: 'page-001.jpg',
  })
  assert.equal(request.messages[0].content[1].type, 'image')
  assert.equal(request.messages[0].content[1].attachment.attachmentId, 'stored-page')
})

test('rejects images outside the current user message', async () => {
  const relay = new DshLlmRelay()
  const image = {
    type: 'image_url',
    image_url: { url: 'data:image/png;base64,AA==' },
  }

  await assert.rejects(
    () => relay._toDshRequest({
      model: 'vision-model',
      messages: [
        { role: 'system', content: [{ type: 'text', text: 'Rules' }, image] },
        { role: 'user', content: 'Question' },
      ],
    }),
    /system 消息不能包含图片/,
  )
  await assert.rejects(
    () => relay._toDshRequest({
      model: 'vision-model',
      messages: [
        { role: 'user', content: [{ type: 'text', text: 'First' }, image] },
        { role: 'user', content: 'Second' },
      ],
    }),
    /最后一条 user 消息/,
  )
})

test('validates image encoding and model vision support', async () => {
  const relay = new DshLlmRelay({
    attachments: { async admitPromptContent(content) { return content } },
  })

  await assert.rejects(
    () => relay._toDshRequest({
      model: 'vision-model',
      messages: [{
        role: 'user',
        content: [{
          type: 'image_url',
          image_url: { url: 'data:image/jpeg;base64,not-base64' },
        }],
      }],
    }),
    /base64 数据无效/,
  )

  relay.models = [{ id: 'text-only', input_modalities: ['text'] }]
  await assert.rejects(
    () => relay._toDshRequest({
      model: 'text-only',
      messages: [{
        role: 'user',
        content: [{
          type: 'image_url',
          image_url: { url: 'data:image/jpeg;base64,AA==' },
        }],
      }],
    }),
    /不支持图片输入/,
  )
})



test('maps a max-token terminal finish to length', async () => {
  const relay = new DshLlmRelay({
    llm: fakeLlm([
      { type: 'text-delta', index: 0, text: 'partial answer' },
      { type: 'finish', reason: { kind: 'max-tokens' } },
    ]),
  })
  const response = await relay._completion({
    model: 'deepseek-flash',
    messages: [{ role: 'user', content: 'hello' }],
  })
  assert.equal(response.choices[0].finish_reason, 'length')
})

test('turns an error terminal finish into an upstream error', async () => {
  const relay = new DshLlmRelay({
    llm: fakeLlm([
      { type: 'text-delta', index: 0, text: 'partial answer' },
      {
        type: 'finish',
        reason: {
          kind: 'error',
          failure: { code: 'RATE_LIMIT', message: 'too many requests' },
        },
      },
    ]),
  })
  await assert.rejects(
    () => relay._completion({
      model: 'deepseek-flash',
      messages: [{ role: 'user', content: 'hello' }],
    }),
    (error) => error.status === 429 && error.code === 'rate_limited',
  )
})
