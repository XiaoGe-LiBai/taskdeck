import { useCallback, useEffect, useState } from 'react'

const MASK_KEY = 'taskdeck-admin-mask-sensitive'
const NOTIFY_KEY = 'taskdeck-admin-desktop-notify'
const PREFS_EVENT = 'taskdeck:admin-prefs-change'

export function getStoredMaskSensitive(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem(MASK_KEY) === '1'
  } catch {
    return false
  }
}

export function getStoredDesktopNotify(): boolean {
  if (typeof window === 'undefined') return false
  try {
    return window.localStorage.getItem(NOTIFY_KEY) === '1'
  } catch {
    return false
  }
}

/**
 * Mask sensitive values such as YYB_SERVER account identifiers, wxid, tokens, and long numeric UIDs.
 */
export function maskSensitiveText(raw: string, enabled: boolean): string {
  if (!enabled || !raw) return raw
  let out = raw
  // Mask key=value pairs for YYB_SERVER / token / secret / cookie / key / password
  out = out.replace(
    /\b(YYB_SERVER|QL_TOKEN|TOKEN|SECRET|COOKIE|PASSWORD|AUTH|SESSION)[=:]\s*([^\s,;'"&]+)/gi,
    (_m, k: string, v: string) => {
      const keep = v.length > 6 ? `${v.slice(0, 2)}••••${v.slice(-2)}` : '••••••'
      return `${k}=${keep}`
    },
  )
  // Mask wxid_xxx identifiers
  out = out.replace(/\b(wxid_[a-zA-Z0-9_-]{3})[a-zA-Z0-9_-]+([a-zA-Z0-9_-]{2})\b/g, '$1••••$2')
  // Mask long numeric account IDs (8+ digits)
  out = out.replace(/\b(\d{3})\d{3,}(\d{2})\b/g, '$1••••$2')
  return out
}

export function maskIdentifier(raw: string, enabled: boolean): string {
  if (!enabled || !raw) return raw
  const s = raw.trim()
  if (s.length <= 4) return '••••'
  return `${s.slice(0, 2)}••••${s.slice(-2)}`
}

export function triggerFailureDesktopNotification(title: string, body: string): void {
  if (typeof window === 'undefined' || typeof Notification === 'undefined') return
  if (!getStoredDesktopNotify()) return
  if (Notification.permission !== 'granted') return
  try {
    new Notification(title, {
      body,
      tag: `taskdeck-fail-${Date.now()}`,
      silent: false,
    })
  } catch {
    // Ignore browser notification errors
  }
}

export function useAdminPrefs() {
  const [maskSensitive, setMaskState] = useState<boolean>(() => getStoredMaskSensitive())
  const [desktopNotify, setNotifyState] = useState<boolean>(() => getStoredDesktopNotify())

  const setMaskSensitive = useCallback((next: boolean) => {
    setMaskState(next)
    try {
      window.localStorage.setItem(MASK_KEY, next ? '1' : '0')
    } catch {
      // ignore
    }
    window.dispatchEvent(new CustomEvent(PREFS_EVENT))
  }, [])

  const toggleMaskSensitive = useCallback(() => {
    setMaskSensitive(!getStoredMaskSensitive())
  }, [setMaskSensitive])

  const setDesktopNotify = useCallback(async (next: boolean): Promise<{ ok: boolean; reason?: string }> => {
    if (!next) {
      setNotifyState(false)
      try {
        window.localStorage.setItem(NOTIFY_KEY, '0')
      } catch {
        // ignore
      }
      window.dispatchEvent(new CustomEvent(PREFS_EVENT))
      return { ok: true }
    }

    if (typeof window === 'undefined' || typeof Notification === 'undefined') {
      return { ok: false, reason: '当前浏览器不支持桌面通知（Notification API）' }
    }

    let perm = Notification.permission
    if (perm === 'default') {
      try {
        perm = await Notification.requestPermission()
      } catch {
        return { ok: false, reason: '请求桌面通知权限失败' }
      }
    }
    if (perm !== 'granted') {
      return { ok: false, reason: '桌面通知权限已被拒绝，请在浏览器地址栏设置中允许通知' }
    }

    setNotifyState(true)
    try {
      window.localStorage.setItem(NOTIFY_KEY, '1')
    } catch {
      // ignore
    }
    window.dispatchEvent(new CustomEvent(PREFS_EVENT))
    return { ok: true }
  }, [])

  useEffect(() => {
    const sync = () => {
      setMaskState(getStoredMaskSensitive())
      setNotifyState(getStoredDesktopNotify())
    }
    window.addEventListener(PREFS_EVENT, sync)
    return () => window.removeEventListener(PREFS_EVENT, sync)
  }, [])

  return {
    maskSensitive,
    desktopNotify,
    setMaskSensitive,
    toggleMaskSensitive,
    setDesktopNotify,
  }
}
