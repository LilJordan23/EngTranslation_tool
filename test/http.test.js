import assert from 'node:assert/strict'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import { proxyRequest, serveStatic } from '../lib/http.js'

async function listen(server) {
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const address = server.address()
  return {
    origin: `http://127.0.0.1:${address.port}`,
    port: address.port,
  }
}

async function close(server) {
  if (!server.listening) return
  await new Promise((resolve, reject) => {
    server.close((error) => error ? reject(error) : resolve())
  })
}

test('proxies prefixed uploads without changing method, body, query or headers', async (t) => {
  let received
  const upstream = createServer((req, res) => {
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => {
      const body = Buffer.concat(chunks)
      received = {
        body,
        headers: req.headers,
        method: req.method,
        url: req.url,
      }
      res.writeHead(201, {
        'content-type': 'application/json',
        'x-upstream-header': 'kept',
      })
      res.end(JSON.stringify({ accepted: body.length }))
    })
  })
  const upstreamAddress = await listen(upstream)
  t.after(() => close(upstream))

  const gateway = createServer((req, res) => proxyRequest(req, res, upstreamAddress.port))
  const gatewayAddress = await listen(gateway)
  t.after(() => close(gateway))

  const upload = Buffer.alloc(96 * 1024, 0x61)
  const response = await fetch(`${gatewayAddress.origin}/scitrans/api/documents?probe=1`, {
    method: 'POST',
    headers: {
      'content-type': 'application/pdf',
      origin: gatewayAddress.origin,
      referer: `${gatewayAddress.origin}/scitrans/`,
      'x-scitrans-test': 'upload',
    },
    body: upload,
  })

  assert.equal(response.status, 201)
  assert.equal(response.headers.get('x-upstream-header'), 'kept')
  assert.deepEqual(await response.json(), { accepted: upload.length })
  assert.equal(received.method, 'POST')
  assert.equal(received.url, '/api/documents?probe=1')
  assert.deepEqual(received.body, upload)
  assert.equal(received.headers['content-type'], 'application/pdf')
  assert.equal(received.headers['x-scitrans-test'], 'upload')
  assert.equal(received.headers.host, `127.0.0.1:${upstreamAddress.port}`)
  assert.equal(received.headers.origin, `http://127.0.0.1:${upstreamAddress.port}`)
  assert.equal(received.headers.referer, `http://127.0.0.1:${upstreamAddress.port}/`)
})

test('streams SSE headers and the first event before the upstream response ends', async (t) => {
  const upstream = createServer((_req, res) => {
    res.writeHead(200, {
      'cache-control': 'public, max-age=60',
      'content-type': 'text/event-stream; charset=utf-8',
    })
    res.flushHeaders()
    res.write('data: {"stage":"extract"}\n\n')
    setTimeout(() => {
      res.end('data: {"stage":"done"}\n\n')
    }, 250)
  })
  const upstreamAddress = await listen(upstream)
  t.after(() => close(upstream))

  const gateway = createServer((req, res) => proxyRequest(req, res, upstreamAddress.port))
  const gatewayAddress = await listen(gateway)
  t.after(() => close(gateway))

  const response = await fetch(`${gatewayAddress.origin}/scitrans/api/jobs/example/events`)
  assert.equal(response.status, 200)
  assert.match(response.headers.get('content-type'), /^text\/event-stream/)
  assert.equal(response.headers.get('cache-control'), 'no-cache, no-transform')
  assert.equal(response.headers.get('x-accel-buffering'), 'no')
  assert.equal(response.headers.get('content-length'), null)

  const reader = response.body.getReader()
  const first = await Promise.race([
    reader.read(),
    new Promise((resolve) => setTimeout(() => resolve(null), 150)),
  ])
  assert.ok(first, 'the first SSE event was buffered until the response ended')
  assert.match(new TextDecoder().decode(first.value), /"stage":"extract"/)
  await reader.cancel()
})

test('serves plugin pages, assets and PDF ranges from the web root', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'scitrans-web-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  await mkdir(join(root, 'assets'))
  await writeFile(join(root, 'index.html'), '<div id="root">SciTrans</div>')
  await writeFile(join(root, 'assets', 'app.js'), 'console.log("ok")')
  const pdf = Buffer.from(Array.from({ length: 256 }, (_, index) => index % 251))
  await writeFile(join(root, 'paper.pdf'), pdf)

  const server = createServer((req, res) => {
    const pathname = new URL(req.url || '/', 'http://scitrans.local').pathname
    const sub = pathname.slice('/scitrans'.length) || '/'
    void serveStatic(req, res, root, sub)
  })
  const address = await listen(server)
  t.after(() => close(server))

  const page = await fetch(`${address.origin}/scitrans/`)
  assert.equal(page.status, 200)
  assert.match(await page.text(), /SciTrans/)
  assert.match(page.headers.get('content-type'), /^text\/html/)

  const asset = await fetch(`${address.origin}/scitrans/assets/app.js`)
  assert.equal(asset.status, 200)
  assert.equal(await asset.text(), 'console.log("ok")')
  assert.match(asset.headers.get('content-type'), /^text\/javascript/)
  assert.match(asset.headers.get('cache-control'), /immutable/)

  const range = await fetch(`${address.origin}/scitrans/paper.pdf`, {
    headers: { range: 'bytes=10-19' },
  })
  assert.equal(range.status, 206)
  assert.deepEqual(Buffer.from(await range.arrayBuffer()), pdf.subarray(10, 20))
  assert.equal(range.headers.get('content-range'), `bytes 10-19/${pdf.length}`)
  assert.equal(range.headers.get('accept-ranges'), 'bytes')
})
