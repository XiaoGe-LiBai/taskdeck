import { useCallback, useEffect, useState } from 'react'

export type RadiusPreset = 'compact' | 'normal' | 'round'
export type DensityPreset = 'compact' | 'normal' | 'spacious'

const RADIUS_KEY = 'taskdeck-ui-radius'
const DENSITY_KEY = 'taskdeck-ui-density'

export function getStoredRadius(): RadiusPreset {
  if (typeof window === 'undefined') return 'normal'
  try {
    const v = window.localStorage.getItem(RADIUS_KEY)
    if (v === 'compact' || v === 'normal' || v === 'round') return v
  } catch {
    // ignore storage errors
  }
  return 'normal'
}

export function getStoredDensity(): DensityPreset {
  if (typeof window === 'undefined') return 'normal'
  try {
    const v = window.localStorage.getItem(DENSITY_KEY)
    if (v === 'compact' || v === 'normal' || v === 'spacious') return v
  } catch {
    // ignore storage errors
  }
  return 'normal'
}

export function applyAppearance(radius: RadiusPreset, density: DensityPreset): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.setAttribute('data-radius', radius)
  root.setAttribute('data-density', density)
}

export function initAppearance(): void {
  applyAppearance(getStoredRadius(), getStoredDensity())
}

const APPEARANCE_EVENT = 'taskdeck:appearance-change'

export function useAppearance() {
  const [radius, setRadiusState] = useState<RadiusPreset>(() => getStoredRadius())
  const [density, setDensityState] = useState<DensityPreset>(() => getStoredDensity())

  const setRadius = useCallback((next: RadiusPreset) => {
    setRadiusState(next)
    try {
      window.localStorage.setItem(RADIUS_KEY, next)
    } catch {
      // ignore
    }
    applyAppearance(next, getStoredDensity())
    window.dispatchEvent(new CustomEvent(APPEARANCE_EVENT))
  }, [])

  const setDensity = useCallback((next: DensityPreset) => {
    setDensityState(next)
    try {
      window.localStorage.setItem(DENSITY_KEY, next)
    } catch {
      // ignore
    }
    applyAppearance(getStoredRadius(), next)
    window.dispatchEvent(new CustomEvent(APPEARANCE_EVENT))
  }, [])

  useEffect(() => {
    applyAppearance(radius, density)
  }, [radius, density])

  useEffect(() => {
    const sync = () => {
      setRadiusState(getStoredRadius())
      setDensityState(getStoredDensity())
    }
    window.addEventListener(APPEARANCE_EVENT, sync)
    return () => window.removeEventListener(APPEARANCE_EVENT, sync)
  }, [])

  return { radius, density, setRadius, setDensity }
}
