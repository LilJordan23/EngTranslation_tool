import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// The frontend always uses the relative path `/api` to access the backend (see plan.md §6.3), and the port only appears in this place.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'VITE_')
  const target = env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000'
  const pluginBuild = mode === 'plugin' ||
    process.env.VITE_PLUGIN_BUILD === '1' ||
    env.VITE_PLUGIN_BUILD === '1'

  return {
    // A DSH plugin is mounted below /scitrans/. Relative asset URLs let the
    // same production bundle work from the plugin route and a static preview.
    base: pluginBuild ? './' : '/',
    // Keep the API prefix in the compiled bundle. Relying only on the shell
    // environment made a normal `vite build` emit `/api`, which points at the
    // DSH app origin instead of this plugin's FastAPI proxy.
    define: {
      'import.meta.env.VITE_PLUGIN_BUILD': JSON.stringify(pluginBuild ? '1' : '0'),
    },
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        // The backend routing prefix is /api (not /api/v1), so rewrite is not performed.
        '/api': {
          target,
          changeOrigin: true,
          // SSE (/api/jobs/{id}/events) cannot be buffered by the proxy, otherwise events will be saved until the connection ends.
          configure: (proxy) => {
            proxy.on('proxyRes', (proxyRes) => {
              if (proxyRes.headers['content-type']?.includes('text/event-stream')) {
                proxyRes.headers['cache-control'] = 'no-cache'
                delete proxyRes.headers['content-encoding']
              }
            })
          },
        },
      },
    },
    build: {
      outDir: pluginBuild ? '../web' : 'dist',
      emptyOutDir: true,
      sourcemap: false,
    },
  }
})
