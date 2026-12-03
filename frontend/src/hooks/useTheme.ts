import { useEffect, useState } from 'react'

import {
  applyTheme,
  loadThemePreference,
  saveThemePreference,
  type ThemePreference,
} from '../lib/theme'

/**
 * Theme preference: read and write localStorage, and write the effective theme to `<html data-theme>`.
 *
 * The first screen is synchronized before rendering in `main.tsx` (avoid painting light color first and then turning it into dark color), just switch it later here.
 */
export function useTheme(): [ThemePreference, (next: ThemePreference) => void] {
  const [preference, setPreference] = useState<ThemePreference>(loadThemePreference)

  useEffect(() => {
    saveThemePreference(preference)
    applyTheme(preference)
  }, [preference])

  // Only "Follow System" needs to be monitored: the effectiveness of the other four has nothing to do with system preferences.
  useEffect(() => {
    if (preference !== 'system') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const sync = () => applyTheme('system')
    media.addEventListener('change', sync)
    return () => media.removeEventListener('change', sync)
  }, [preference])

  return [preference, setPreference]
}
