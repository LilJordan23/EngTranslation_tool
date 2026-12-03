import { createReadStream } from 'node:fs'
import { stat } from 'node:fs/promises'
import { extname, join, resolve, sep } from 'node:path'
import http from 'node:http'

const MIME = {
  '.bcmap': 'application/octet-stream',
  '.css': 'text/css; charset=utf-8',
  '.gif': 'image/gif',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.jpeg': 'image/jpeg',
  '.jpg': 'image/jpeg',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.map': 'application/json; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.otf': 'font/otf',
  '.pfb': 'application/octet-stream',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ttc': 'font/collection',
  '.ttf': 'font/ttf',
  '.wasm': 'application/wasm',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
}

export function json(res, status, value, headers = {}) {
  const body = JSON.stringify(value)
  res.writeHead(status, {
    'cache-control': 'no-store',
    'content-length': Buffer.byteLength(body),
    'content-type': 'application/json; charset=utf-8',
    ...headers,
  })
  res.end(body)
}

function relativePath(pathname) {
  try {
    return decodeURIComponent(pathname).replace(/^\/+/, '')
  } catch {
    return null
  }
}

function isInside(root, target) {
  return target === root || target.startsWith(`${root}${sep}`)
}

function parseRange(value, size) {
  const match = /^bytes=(\d*)-(\d*)$/i.exec(String(value || '').trim())
  if (!match || (!match[1] && !match[2])) return null
  let start
  let end
  if (!match[1]) {
    const suffix = Number(match[2])
    if (!Number.isFinite(suffix) || suffix <= 0) return null
    start = Math.max(0, size - suffix)
    end = size - 1
  } else {
    start = Number(match[1])
    end = match[2] ? Number(match[2]) : size - 1
  }
  if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 || start >= size || end < start) {
    return null
  }
  end = Math.min(end, size - 1)
  return { start, end }
}

async function sendFile(req, res, file, { cache }) {
  let info
  try {
    info = await stat(file)
  } catch {
    return false
  }
  if (!info.isFile()) return false

  const type = MIME[extname(file).toLowerCase()] || 'application/octet-stream'
  const range = parseRange(req.headers.range, info.size)
  const headers = {
    'accept-ranges': 'bytes',
    'cache-control': cache,
    'content-type': type,
  }
  if (range) {
    headers['content-range'] = `bytes ${range.start}-${range.end}/${info.size}`
    headers['content-length'] = range.end - range.start + 1
    res.writeHead(206, headers)
    if (req.method !== 'HEAD') createReadStream(file, range).pipe(res)
    else res.end()
    return true
  }

  headers['content-length'] = info.size
  res.writeHead(200, headers)
  if (req.method !== 'HEAD') createReadStream(file).pipe(res)
  else res.end()
  return true
}

export async function serveStatic(req, res, root, pathname) {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    return json(res, 405, { error: 'method not allowed' }, { allow: 'GET, HEAD' })
  }

  const clean = relativePath(pathname)
  if (clean === null) return json(res, 400, { error: 'invalid path' })

  const base = resolve(root)
  const target = resolve(join(base, clean || 'index.html'))
  if (!isInside(base, target)) return json(res, 403, { error: 'forbidden' })

  const cache = clean.startsWith('assets/')
    ? 'public, max-age=31536000, immutable'
    : 'no-cache'
  if (await sendFile(req, res, target, { cache })) return

  // Vite uses relative asset URLs, so only document navigations need the SPA
  // fallback. A missing JS or font should stay a real 404 instead of HTML.
  const looksLikeAsset = extname(clean) !== ''
  if (looksLikeAsset) return json(res, 404, { error: 'not found' })
  await sendFile(req, res, join(base, 'index.html'), { cache: 'no-cache' })
}

export function proxyRequest(req, res, port) {
  const targetPath = String(req.url || '/').replace(/^\/scitrans(?=\/|$)/, '') || '/'
  const headers = { ...req.headers }
  // The browser origin belongs to DSH, while the upstream only trusts its own
  // loopback origin. The DSH route guard has already validated the browser
  // request, so rewrite the upstream authority to the private service.
  headers.host = `127.0.0.1:${port}`
  if (headers.origin) headers.origin = `http://127.0.0.1:${port}`
  if (headers.referer) {
    try {
      const referer = new URL(headers.referer)
      if (referer.pathname.startsWith('/scitrans')) {
        headers.referer = `http://127.0.0.1:${port}${referer.pathname.slice('/scitrans'.length) || '/'}${referer.search}`
      }
    } catch {
      delete headers.referer
    }
  }
  delete headers.connection

  const upstream = http.request({
    host: '127.0.0.1',
    port,
    method: req.method,
    path: targetPath,
    headers,
  }, (upstreamRes) => {
    if (res.destroyed) {
      upstreamRes.destroy()
      return
    }
    const responseHeaders = { ...upstreamRes.headers }
    delete responseHeaders.connection
    if (responseHeaders['content-type']?.includes('text/event-stream')) {
      responseHeaders['cache-control'] = 'no-cache, no-transform'
      responseHeaders['x-accel-buffering'] = 'no'
      delete responseHeaders['content-length']
    }
    res.writeHead(upstreamRes.statusCode || 502, responseHeaders)
    if (res.flushHeaders) res.flushHeaders()
    upstreamRes.pipe(res)
  })

  const abortUpstream = () => {
    if (!upstream.destroyed) upstream.destroy()
  }
  req.once('aborted', abortUpstream)
  res.once('close', abortUpstream)
  upstream.once('error', (error) => {
    if (res.headersSent) {
      res.destroy(error)
      return
    }
    json(res, 502, {
      error: 'SciTrans backend unavailable',
      detail: String(error?.message || error),
    })
  })
  req.pipe(upstream)
}
