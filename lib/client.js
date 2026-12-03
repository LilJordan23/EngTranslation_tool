window.__ModuleLoader__.load({
  id: 'scitrans-dsh',
  factory: (require) => {
    const React = require('react')
    const h = React.createElement

    const PANEL_ID = 'scitrans'
    const LABEL = 'SciTrans'
    const ROUTE = '/scitrans/'

    function currentTheme() {
      if (typeof document === 'undefined') return 'light'
      const root = document.documentElement
      if (root?.hasAttribute('data-ds-dark-theme') || root?.dataset?.theme === 'dark') return 'dark'
      if (document.body?.hasAttribute?.('data-ds-dark-theme')) return 'dark'
      if (document.querySelector?.('[data-ds-dark-theme]')) return 'dark'
      try {
        const parts = getComputedStyle(document.body).backgroundColor.match(/\d+/g)
        if (parts?.length >= 3) {
          const [r, g, b] = parts.map(Number)
          if (0.2126 * r + 0.7152 * g + 0.0722 * b < 110) return 'dark'
        }
      } catch {
        // The shell may not have painted yet.
      }
      return 'light'
    }

    function SciTransIcon({ size = 16, active = false }) {
      return h(
        'svg',
        {
          width: size,
          height: size,
          viewBox: '0 0 24 24',
          fill: 'none',
          stroke: 'currentColor',
          strokeWidth: active ? 1.8 : 1.6,
          strokeLinecap: 'round',
          strokeLinejoin: 'round',
          'aria-hidden': 'true',
        },
        h('path', { d: 'M6.5 3.5h8.8L19 7.2v13.3H6.5z' }),
        h('path', { d: 'M15 3.8v4h4' }),
        h('path', { d: 'M9 11h7M9 14.5h7M9 18h4.5' }),
        h('path', { d: 'M3.5 7.5v12h11' }),
      )
    }

    function SciTransPanel() {
      const boxRef = React.useRef(null)
      const frameRef = React.useRef(null)
      const initialTheme = React.useRef(currentTheme()).current
      const [theme, setTheme] = React.useState(initialTheme)
      const [availableHeight, setAvailableHeight] = React.useState(0)
      const [ready, setReady] = React.useState(false)

      React.useLayoutEffect(() => {
        const measure = (measuredHeight) => {
          const parent = boxRef.current?.parentElement
          if (!parent) return
          let height = measuredHeight
          if (!Number.isFinite(height)) {
            const rect = parent.getBoundingClientRect()
            const style = getComputedStyle(parent)
            height = rect.height
              - (parseFloat(style.paddingTop) || 0)
              - (parseFloat(style.paddingBottom) || 0)
              - (parseFloat(style.borderTopWidth) || 0)
              - (parseFloat(style.borderBottomWidth) || 0)
          }
          const next = Math.max(0, Math.floor(height || 0))
          setAvailableHeight((current) => current === next ? current : next)
        }
        measure()
        const parent = boxRef.current?.parentElement
        const observer = typeof ResizeObserver === 'function' && parent
          ? new ResizeObserver((entries) => measure(entries[0]?.contentRect.height))
          : null
        observer?.observe(parent)
        const raf = requestAnimationFrame(() => measure())
        const onResize = () => measure()
        window.addEventListener('resize', onResize)
        return () => {
          cancelAnimationFrame(raf)
          observer?.disconnect()
          window.removeEventListener('resize', onResize)
        }
      }, [])

      React.useEffect(() => {
        const observer = new MutationObserver(() => setTheme(currentTheme()))
        observer.observe(document.documentElement, {
          attributes: true,
          attributeFilter: ['data-ds-dark-theme', 'data-theme', 'class'],
          subtree: true,
        })
        return () => observer.disconnect()
      }, [])

      React.useEffect(() => {
        const onMessage = (event) => {
          if (event.source !== frameRef.current?.contentWindow) return
          if (event.data?.type === 'scitrans:ready') setReady(true)
        }
        window.addEventListener('message', onMessage)
        return () => window.removeEventListener('message', onMessage)
      }, [])

      React.useEffect(() => {
        frameRef.current?.contentWindow?.postMessage(
          { type: 'scitrans:theme', theme },
          window.location.origin,
        )
      }, [theme, ready])

      return h(
        'div',
        {
          ref: boxRef,
          style: {
            width: '100%',
            height: availableHeight > 0 ? `${availableHeight}px` : '100%',
            minHeight: 0,
            position: 'relative',
            overflow: 'hidden',
            alignSelf: 'stretch',
            flex: '1 1 auto',
            background: theme === 'dark' ? '#141518' : '#f7f4ee',
          },
        },
        !ready && h('div', {
          style: {
            position: 'absolute',
            zIndex: 1,
            padding: '8px 12px',
            borderRadius: 6,
            color: theme === 'dark' ? '#c9cbd1' : '#5f625f',
            background: theme === 'dark' ? '#24262b' : '#ffffff',
            fontSize: 12,
            boxShadow: '0 2px 10px rgba(0,0,0,.08)',
            pointerEvents: 'none',
          },
        }, '正在准备 SciTrans…'),
        h('iframe', {
          ref: frameRef,
          src: `${ROUTE}?theme=${initialTheme}`,
          title: LABEL,
          allow: 'clipboard-write',
          onLoad: () => {
            setReady(true)
            frameRef.current?.contentWindow?.postMessage(
              { type: 'scitrans:theme', theme },
              window.location.origin,
            )
          },
          style: {
            position: 'absolute',
            inset: 0,
            width: '100%',
            height: '100%',
            border: 0,
            background: theme === 'dark' ? '#141518' : '#f7f4ee',
          },
        }),
      )
    }

    return {
      inject: ['slots'],
      apply(ctx) {
        try {
          ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
            name: 'sidebar.panellist',
            id: PANEL_ID,
            order: 11,
            label: LABEL,
          }, SciTransIcon))
          ctx.slots.inject('main', () => ctx.slots.register({
            name: 'main',
            key: PANEL_ID,
          }, SciTransPanel))
        } catch (error) {
          console.error('[scitrans] client registration failed:', error)
        }
      },
    }
  },
})
