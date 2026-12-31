import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bell, CheckCheck } from 'lucide-react'
import { useState } from 'react'
import { getStoredToken } from '@/lib/auth'
import { cn, formatTimeShort } from '@/lib/utils'

interface NotificationItem {
  id: number
  kind: string
  title: string
  body: string
  ref_id: string
  read_at: string | null
  created_at: string
}

interface NotificationListResp {
  items: NotificationItem[]
  unread_count: number
}

function authHeaders(): Record<string, string> {
  const token = getStoredToken()
  return token ? { Authorization: `Bearer ${token}` } : {}
}

export function NotificationBell() {
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)

  const query = useQuery({
    queryKey: ['notifications'],
    queryFn: async (): Promise<NotificationListResp> => {
      const resp = await fetch('/api/notifications?limit=20', {
        credentials: 'include',
        headers: authHeaders(),
      })
      if (!resp.ok) return { items: [], unread_count: 0 }
      return (await resp.json()) as NotificationListResp
    },
    staleTime: 30_000,
  })

  const markAllMutation = useMutation({
    mutationFn: async () => {
      await fetch('/api/notifications/read-all', {
        method: 'POST',
        credentials: 'include',
        headers: authHeaders(),
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['notifications'] })
    },
  })

  const markOneMutation = useMutation({
    mutationFn: async (id: number) => {
      await fetch(`/api/notifications/${id}/read`, {
        method: 'POST',
        credentials: 'include',
        headers: authHeaders(),
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['notifications'] })
    },
  })

  const unread = query.data?.unread_count ?? 0
  const items = query.data?.items ?? []

  return (
    <div className="relative">
      <button
        type="button"
        onClick={() => {
          setOpen((v) => !v)
          void query.refetch()
        }}
        className="relative flex size-8 shrink-0 items-center justify-center rounded-full border border-line bg-surface-soft text-ink-muted transition-colors hover:bg-surface hover:text-ink sm:size-9 cursor-pointer"
        title="通知中心"
        aria-label="通知中心"
      >
        <Bell className="size-4" />
        {unread > 0 && (
          <span className="absolute right-1.5 top-1.5 size-2 rounded-full bg-rose ring-2 ring-surface" />
        )}
      </button>

      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div
            style={{ backgroundColor: 'var(--color-modal-surface)' }}
            className="absolute right-0 top-11 z-50 w-80 max-w-[calc(100vw-2rem)] overflow-hidden rounded-[20px] border border-line-strong shadow-[0_18px_48px_-12px_rgba(24,24,27,0.22)]"
          >
            <div className="flex items-center justify-between border-b border-line px-4 py-3">
              <span className="text-xs font-semibold text-ink">
                通知中心 {unread > 0 ? `(${unread} 未读)` : ''}
              </span>
              {unread > 0 && (
                <button
                  type="button"
                  onClick={() => markAllMutation.mutate()}
                  className="inline-flex items-center gap-1 text-[11px] text-ink-muted hover:text-ink cursor-pointer"
                >
                  <CheckCheck className="size-3.5" />
                  全部已读
                </button>
              )}
            </div>

            <div className="max-h-72 overflow-y-auto divide-y divide-line">
              {items.length === 0 ? (
                <div className="px-4 py-8 text-center text-xs text-ink-faint">暂无通知</div>
              ) : (
                items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => {
                      if (!item.read_at) markOneMutation.mutate(item.id)
                    }}
                    className={cn(
                      'w-full px-4 py-3 text-left transition-colors hover:bg-bg/60 cursor-pointer',
                      !item.read_at && 'bg-sage-soft/25',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-medium text-ink">{item.title}</span>
                      {!item.read_at && <span className="size-1.5 shrink-0 rounded-full bg-rose" />}
                    </div>
                    {item.body && (
                      <p className="mt-1 line-clamp-2 text-[11px] leading-relaxed text-ink-muted">
                        {item.body}
                      </p>
                    )}
                    <div className="mt-1 font-mono text-[10px] text-ink-faint">
                      {formatTimeShort(item.created_at)}
                    </div>
                  </button>
                ))
              )}
            </div>
          </div>
        </>
      )}
    </div>
  )
}
