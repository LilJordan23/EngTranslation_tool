import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { createWriteStream } from 'node:fs'
import { mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:net'
import { delimiter, join } from 'node:path'

import { DshLlmRelay } from './dsh-llm-relay.js'
import { ensurePythonVenv } from './python-runtime.js'

const CACHE_DIRECTORIES = new Set([
  '.mypy_cache',
  '.pytest_cache',
  '.ruff_cache',
  '__pycache__',
])

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function run(command, args, { cwd, env, onLine } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      cwd,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let stderr = ''
    const consume = (stream, output) => {
      let pending = ''
      stream.setEncoding('utf8')
      stream.on('data', (chunk) => {
        const text = String(chunk)
        output(text)
        pending += text
        const lines = pending.split(/\r?\n/)
        pending = lines.pop() || ''
        for (const line of lines) if (line.trim()) onLine?.(line)
      })
      stream.on('end', () => {
        if (pending.trim()) onLine?.(pending)
      })
    }
    consume(child.stdout, (text) => { stderr += text })
    consume(child.stderr, (text) => { stderr += text })
    child.once('error', reject)
    child.once('exit', (code, signal) => {
      if (code === 0) resolve()
      else reject(new Error(`${command} exited with ${code ?? signal}: ${stderr.trim()}`))
    })
  })
}

async function removeRuntimeCaches(root) {
  let entries
  try {
    entries = await readdir(root, { withFileTypes: true })
  } catch {
    return
  }

  await Promise.all(entries.map(async (entry) => {
    if (!entry.isDirectory() || entry.isSymbolicLink()) return
    const target = join(root, entry.name)
    if (CACHE_DIRECTORIES.has(entry.name)) {
      await rm(target, { recursive: true, force: true }).catch(() => {})
      return
    }
    await removeRuntimeCaches(target)
  }))
}

async function freePort() {
  return new Promise((resolve, reject) => {
    const server = createServer()
    server.unref()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      const port = typeof address === 'object' && address ? address.port : 0
      server.close((error) => error ? reject(error) : resolve(port))
    })
  })
}

async function health(port, instanceId) {
  try {
    const response = await fetch(`http://127.0.0.1:${port}/api/health`, {
      signal: AbortSignal.timeout(1500),
      headers: { accept: 'application/json' },
    })
    if (!response.ok) return null
    const body = await response.json()
    if (body?.status !== 'ok') return null
    if (body?.instance_id && body.instance_id !== instanceId) return null
    return body
  } catch {
    return null
  }
}

export class SciTransService {
  constructor({ pluginRoot, dataRoot, config = {}, logger, llm, attachments } = {}) {
    this.pluginRoot = pluginRoot
    this.dataRoot = dataRoot
    this.config = config
    this.logger = logger
    this.llm = llm
    this.attachments = attachments
    this.instanceId = randomUUID()
    this.state = 'idle'
    this.error = null
    this.port = null
    this.child = null
    this.relay = null
    this.relayCredentials = null
    this.startPromise = null
    this.logStream = null
    this.stopping = false
    this.venvRoot = join(dataRoot, '.venv')
    this.workspace = join(dataRoot, 'workspace')
    this.logsRoot = join(dataRoot, 'logs')
  }

  snapshot() {
    return {
      state: this.state,
      error: this.error,
      port: this.port,
      instanceId: this.instanceId,
    }
  }

  async start() {
    if (this.state === 'ready') return this.snapshot()
    if (this.startPromise) return this.startPromise
    this.startPromise = this.#start().finally(() => {
      this.startPromise = null
    })
    return this.startPromise
  }

  async #start() {
    this.state = 'starting'
    this.error = null
    try {
      await mkdir(this.dataRoot, { recursive: true })
      await mkdir(this.workspace, { recursive: true })
      await mkdir(this.logsRoot, { recursive: true })
      this.#openLog()
      this.#log(`[scitrans] starting plugin ${this.instanceId}`)

      const python = await this.#ensureVenv()
      await this.#ensureDependencies(python)
      await removeRuntimeCaches(join(this.pluginRoot, 'backend'))
      await removeRuntimeCaches(this.venvRoot)
      this.relay = new DshLlmRelay({ llm: this.llm, attachments: this.attachments })
      this.relayCredentials = await this.relay.start().catch((error) => {
        this.#log('[scitrans] DSH account relay unavailable: ' + String(error?.message || error))
        return null
      })
      if (this.relayCredentials) this.#log('[scitrans] DSH account model access enabled')
      const port = await freePort()
      this.#spawnServer(python, port, this.relayCredentials)

      const deadline = Date.now() + Number(this.config.startupTimeoutMs || 120_000)
      while (Date.now() < deadline) {
        if (this.stopping) throw new Error('SciTrans startup cancelled')
        if (this.child?.exitCode != null) {
          throw new Error(`SciTrans backend exited during startup with code ${this.child.exitCode}`)
        }
        const body = await health(port, this.instanceId)
        if (body) {
          this.port = port
          this.state = 'ready'
          this.#log(`[scitrans] ready on 127.0.0.1:${port} (app ${body.app_version || 'unknown'})`)
          return this.snapshot()
        }
        await sleep(400)
      }
      throw new Error('SciTrans backend did not become healthy in time')
    } catch (error) {
      this.state = 'failed'
      this.error = String(error?.message || error)
      this.#log(`[scitrans] startup failed: ${this.error}`)
      this.logger?.error?.(error instanceof Error ? error : new Error(this.error))
      await Promise.allSettled([this.#terminateChild(), this.#stopRelay()])
      throw error
    }
  }

  async waitReady() {
    if (this.state === 'ready') return this.snapshot()
    if (this.state !== 'starting' && this.state !== 'idle') {
      throw new Error(this.error || `SciTrans is ${this.state}`)
    }
    return this.start()
  }

  async #ensureVenv() {
    const result = await ensurePythonVenv({
      dataRoot: this.dataRoot,
      venvRoot: this.venvRoot,
      configured: this.config.python,
      env: { ...process.env, ...(this.config.env || {}) },
      run: (command, args, options = {}) => run(command, args, {
        ...options,
        onLine: (line) => {
          this.#log(`[python] ${line}`)
          options.onLine?.(line)
        },
      }),
      log: (line) => this.#log(line),
    })
    if (result.created) {
      await rm(join(this.dataRoot, 'requirements.sha256'), { force: true })
    }
    return result.python
  }

  async #ensureDependencies(python) {
    const requirements = join(this.pluginRoot, 'backend', 'requirements.txt')
    const content = await readFile(requirements)
    const digest = createHash('sha256').update(content).digest('hex')
    const marker = join(this.dataRoot, 'requirements.sha256')
    const previous = await readFile(marker, 'utf8').catch(() => '')
    if (previous.trim() === digest) return

    this.#log('[scitrans] installing backend dependencies')
    const env = {
      ...process.env,
      ...(this.config.env || {}),
      PIP_DISABLE_PIP_VERSION_CHECK: '1',
      PIP_NO_CACHE_DIR: '1',
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONUTF8: '1',
    }
    await run(python, [
      '-m', 'pip', 'install',
      '--disable-pip-version-check',
      '--timeout', '120',
      '--retries', '5',
      '-r', requirements,
    ], {
      cwd: join(this.pluginRoot, 'backend'),
      env,
      onLine: (line) => this.#log(`[pip] ${line}`),
    })
    await writeFile(marker, `${digest}\n`, 'utf8')
  }

  #spawnServer(python, port, relayCredentials) {
    const backend = join(this.pluginRoot, 'backend')
    const env = {
      ...process.env,
      ...(this.config.env || {}),
      PATH: `${process.platform === 'win32' ? join(this.venvRoot, 'Scripts') : join(this.venvRoot, 'bin')}${delimiter}${process.env.PATH || ''}`,
      PIP_DISABLE_PIP_VERSION_CHECK: '1',
      PIP_NO_CACHE_DIR: '1',
      PYTHONIOENCODING: 'utf-8',
      PYTHONUNBUFFERED: '1',
      PYTHONUTF8: '1',
      PYTHONDONTWRITEBYTECODE: '1',
      SCITRANS_INSTANCE_ID: this.instanceId,
      SCITRANS_WORKSPACE: this.workspace,
    }
    // Do not let a stale parent environment impersonate the current DSH login.
    delete env.SCITRANS_DSH_ACCOUNT
    delete env.SCITRANS_DSH_LLM_URL
    delete env.SCITRANS_DSH_LLM_TOKEN
    if (relayCredentials) {
      env.SCITRANS_DSH_ACCOUNT = '1'
      env.SCITRANS_DSH_LLM_URL = relayCredentials.url
      env.SCITRANS_DSH_LLM_TOKEN = relayCredentials.token
    }
    this.child = spawn(python, [
      '-m', 'uvicorn', 'app.main:app',
      '--host', '127.0.0.1',
      '--port', String(port),
      '--no-access-log',
    ], {
      cwd: backend,
      detached: process.platform !== 'win32',
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    const pipe = (stream, level) => {
      stream.setEncoding('utf8')
      let pending = ''
      stream.on('data', (chunk) => {
        pending += String(chunk)
        const lines = pending.split(/\r?\n/)
        pending = lines.pop() || ''
        for (const line of lines) if (line.trim()) this.#log(`[${level}] ${line}`)
      })
      stream.on('end', () => {
        if (pending.trim()) this.#log(`[${level}] ${pending}`)
      })
    }
    pipe(this.child.stdout, 'backend')
    pipe(this.child.stderr, 'backend')
    this.child.once('error', (error) => {
      this.error = String(error?.message || error)
      this.state = 'failed'
      this.#log(`[scitrans] process error: ${this.error}`)
    })
    this.child.once('exit', (code, signal) => {
      const expected = this.stopping
      this.child = null
      this.port = null
      if (!expected) {
        this.state = 'failed'
        this.error = `SciTrans backend exited (${code ?? signal ?? 'unknown'})`
        this.#log(`[scitrans] ${this.error}`)
        void this.#stopRelay()
      }
    })
    this.#log(`[scitrans] backend pid=${this.child.pid} port=${port}`)
  }

  #openLog() {
    const day = new Date().toISOString().slice(0, 10)
    const file = join(this.logsRoot, `scitrans-${day}.log`)
    this.logStream = createWriteStream(file, { flags: 'a' })
  }

  #log(line) {
    const message = `${new Date().toISOString()} ${line}\n`
    this.logStream?.write(message)
    if (/failed|error|ready|starting|installing/i.test(line)) {
      this.logger?.info?.(line)
    }
  }

  async #terminateChild() {
    const child = this.child
    if (!child || child.exitCode != null) return
    const stopped = new Promise((resolve) => child.once('exit', resolve))
    try {
      if (process.platform === 'win32') {
        spawn('taskkill', ['/pid', String(child.pid), '/t', '/f'], { stdio: 'ignore' })
      } else {
        process.kill(-child.pid, 'SIGTERM')
      }
    } catch {
      child.kill('SIGTERM')
    }
    const timeout = sleep(4000).then(() => 'timeout')
    if (await Promise.race([stopped, timeout]) === 'timeout' && child.exitCode == null) {
      try {
        if (process.platform !== 'win32') process.kill(-child.pid, 'SIGKILL')
        else child.kill('SIGKILL')
      } catch {
        child.kill('SIGKILL')
      }
      await Promise.race([stopped, sleep(1500)])
    }
  }

  async #stopRelay() {
    const relay = this.relay
    this.relay = null
    this.relayCredentials = null
    if (relay) await relay.stop()
  }

  async stop() {
    if (this.state === 'idle' || this.state === 'stopped') return
    this.stopping = true
    this.#log('[scitrans] stopping backend')
    await this.#terminateChild()
    await this.#stopRelay()
    this.state = 'stopped'
    this.port = null
    await new Promise((resolve) => {
      if (!this.logStream) return resolve()
      this.logStream.end(resolve)
      this.logStream = null
    })
  }
}
