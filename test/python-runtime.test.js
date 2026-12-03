import assert from 'node:assert/strict'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  ensurePythonVenv,
  managedPythonTarget,
  pythonCandidates,
  venvPython,
} from '../lib/python-runtime.js'

test('为常见桌面平台选择正确且带校验值的 Python 包', () => {
  const platforms = [
    ['darwin', 'arm64', 'aarch64-apple-darwin'],
    ['darwin', 'x64', 'x86_64-apple-darwin'],
    ['linux', 'arm64', 'aarch64-unknown-linux-gnu'],
    ['linux', 'x64', 'x86_64-unknown-linux-gnu'],
    ['win32', 'arm64', 'aarch64-pc-windows-msvc'],
    ['win32', 'x64', 'x86_64-pc-windows-msvc'],
  ]
  const checksums = new Set()
  for (const [platform, arch, marker] of platforms) {
    const target = managedPythonTarget(platform, arch)
    assert.match(target.asset, new RegExp(marker.replaceAll('-', '\\-')))
    assert.match(target.sha256, /^[a-f0-9]{64}$/)
    assert.match(target.url, /^https:\/\/github\.com\/astral-sh\/python-build-standalone\//)
    checksums.add(target.sha256)
  }
  assert.equal(checksums.size, platforms.length)
})

test('显式配置的 Python 优先于自动候选', () => {
  const candidates = pythonCandidates({
    configured: '/custom/python3',
    env: { SCITRANS_PYTHON: '/environment/python3', LOCALAPPDATA: 'C:\\Users\\test\\AppData\\Local' },
    platform: 'win32',
  })
  assert.deepEqual(candidates.slice(0, 2), [
    { command: '/custom/python3' },
    { command: '/environment/python3' },
  ])
  assert.equal(candidates.filter((candidate) => candidate.command === 'py').length, 4)
})

test('系统没有 Python 时使用隔离运行时创建虚拟环境', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'scitrans-python-runtime-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const venvRoot = join(root, '.venv')
  const target = venvPython(venvRoot)
  const calls = []
  const managed = join(root, 'runtime', 'python')

  const run = async (command, args) => {
    calls.push([command, ...args])
    if (command === 'broken-python') throw new Error('not found')
    if (command === target) return
    if (command !== managed) throw new Error(`unexpected command: ${command}`)
    if (args[0] === '-m' && args[1] === 'venv') {
      await mkdir(join(venvRoot, 'bin'), { recursive: true })
      await writeFile(target, '')
    }
  }
  const downloadRuntime = async () => {
    calls.push(['download'])
    return managed
  }

  const result = await ensurePythonVenv({
    dataRoot: root,
    venvRoot,
    candidates: [{ command: 'broken-python' }],
    platform: 'darwin',
    arch: 'arm64',
    run,
    downloadRuntime,
  })

  assert.deepEqual(result, { python: target, created: true })
  assert.ok(calls.some((call) => call[0] === 'download'))
  assert.ok(calls.some((call) => call[0] === managed && call.includes('-m') && call.includes('venv')))
})

test('已有可用虚拟环境不会重复下载或创建', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'scitrans-python-existing-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const target = venvPython(root)
  await mkdir(join(root, 'bin'), { recursive: true })
  await writeFile(target, '')

  const result = await ensurePythonVenv({
    dataRoot: root,
    venvRoot: root,
    platform: 'darwin',
    run: async () => {},
    downloadRuntime: async () => {
      throw new Error('must not download')
    },
  })
  assert.deepEqual(result, { python: target, created: false })
})
