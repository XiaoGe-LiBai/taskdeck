import { useCallback, useEffect, useState } from 'react'

export type ThemePreference = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

const STORAGE_KEY = 'taskdeck-theme'
const THEME_CHANGE_EVENT = 'taskdeck:theme-change'

export function getStoredTheme(): ThemePreference {
  if (typeof window === 'undefined') return 'system'
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (raw === 'light' || raw === 'dark' || raw === 'system') return raw
  } catch {
    // ignore storage errors
  }
  return 'system'
}

export function resolveTheme(pref: ThemePreference): ResolvedTheme {
  if (pref === 'light' || pref === 'dark') return pref
  if (typeof window === 'undefined' || !window.matchMedia) return 'light'
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function writeThemeAttributes(pref: ThemePreference, resolved: ResolvedTheme): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.setAttribute('data-theme', resolved)
  root.setAttribute('data-theme-pref', pref)
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) {
    meta.setAttribute('content', resolved === 'dark' ? '#141416' : '#F4F2EE')
  }
}

export function applyTheme(pref: ThemePreference, withTransition = false): ResolvedTheme {
  const resolved = resolveTheme(pref)
  if (typeof document === 'undefined') return resolved

  const reduced =
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

  if (!withTransition || reduced) {
    writeThemeAttributes(pref, resolved)
    return resolved
  }

  const root = document.documentElement
  const current = root.getAttribute('data-theme')
  if (current === resolved) {
    writeThemeAttributes(pref, resolved)
    return resolved
  }

  // Use View Transitions API when supported for silky cross-fade without flash
  const docWithVt = document as Document & {
    startViewTransition?: (cb: () => void) => { finished: Promise<void> }
  }
  if (typeof docWithVt.startViewTransition === 'function') {
    docWithVt.startViewTransition(() => {
      writeThemeAttributes(pref, resolved)
    })
    return resolved
  }

  // Fallback: temporary 200ms CSS color/background transition class
  root.classList.add('theme-transitioning')
  writeThemeAttributes(pref, resolved)
  window.setTimeout(() => {
    root.classList.remove('theme-transitioning')
  }, 240)
  return resolved
}

export function useTheme() {
  const [preference, setPreferenceState] = useState<ThemePreference>(() => getStoredTheme())
  const [resolved, setResolved] = useState<ResolvedTheme>(() => resolveTheme(getStoredTheme()))

  const setPreference = useCallback((next: ThemePreference) => {
    setPreferenceState(next)
    try {
      window.localStorage.setItem(STORAGE_KEY, next)
    } catch {
      // ignore storage errors
    }
    const res = applyTheme(next, true)
    setResolved(res)
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(THEME_CHANGE_EVENT, { detail: { pref: next, resolved: res } }))
    }
  }, [])

  const cycleTheme = useCallback(() => {
    setPreference(preference === 'system' ? 'light' : preference === 'light' ? 'dark' : 'system')
  }, [preference, setPreference])

  useEffect(() => {
    setResolved(applyTheme(preference, false))
  }, [preference])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onSync = () => {
      const stored = getStoredTheme()
      setPreferenceState(stored)
      setResolved(resolveTheme(stored))
    }
    window.addEventListener(THEME_CHANGE_EVENT, onSync)

    if (!window.matchMedia) {
      return () => window.removeEventListener(THEME_CHANGE_EVENT, onSync)
    }
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => {
      if (getStoredTheme() === 'system') {
        setResolved(applyTheme('system', true))
      }
    }
    mq.addEventListener('change', onChange)
    return () => {
      window.removeEventListener(THEME_CHANGE_EVENT, onSync)
      mq.removeEventListener('change', onChange)
    }
  }, [])

  return { preference, resolved, setPreference, cycleTheme }
}
