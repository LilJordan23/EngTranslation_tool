/**
 * Model access panel: Prioritize using the current login account in DSH, or you can downgrade to manually filling in the DeepSeek API Key.
 *
 * Three design constraints:
 * - The backend never returns the plaintext key, so the input box is always empty, and only a placeholder text is used to indicate "whether it has been configured";
 * - Writing has merge semantics (field omitted = no change), so you cannot send the `api_key` empty string when only changing the model name;
 * - The ciphertext is bound to the "Windows user at the time of writing" using DPAPI and cannot be unlocked after changing the machine. In this case, the backend will return
 * `api_key_unreadable`, the panel must clearly prompt for refilling, and cannot be quietly treated as "not matched" and let people click save repeatedly.
 *
 * Use one AbortController each for loading and saving: setState is not allowed to be called back after the component is unloaded.
 */

import { useEffect, useMemo, useRef, useState } from 'react'

import { errorMessage, isAbortError } from '../api/client'
import { getHealth } from '../api/health'
import { getModels, getSettings, putSettings, type SettingsPatch } from '../api/settings'
import type { HealthStatus, ModelCatalog, ModelSettings } from '../api/types'

export function SettingsPanel() {
  const [status, setStatus] = useState<ModelSettings | null>(null)
  const [health, setHealth] = useState<HealthStatus | null>(null)
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null)
  const [model, setModel] = useState('')
  const [reasoner, setReasoner] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [cjkPreset, setCjkPreset] = useState('auto')
  const [latinPreset, setLatinPreset] = useState('auto')
  const [cjkFontPath, setCjkFontPath] = useState('')
  const [latinFontPath, setLatinFontPath] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const inFlight = useRef<AbortController | null>(null)

  const applyPayload = (payload: ModelSettings) => {
    setStatus(payload)
    setModel(payload.chat_model)
    setReasoner(payload.reasoner_model)
    setCjkPreset(payload.cjk_font_preset)
    setLatinPreset(payload.latin_font_preset)
    setCjkFontPath(payload.cjk_font_path)
    setLatinFontPath(payload.latin_font_path)
    // Clear the input box after successful saving: the plaintext key will not be saved on the interface, and the backend will not return it.
    setApiKey('')
  }

  useEffect(() => {
    const controller = new AbortController()
    inFlight.current = controller
    getSettings(controller.signal)
      .then(applyPayload)
      .catch((cause: unknown) => {
        if (!isAbortError(cause)) setError(errorMessage(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [])

  //Official model directory: If it cannot be retrieved, it will return to the built-in list without blocking the panel itself.
  useEffect(() => {
    const controller = new AbortController()
    getModels(controller.signal)
      .then(setCatalog)
      .catch(() => undefined)
    return () => controller.abort()
  }, [])

  // The version line is only for reference information: it will not be displayed if it cannot be obtained. It should not cause the entire panel to report an error.
  useEffect(() => {
    const controller = new AbortController()
    getHealth(controller.signal)
      .then(setHealth)
      .catch(() => undefined)
    return () => controller.abort()
  }, [])

  const options = useMemo(() => {
    const base = catalog?.models ?? []
    const known = new Set(base.map((item) => item.id))
    const extras = [model, reasoner]
      .filter((value) => value && !known.has(value))
      .map((id) => ({ id, name: id }))
    return [...base, ...extras]
  }, [catalog, model, reasoner])

  const modelChanged = status !== null && model.trim() !== status.chat_model
  const reasonerChanged = status !== null && reasoner.trim() !== status.reasoner_model
  const fontChanged =
    status !== null &&
    (cjkPreset !== status.cjk_font_preset ||
      latinPreset !== status.latin_font_preset ||
      (cjkPreset === 'custom' && cjkFontPath.trim() !== status.cjk_font_path) ||
      (latinPreset === 'custom' && latinFontPath.trim() !== status.latin_font_path))
  const dshAccount = status?.dsh_account ?? false
  const dirty = (!dshAccount && apiKey.trim() !== '') || modelChanged || reasonerChanged || fontChanged

  const submit = async (patch: SettingsPatch, done: string) => {
    const controller = new AbortController()
    inFlight.current = controller
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      applyPayload(await putSettings(patch, controller.signal))
      // The Key may have just been filled in, and the directory source will change from builtin to api; refresh it easily.
      getModels(controller.signal).then(setCatalog).catch(() => undefined)
      setNotice(done)
    } catch (cause) {
      if (!isAbortError(cause)) setError(errorMessage(cause))
    } finally {
      if (inFlight.current === controller) {
        inFlight.current = null
        setSaving(false)
      }
    }
  }

  const save = () => {
    const patch: SettingsPatch = {}
    //Only send changed fields: an empty string is "cleared" in merge write semantics, and sending it by mistake will erase the existing key.
    if (!dshAccount && apiKey.trim()) patch.api_key = apiKey.trim()
    if (modelChanged) patch.chat_model = model.trim()
    if (reasonerChanged) patch.reasoner_model = reasoner.trim()
    if (fontChanged) {
      patch.cjk_font_preset = cjkPreset
      patch.latin_font_preset = latinPreset
      patch.cjk_font_path = cjkPreset === 'custom' ? cjkFontPath.trim() : ''
      patch.latin_font_path = latinPreset === 'custom' ? latinFontPath.trim() : ''
    }
    return submit(patch, '已保存。新提交的任务立即使用新配置；因缺密钥失败的任务，点它上面的「继续」即可。')
  }

  const clearKey = () => submit({ api_key: '' }, '已清除工作区里的密钥。')

  const configured = status?.api_key_configured ?? false
  const unreadable = !dshAccount && (status?.api_key_unreadable ?? false)
  const hasStoredKey = configured || unreadable

  return (
    <section className="panel">
      <div className="row-between">
        <h2 className="panel-title">模型与排版</h2>
        <span className={dshAccount || configured ? 'chip chip-done' : 'chip'}>
          {dshAccount ? 'DSH 账户' : configured ? '已配置' : '未配置'}
        </span>
      </div>

      {loading ? <p className="muted">正在读取…</p> : null}

      {!loading ? (
        <div className="set-form">
          {dshAccount ? (
            <p className="alert">
              当前使用 DSH 登录账户，模型调用直接使用该账号的余额。
            </p>
          ) : (
            <label className="set-label">
              <span className="muted">API Key（只写不读，留空表示不改动）</span>
              <input
                className="set-input"
                type="password"
                value={apiKey}
                // Browser autofill will stuff the password here, making this field meaningless.
                autoComplete="new-password"
                placeholder={unreadable ? '请重新填写' : configured ? '已保存（本机加密）' : 'sk-...'}
                aria-label="DeepSeek API Key"
                onChange={(event) => {
                  setApiKey(event.target.value)
                  setNotice(null)
                }}
              />
            </label>
          )}

          <label className="set-label">
            <span className="muted">翻译模型（对话、选区、批注解读共用）</span>
            <select
              className="set-input"
              value={model}
              aria-label="翻译模型"
              onChange={(event) => {
                setModel(event.target.value)
                setNotice(null)
              }}
            >
              {options.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}（{item.id}）
                </option>
              ))}
            </select>
          </label>

          <label className="set-label">
            <span className="muted">推理模型（论文工具用，默认与翻译模型相同）</span>
            <select
              className="set-input"
              value={reasoner}
              aria-label="推理模型"
              onChange={(event) => {
                setReasoner(event.target.value)
                setNotice(null)
              }}
            >
              {options.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}（{item.id}）
                </option>
              ))}
            </select>
          </label>

          <label className="set-label">
            <span className="muted">中文字体（只列出本机能真正写入 PDF 的字体）</span>
            <select
              className="set-input"
              value={cjkPreset}
              aria-label="中文字体"
              onChange={(event) => {
                setCjkPreset(event.target.value)
                setNotice(null)
              }}
            >
              {(status?.cjk_font_presets ?? []).map((item) => (
                <option
                  key={item.value}
                  value={item.value}
                  disabled={!item.available && item.value !== cjkPreset}
                  title={item.reason}
                >
                  {item.label}
                  {!item.available && item.value !== cjkPreset ? `（不可用：${item.reason}）` : ''}
                </option>
              ))}
            </select>
          </label>

          {cjkPreset === 'custom' ? (
            <label className="set-label">
              <span className="muted">中文字体文件路径</span>
              <input
                className="set-input"
                value={cjkFontPath}
                placeholder="/Library/Fonts/YourFont.ttf"
                aria-label="中文字体文件路径"
                onChange={(event) => {
                  setCjkFontPath(event.target.value)
                  setNotice(null)
                }}
              />
            </label>
          ) : null}

          <label className="set-label">
            <span className="muted">西文字体（数字、英文和公式外文字）</span>
            <select
              className="set-input"
              value={latinPreset}
              aria-label="西文字体"
              onChange={(event) => {
                setLatinPreset(event.target.value)
                setNotice(null)
              }}
            >
              {(status?.latin_font_presets ?? []).map((item) => (
                <option
                  key={item.value}
                  value={item.value}
                  disabled={!item.available && item.value !== latinPreset}
                  title={item.reason}
                >
                  {item.label}
                  {!item.available && item.value !== latinPreset ? `（不可用：${item.reason}）` : ''}
                </option>
              ))}
            </select>
          </label>

          {latinPreset === 'custom' ? (
            <label className="set-label">
              <span className="muted">西文字体文件路径</span>
              <input
                className="set-input"
                value={latinFontPath}
                placeholder="/Library/Fonts/YourFont.ttf"
                aria-label="西文字体文件路径"
                onChange={(event) => {
                  setLatinFontPath(event.target.value)
                  setNotice(null)
                }}
              />
            </label>
          ) : null}

          {status?.cjk_font_runtime ? (
            <p className="muted">
              {`当前中文实际字体：${status.cjk_font_runtime.name || '不可用'}`}
              {status.cjk_font_runtime.path ? ` · ${status.cjk_font_runtime.path}` : ''}
            </p>
          ) : null}
          {status?.latin_font_runtime ? (
            <p className="muted">
              {`当前西文实际字体：${status.latin_font_runtime.name || '不可用'}`}
              {status.latin_font_runtime.path ? ` · ${status.latin_font_runtime.path}` : ''}
            </p>
          ) : null}

          {catalog ? (
            <p className="muted">
              {catalog.source === 'builtin'
                ? `官方模型目录不可用${catalog.error ? `（${catalog.error.slice(0, 80)}）` : ''}，当前为内置列表。`
                : `模型目录：${catalog.source === 'cache' ? '官方（缓存）' : '官方'} · ${catalog.models.length} 个`}
            </p>
          ) : null}
        </div>
      ) : null}

      <div className="btn-row">
        <button
          type="button"
          className="btn btn-primary"
          disabled={saving || loading || !dirty}
          onClick={save}
        >
          {saving ? '保存中…' : '保存'}
        </button>
        {!dshAccount ? (
          <button
            type="button"
            className="btn"
            disabled={saving || loading || !hasStoredKey}
            onClick={clearKey}
          >
            清除密钥
          </button>
        ) : null}
      </div>

      {unreadable ? (
        <p className="alert alert-warn">
          工作区里的密钥在本机解不开：密文用系统密钥库（Windows DPAPI / macOS 钥匙串）加密，
          绑定写入时的那台机器与账户。换机器后请重新填写一次。
        </p>
      ) : null}
      {status?.cjk_font_runtime.error ? (
        <p className="alert alert-error">{`中文字体：${status.cjk_font_runtime.error}`}</p>
      ) : null}
      {status?.latin_font_runtime.error ? (
        <p className="alert alert-error">{`西文字体：${status.latin_font_runtime.error}`}</p>
      ) : null}
      {[...(status?.cjk_font_runtime.warnings ?? []), ...(status?.latin_font_runtime.warnings ?? [])].map(
        (warning) => (
          <p className="alert alert-warn" key={warning}>
            {warning}
          </p>
        ),
      )}
      {!loading && status && !dshAccount && status.secret_storage === 'plain' ? (
        <p className="alert alert-warn">当前系统没有可用的密钥库，密钥只能明文保存在工作区文件里。</p>
      ) : null}
      {!dshAccount ? (
        <p className="muted">密钥存在工作区 settings.json，换机器需重填；也可用 DEEPSEEK_API_KEY 环境变量。</p>
      ) : null}
      {health ? (
        <p className="muted version-line">
          {`v${health.app_version} · 抽取规则 v${health.algorithm_version} · 提示词 v${health.prompt_version}`}
          {health.frozen
            ? health.build_time
              ? ` · 构建 ${health.build_time.replace('T', ' ').slice(0, 16)}`
              : ' · 构建时间未知'
            : ' · 源码运行'}
        </p>
      ) : null}
      {notice ? <p className="alert">{notice}</p> : null}
      {error ? <p className="alert alert-error">{error}</p> : null}
    </section>
  )
}
