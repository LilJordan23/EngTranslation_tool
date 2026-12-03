import { fileURLToPath } from 'node:url'
import { homedir } from 'node:os'
import { join } from 'node:path'

import { json, proxyRequest, serveStatic } from './http.js'
import { SciTransService } from './service.js'

const PLUGIN_ROOT = fileURLToPath(new URL('../', import.meta.url))
const WEB_ROOT = join(PLUGIN_ROOT, 'web')
const PREFIX = '/scitrans'

export const name = 'scitrans-dsh'

export function apply(ctx, config = {}) {
  const dshHome = process.env.DSH_HOME || join(homedir(), '.dsh')
  const dataRoot = config.dataDir || join(dshHome, 'workspace', 'scitrans')

  ctx.inject(['webServer', 'connection', 'llm', 'attachments'], (scope) => {
    const service = new SciTransService({
      pluginRoot: PLUGIN_ROOT,
      dataRoot,
      config,
      logger: ctx.logger,
      llm: scope.llm,
      attachments: scope.attachments,
    })
    const route = scope.webServer.register({
      kind: 'prefix',
      path: PREFIX,
      handler: async (req, res) => {
        try {
          const rejection = scope.connection?.requestRejection?.(req)
          if (rejection !== undefined && rejection !== null) {
            json(res, rejection, { error: rejection === 401 ? 'unauthorized' : 'forbidden' })
            return
          }

          const url = new URL(req.url || '/', 'http://scitrans.local')
          if (url.pathname === PREFIX) {
            res.writeHead(308, { location: `${PREFIX}/${url.search}` })
            res.end()
            return
          }
          if (url.pathname.startsWith(`${PREFIX}/api/`)) {
            try {
              const state = await service.waitReady()
              if (!state.port) throw new Error('SciTrans backend has no listening port')
              proxyRequest(req, res, state.port)
            } catch (error) {
              json(res, 503, {
                error: 'SciTrans backend is not ready',
                detail: String(error?.message || error),
              })
            }
            return
          }

          const sub = url.pathname.slice(PREFIX.length) || '/'
          await serveStatic(req, res, WEB_ROOT, sub)
        } catch (error) {
          scope.logger?.error?.(error instanceof Error ? error : new Error(String(error)))
          if (!res.headersSent) {
            json(res, 500, { error: String(error?.message || error) })
          } else {
            res.destroy()
          }
        }
      },
    })

    scope.effect(() => {
      void service.start().catch(() => {
        // The route returns the captured startup error to the UI. Logging is
        // inside the service so a failed install is still diagnosable.
      })
      return () => service.stop()
    }, 'scitrans: python service')
    scope.effect(() => () => route(), 'scitrans: web route')
    scope.logger?.info?.(`[scitrans] mounted at ${PREFIX}/`)
  })
}
