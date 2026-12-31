const TOKEN_STORAGE_KEY = 'td_access_token'
const AUTH_SYNC_CHANNEL = 'td_auth_sync'
const AUTH_SYNC_STORAGE_KEY = 'td_auth_sync_event'

export type AuthSyncEventType = 'login' | 'logout' | 'refresh'

export function getStoredToken(): string | null {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY)
  } catch {
    return null
  }
}

export function setStoredToken(token: string | null): void {
  try {
    if (token) {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token)
    } else {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY)
    }
  } catch {
    // Ignore storage errors in restricted contexts
  }
}

export function broadcastAuthEvent(type: AuthSyncEventType): void {
  try {
    if (typeof BroadcastChannel !== 'undefined') {
      const ch = new BroadcastChannel(AUTH_SYNC_CHANNEL)
      ch.postMessage({ type, ts: Date.now() })
      ch.close()
    }
  } catch {
    // Ignore BroadcastChannel errors
  }
  try {
    window.localStorage.setItem(AUTH_SYNC_STORAGE_KEY, `${type}:${Date.now()}`)
  } catch {
    // Ignore storage errors
  }
}

export function subscribeAuthSync(handler: (type: AuthSyncEventType) => void): () => void {
  let channel: BroadcastChannel | null = null
  try {
    if (typeof BroadcastChannel !== 'undefined') {
      channel = new BroadcastChannel(AUTH_SYNC_CHANNEL)
      channel.onmessage = (ev) => {
        const type = ev.data?.type as AuthSyncEventType | undefined
        if (type === 'login' || type === 'logout' || type === 'refresh') {
          handler(type)
        }
      }
    }
  } catch {
    channel = null
  }

  const onStorage = (ev: StorageEvent) => {
    if (ev.key === AUTH_SYNC_STORAGE_KEY && ev.newValue) {
      const type = ev.newValue.split(':')[0] as AuthSyncEventType
      if (type === 'login' || type === 'logout' || type === 'refresh') {
        handler(type)
      }
    } else if (ev.key === TOKEN_STORAGE_KEY && !ev.newValue) {
      handler('logout')
    }
  }
  window.addEventListener('storage', onStorage)

  return () => {
    window.removeEventListener('storage', onStorage)
    try {
      channel?.close()
    } catch {
      // Ignore
    }
  }
}

export function appendTokenParam(path: string): string {
  const token = getStoredToken()
  if (!token) return path
  const sep = path.includes('?') ? '&' : '?'
  return `${path}${sep}token=${encodeURIComponent(token)}`
}
