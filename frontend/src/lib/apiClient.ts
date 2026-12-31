import type { ErrorResponse } from '@/lib/api/types.gen'
import { client } from '@/lib/api/client.gen'
import { authRefresh } from '@/lib/api/sdk.gen'
import { broadcastAuthEvent, getStoredToken, setStoredToken } from '@/lib/auth'

export type ApiErrorPayload = ErrorResponse

export class ApiError extends Error {
  readonly status?: number
  readonly code: string
  readonly detail?: unknown
  readonly requestId?: string
  readonly retryAfter?: number

  constructor(
    message: string,
    opts?: {
      status?: number
      code?: string
      detail?: unknown
      requestId?: string
      retryAfter?: number
    },
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = opts?.status
    this.code = opts?.code ?? 'API_ERROR'
    this.detail = opts?.detail
    this.requestId = opts?.requestId
    this.retryAfter = opts?.retryAfter
  }
}

const REFRESH_EXCLUDED_PATHS = new Set([
  '/api/auth/login',
  '/api/auth/register',
  '/api/auth/refresh',
  '/api/auth/logout',
])

const requestBackups = new WeakMap<Request, Request>()
let refreshPromise: Promise<string | null | false> | null = null
let configured = false
let unauthorizedHandler: (() => void) | null = null

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler
}

async function runSingleFlightRefresh(): Promise<string | null | false> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const res = await authRefresh({ credentials: 'include' })
        if (!res.error && res.data?.access_token) {
          setStoredToken(res.data.access_token)
          broadcastAuthEvent('refresh')
          return res.data.access_token
        }
        setStoredToken(null)
        return false
      } catch {
        setStoredToken(null)
        return false
      } finally {
        refreshPromise = null
      }
    })()
  }
  return refreshPromise
}

export function initApiClient(): void {
  if (configured) return
  configured = true

  client.setConfig({
    baseUrl: '',
    credentials: 'include',
  })

  client.interceptors.request.use((request) => {
    const token = getStoredToken()
    if (token) {
      request.headers.set('Authorization', `Bearer ${token}`)
    }
    try {
      requestBackups.set(request, request.clone())
    } catch {
      // Ignore if request cannot be cloned
    }
    return request
  })

  client.interceptors.response.use(async (response, request, opts) => {
    if (response.status !== 401) {
      return response
    }

    let pathname = ''
    try {
      pathname = new URL(request.url, window.location.origin).pathname
    } catch {
      pathname = request.url
    }

    if (REFRESH_EXCLUDED_PATHS.has(pathname)) {
      return response
    }

    const refreshed = await runSingleFlightRefresh()
    if (refreshed === false) {
      unauthorizedHandler?.()
      return response
    }

    const backup = requestBackups.get(request)
    const retryReq = backup
      ? backup.clone()
      : new Request(request.url, {
          method: request.method,
          headers: new Headers(request.headers),
          credentials: opts.credentials ?? 'include',
        })

    if (refreshed) {
      retryReq.headers.set('Authorization', `Bearer ${refreshed}`)
    } else {
      retryReq.headers.delete('Authorization')
    }

    const _fetch = opts.fetch ?? globalThis.fetch
    return await _fetch(retryReq)
  })
}

export function parseApiError(
  error: unknown,
  fallback = '请求失败，请稍后重试',
  status?: number,
  retryAfter?: number,
): ApiError {
  if (error instanceof ApiError) {
    if (
      (status !== undefined && error.status === undefined) ||
      (retryAfter !== undefined && error.retryAfter === undefined)
    ) {
      return new ApiError(error.message, {
        status: error.status ?? status,
        code: error.code,
        detail: error.detail,
        requestId: error.requestId,
        retryAfter: error.retryAfter ?? retryAfter,
      })
    }
    return error
  }

  if (typeof error === 'string' && error.trim()) {
    return new ApiError(error, { status, retryAfter })
  }

  if (error && typeof error === 'object') {
    const obj = error as Record<string, unknown>
    const code = typeof obj.code === 'string' && obj.code ? obj.code : 'API_ERROR'
    const requestId = typeof obj.request_id === 'string' && obj.request_id ? obj.request_id : undefined
    const detail = obj.detail

    let message: string | undefined
    if (typeof obj.message === 'string' && obj.message.trim()) {
      message = obj.message
    } else if (typeof obj.detail === 'string' && obj.detail.trim()) {
      message = obj.detail
    }

    if (Array.isArray(obj.detail) && obj.detail.length > 0) {
      const first = obj.detail[0] as Record<string, unknown> | undefined
      const firstMsg = typeof first?.msg === 'string' ? first.msg.trim() : ''
      if (firstMsg) {
        if (!message) {
          message = firstMsg
        } else if (message.trim() !== firstMsg) {
          message = `${message}：${firstMsg}`
        }
      }
    }

    if (error instanceof Error && !message) {
      message = error.message
    }

    return new ApiError(message || fallback, {
      status,
      code,
      detail,
      requestId,
      retryAfter,
    })
  }

  if (error instanceof Error) {
    return new ApiError(error.message || fallback, { status, retryAfter })
  }

  return new ApiError(fallback, { status, retryAfter })
}

export function extractApiError(error: unknown, fallback = '请求失败，请稍后重试'): string {
  return parseApiError(error, fallback).message
}

export function unwrapOrThrow<T>(result: {
  data?: T
  error?: unknown
  response?: Response
}): T {
  if (result.error === undefined && result.data !== undefined) {
    return result.data
  }
  const status = result.response?.status
  const raRaw = result.response?.headers?.get('Retry-After')
  const retryAfter =
    raRaw && /^\d+$/.test(raRaw.trim()) ? Number(raRaw.trim()) : undefined
  throw parseApiError(result.error, '请求失败，请稍后重试', status, retryAfter)
}
