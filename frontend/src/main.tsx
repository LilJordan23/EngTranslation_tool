import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import App from './App'
import { applyTheme, loadThemePreference } from './lib/theme'
import 'katex/dist/katex.min.css'
import './styles.css'

const queryTheme = new URLSearchParams(window.location.search).get('theme')
const hostTheme = queryTheme === 'dark' || queryTheme === 'light' ? queryTheme : null

const container = document.getElementById('root')
if (!container) {
  throw new Error('找不到 #root 容器，检查 index.html')
}

// Drop the theme before rendering: If you wait for React to be mounted and then set it up, it will first draw a frame with a light color background and then turn it into a dark color, flashing white.
applyTheme(hostTheme ?? loadThemePreference())

window.addEventListener('message', (event) => {
  if (event.origin !== window.location.origin || event.data?.type !== 'scitrans:theme') return
  if (event.data.theme === 'dark' || event.data.theme === 'light') applyTheme(event.data.theme)
})

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
)

window.parent.postMessage({ type: 'scitrans:ready' }, window.location.origin)
