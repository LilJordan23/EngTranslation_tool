import { createHash, randomUUID } from 'node:crypto'
import { spawn } from 'node:child_process'
import { createWriteStream, existsSync } from 'node:fs'
import { mkdir, readdir, rename, rm } from 'node:fs/promises'
import { once } from 'node:events'
import { join } from 'node:path'

const MINIMUM_PYTHON = [3, 10]
const MAX_COMMAND_OUTPUT = 2 * 1024 * 1024

export const MANAGED_PYTHON = Object.freeze({
  version: '3.12.16',
  release: '20261124',
})

const MANAGED_PYTHON_TARGETS = Object.freeze({
  'darwin-arm64': {
    asset: 'cpython-3.12.16+20261124-aarch64-apple-darwin-install_only.tar.gz',
    sha256: '431b99a9c2cdd37ad9b06e425be0e520d2dbce0552abe454257abef592fe3634',
  },
  'darwin-x64': {
    asset: 'cpython-3.12.16+20261124-x86_64-apple-darwin-install_only.tar.gz',
    sha256: 'ccce24cfd3f56f62561d2c9480fcc567ca3a9bac68450cd73e11aeb631befa1f',
  },
  'linux-arm64': {
    asset: 'cpython-3.12.16+20261124-aarch64-unknown-linux-gnu-install_only.tar.gz',
    sha256: '2e6b3576f96d5b8861e4c265ea6db3d19eb24027bbd6c22f044544989444b20b',
  },
  'linux-x64': {
    asset: 'cpython-3.12.16+20261124-x86_64-unknown-linux-gnu-install_only.tar.gz',
    sha256: '6774c7f49ee21c1723f7ac91961a5bf9f3ee3ae6e4d82ff58bd358958b546461',
  },
  'win32-arm64': {
    asset: 'cpython-3.12.16+20261124-aarch64-pc-windows-msvc-install_only.tar.gz',
    sha256: 'f1c1944f9eb00be38022fcb64fcf7b985e482c0adea3071e06f4201206e1e480',
  },
  'win32-x64': {
    asset: 'cpython-3.12.16+20261124-x86_64-pc-windows-msvc-install_only.tar.gz',
    sha256: '8152ff5b6c6c044ddbbaa3531dda59cb9ce5bd6cb670d4c9ac2e3ab91afa8778',
  },
})

const POSIX_PYTHON_CANDIDATES = [
  '/opt/homebrew/bin/python3.12',
  '/opt/homebrew/opt/python@3.12/bin/python3.12',
  '/opt/homebrew/bin/python3.13',
  '/opt/homebrew/opt/python@3.13/bin/python3.13',
  '/opt/homebrew/bin/python3.11',
  '/opt/homebrew/opt/python@3.11/bin/python3.11',
  '/opt/homebrew/bin/python3.10',
  '/opt/homebrew/opt/python@3.10/bin/python3.10',
  '/usr/local/bin/python3.12',
  '/usr/local/bin/python3.13',
  '/usr/local/bin/python3.11',
  '/usr/local/bin/python3.10',
  'python3.12',
  'python3.13',
  'python3.11',
  'python3.10',
  'python3',
  '/opt/homebrew/bin/python3',
  '/usr/local/bin/python3',
  '/usr/bin/python3',
]

export function managedPythonTarget(platform = process.platform, arch = process.arch) {
  const target = MANAGED_PYTHON_TARGETS[`${platform}-${arch}`]
  if (!target) {
    throw new Error(`暂不支持在当前平台自动准备 Python：${platform}/${arch}`)
  }
  return {
    ...target,
    platform,
    arch,
    url: `https://github.com/astral-sh/python-build-standalone/releases/download/${MANAGED_PYTHON.release}/${assetUrl(target.asset)}`,
  }
}

export function venvPython(venvRoot, platform = process.platform) {
  return platform === 'win32'
    ? join(venvRoot, 'Scripts', 'python.exe')
    : join(venvRoot, 'bin', 'python')
}

export function managedPythonPath(runtimeRoot, platform = process.platform) {
  return platform === 'win32'
    ? join(runtimeRoot, 'python.exe')
    : join(runtimeRoot, 'bin', 'python3')
}

export function pythonCandidates({
  configured,
  env = process.env,
  platform = process.platform,
} = {}) {
  const requested = [configured, env.SCITRANS_PYTHON]
    .filter((value) => typeof value === 'string' && value.trim())
    .map((command) => ({ command: command.trim() }))

  if (platform === 'win32') {
    const localAppData = env.LOCALAPPDATA
    const installed = localAppData
      ? [312, 313, 311, 310].flatMap((version) => [
          join(localAppData, 'Programs', 'Python', `Python${version}`, 'python.exe'),
          join(localAppData, 'Programs', 'Python', `Python${version}-32`, 'python.exe'),
        ])
      : []
    return deduplicate([
      ...requested,
      ...installed.map((command) => ({ command })),
      { command: 'py', args: ['-3.12'] },
      { command: 'py', args: ['-3.13'] },
      { command: 'py', args: ['-3.11'] },
      { command: 'py', args: ['-3.10'] },
      { command: 'python.exe' },
      { command: 'python3.exe' },
      { command: 'python' },
      { command: 'python3' },
    ])
  }

  return deduplicate([
    ...requested,
    ...POSIX_PYTHON_CANDIDATES.map((command) => ({ command })),
  ])
}

export async function runCommand(command, args, { cwd, env, onLine } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      cwd,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    })
    let stderr = ''
    let size = 0
    const consume = (stream, collect) => {
      let pending = ''
      stream.setEncoding('utf8')
      stream.on('data', (chunk) => {
        const text = String(chunk)
        if (size < MAX_COMMAND_OUTPUT) {
          const remaining = MAX_COMMAND_OUTPUT - size
          const kept = text.slice(0, remaining)
          size += Buffer.byteLength(kept)
          if (collect) stderr += kept
        }
        pending += text
        const lines = pending.split(/\r?\n/)
        pending = lines.pop() || ''
        for (const line of lines) if (line.trim()) onLine?.(line)
      })
      stream.on('end', () => {
        if (pending.trim()) onLine?.(pending)
      })
    }
    consume(child.stdout, false)
    consume(child.stderr, true)
    child.once('error', reject)
    child.once('exit', (code, signal) => {
      if (code === 0) {
        resolve()
        return
      }
      const detail = stderr.trim() || `exit code ${code ?? signal ?? 'unknown'}`
      reject(new Error(`${command} exited with ${code ?? signal}: ${detail}`))
    })
  })
}

async function supportedPython(run, candidate) {
  const args = [
    ...(candidate.args || []),
    '-c',
    `import sys; raise SystemExit(sys.version_info < (${MINIMUM_PYTHON.join(', ')}))`,
  ]
  try {
    await run(candidate.command, args)
    return true
  } catch {
    return false
  }
}

async function createVenv(run, basePython, venvRoot) {
  await rm(venvRoot, { recursive: true, force: true }).catch(() => {})
  await run(basePython.command, [...(basePython.args || []), '-m', 'venv', venvRoot])
  const python = { command: venvPython(venvRoot) }
  if (!existsSync(python.command) || !await supportedPython(run, python)) {
    throw new Error(`虚拟环境没有生成可用的 Python：${python.command}`)
  }
  return python.command
}

export async function ensurePythonVenv({
  dataRoot,
  venvRoot,
  configured,
  env = process.env,
  platform = process.platform,
  arch = process.arch,
  run = runCommand,
  log = () => {},
  candidates,
  downloadRuntime = downloadManagedPython,
} = {}) {
  const existing = venvPython(venvRoot, platform)
  if (existsSync(existing) && await supportedPython(run, { command: existing })) {
    return { python: existing, created: false }
  }
  if (existsSync(venvRoot)) {
    await rm(venvRoot, { recursive: true, force: true })
  }

  const failures = []
  const requested = candidates || pythonCandidates({ configured, env, platform })
  for (const candidate of requested) {
    if (!await supportedPython(run, candidate)) continue
    log(`[scitrans] using Python at ${candidate.command}`)
    try {
      return { python: await createVenv(run, candidate, venvRoot), created: true }
    } catch (error) {
      failures.push(`${candidate.command}: ${String(error?.message || error)}`)
      log(`[scitrans] cannot create venv with ${candidate.command}: ${String(error?.message || error)}`)
    }
  }

  if (env.SCITRANS_PYTHON_DOWNLOAD !== '0') {
    log('[scitrans] no usable system Python; preparing an isolated Python runtime')
    try {
      const managed = await downloadRuntime({
        dataRoot,
        platform,
        arch,
        log,
        run,
      })
      const candidate = { command: managed }
      if (await supportedPython(run, candidate)) {
        return { python: await createVenv(run, candidate, venvRoot), created: true }
      }
      failures.push(`${managed}: downloaded interpreter failed its version check`)
    } catch (error) {
      failures.push(`自动下载 Python: ${String(error?.message || error)}`)
    }
  }

  const detail = failures.length ? `\n${failures.slice(-6).join('\n')}` : ''
  throw new Error(
    '无法准备 Python 3.10+ 运行环境。请设置 SCITRANS_PYTHON，检查网络后重试，'
    + `或安装 Python 3.12。${detail}`,
  )
}

export async function downloadManagedPython({
  dataRoot,
  platform = process.platform,
  arch = process.arch,
  log = () => {},
  run = runCommand,
  fetchImpl = fetch,
} = {}) {
  const target = managedPythonTarget(platform, arch)
  const runtimeRoot = join(dataRoot, 'runtime')
  const installRoot = join(runtimeRoot, `cpython-${MANAGED_PYTHON.version}-${platform}-${arch}`)
  const installedPython = managedPythonPath(installRoot, platform)

  if (existsSync(installedPython) && await supportedPython(run, { command: installedPython })) {
    return installedPython
  }
  await rm(installRoot, { recursive: true, force: true }).catch(() => {})
  await mkdir(runtimeRoot, { recursive: true })

  const archive = join(runtimeRoot, `.${target.asset}.${process.pid}.download`)
  const staging = join(runtimeRoot, `.extract-${randomUUID()}`)
  try {
    log(`[scitrans] downloading Python ${MANAGED_PYTHON.version} for ${platform}/${arch}`)
    const digest = await downloadFile(target, archive, { log, fetchImpl })
    if (digest !== target.sha256) {
      throw new Error(`Python 下载校验失败：期望 ${target.sha256}，实际 ${digest}`)
    }

    await mkdir(staging, { recursive: true })
    log('[scitrans] extracting the isolated Python runtime')
    await run('tar', ['-xzf', archive, '-C', staging], {
      onLine: (line) => log(`[python-runtime] ${line}`),
    })
    const payload = await findPythonPayload(staging)
    await rename(payload, installRoot)

    if (!existsSync(installedPython) || !await supportedPython(run, { command: installedPython })) {
      throw new Error(`自动准备的 Python 无法运行：${installedPython}`)
    }
    log(`[scitrans] isolated Python ready at ${installedPython}`)
    return installedPython
  } finally {
    await rm(archive, { force: true }).catch(() => {})
    await rm(staging, { recursive: true, force: true }).catch(() => {})
  }
}

async function findPythonPayload(staging) {
  const entries = await readdir(staging, { withFileTypes: true })
  const payload = entries.find((entry) => entry.isDirectory() && entry.name === 'python')
  if (!payload) {
    throw new Error('Python 压缩包中没有找到预期的 python 目录')
  }
  return join(staging, payload.name)
}

async function downloadFile(target, destination, { log, fetchImpl }) {
  let lastError
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    try {
      const response = await fetchImpl(target.url, {
        redirect: 'follow',
        signal: AbortSignal.timeout(5 * 60_000),
        headers: { 'user-agent': `scitrans-dsh/${MANAGED_PYTHON.version}` },
      })
      if (!response.ok || !response.body) {
        throw new Error(`HTTP ${response.status} ${response.statusText}`)
      }

      const total = Number(response.headers.get('content-length') || 0)
      const hash = createHash('sha256')
      const output = createWriteStream(destination, { flags: 'w' })
      let downloaded = 0
      let nextProgress = 10
      try {
        for await (const chunk of response.body) {
          const buffer = Buffer.from(chunk)
          hash.update(buffer)
          downloaded += buffer.length
          if (!output.write(buffer)) await once(output, 'drain')
          if (total > 0) {
            const percent = Math.floor((downloaded / total) * 100)
            if (percent >= nextProgress) {
              log(`[scitrans] Python download ${Math.min(percent, 100)}%`)
              nextProgress = Math.min(100, Math.floor(percent / 10) * 10 + 10)
            }
          }
        }
        output.end()
        await once(output, 'close')
      } catch (error) {
        output.destroy()
        await once(output, 'close').catch(() => {})
        throw error
      }
      return hash.digest('hex')
    } catch (error) {
      lastError = error
      await rm(destination, { force: true }).catch(() => {})
      if (attempt < 3) {
        log(`[scitrans] Python download attempt ${attempt} failed; retrying`)
        await new Promise((resolve) => setTimeout(resolve, attempt * 1000))
      }
    }
  }
  throw new Error(
    `无法下载 Python 运行时（${target.url}）：${String(lastError?.message || lastError)}`,
  )
}

function assetUrl(asset) {
  return encodeURIComponent(asset)
}

function deduplicate(candidates) {
  const seen = new Set()
  return candidates.filter((candidate) => {
    const key = [candidate.command, ...(candidate.args || [])].join('\0')
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}
