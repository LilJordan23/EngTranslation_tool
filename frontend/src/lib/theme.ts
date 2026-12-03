/**
 * Color matching theme: Preference (what the user selected) and effective theme (which set is actually rendered) are two different things.
 *
 * There are five preferences, among which `system` is not a set of color palettes, but a rule of "choose one of the dark and light colors of the system".
 * Here, on the JS side, `system` is parsed into a specific theme and then written into `<html data-theme>`. The advantage is that in CSS
 * Only four palettes are required, and dark is defined only once - otherwise `[data-theme='dark']` and
 * `@media (prefers-color-scheme: dark)` will save one dark color each, and it will start to drift if you change one place and forget the other.
 */

export type ThemePreference = 'system' | 'light' | 'dark' | 'sepia' | 'amber'
export type ResolvedTheme = Exclude<ThemePreference, 'system'>

/** The key name has a version number: when the default value is changed or a theme is abandoned in the future, the old value will not always override the new default value. */
export const THEME_KEY = 'dsh.theme.v1'

export const THEMES: ReadonlyArray<{ value: ThemePreference; label: string }> = [
  { value: 'system', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'sepia', label: '护眼（豆沙绿）' },
  { value: 'amber', label: '暖黄（羊皮纸）' },
]

const DARK_QUERY = '(prefers-color-scheme: dark)'

export function prefersDark(): boolean {
  return typeof window !== 'undefined' && window.matchMedia(DARK_QUERY).matches
}

export function resolveTheme(preference: ThemePreference): ResolvedTheme {
  if (preference === 'system') return prefersDark() ? 'dark' : 'light'
  return preference
}

function isThemePreference(value: unknown): value is ThemePreference {
  return THEMES.some((theme) => theme.value === value)
}

export function loadThemePreference(): ThemePreference {
  try {
    const stored = window.localStorage.getItem(THEME_KEY)
    return isThemePreference(stored) ? stored : 'system'
  } catch {
    // When in privacy mode or disabling storage, localStorage will be thrown directly and just return to the default preference.
    return 'system'
  }
}

export function saveThemePreference(preference: ThemePreference): void {
  try {
    window.localStorage.setItem(THEME_KEY, preference)
  } catch {
    // Failure to save does not affect this use. It will return to the default next time it is opened.
  }
}

/** Set the preference to `<html data-theme>` to return the actual theme in effect. */
export function applyTheme(preference: ThemePreference): ResolvedTheme {
  const resolved = resolveTheme(preference)
  document.documentElement.dataset.theme = resolved
  return resolved
}
