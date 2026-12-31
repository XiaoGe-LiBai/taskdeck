import { useEffect, useMemo, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import { ArrowUpRight, Minimize2, Terminal } from 'lucide-react'
import type { JobListResponse, SseTaskRunEvent } from '@/lib/api/types.gen'
import { adminListRuntimeJobs } from '@/lib/api/sdk.gen'
import { triggerFailureDesktopNotification } from '@/features/admin/lib/adminPrefs'
import { unwrapOrThrow } from '@/lib/apiClient'
import { useEventSource, type SseHandlers } from '@/lib/sse'
import { cn } from '@/lib/utils'

/**
 * Admin-only floating running-task widget.
 * - Slides in only when 1+ scheduled job is currently running.
 * - Never obstructs main actions (anchored bottom-left on desktop, above mobile dock on mobile).
 * - Also listens for SSE task_run failures to dispatch admin desktop notifications when enabled.
 */
export function AdminRunningWidget({ enabled }: { enabled: boolean }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [minimized, setMinimized] = useState(false)
  const [nowTs, setNowTs] = useState(() => Date.now())

  const jobsQuery = useQuery({
    queryKey: ['admin-runtime-jobs'],
    enabled,
    queryFn: async () => unwrapOrThrow(await adminListRuntimeJobs()),
    staleTime: 20_000,
  })

  const sseHandlers: SseHandlers = useMemo(
    () => ({
      task_run: (raw) => {
        const ev = raw as SseTaskRunEvent
        qc.setQueryData<JobListResponse>(['admin-runtime-jobs'], (curr) => {
          if (!curr) return curr
          return {
            ...curr,
            items: curr.items.map((job) =>
              job.id === ev.job_id || job.job_key === ev.job_key
                ? {
                    ...job,
                    status: ev.status,
                    last_run_at: ev.finished_at ?? ev.started_at,
                    last_duration_ms: ev.duration_ms ?? job.last_duration_ms,
                    last_summary: ev.summary ?? ev.error_summary ?? job.last_summary,
                  }
                : job,
            ),
          }
        })

        if (ev.status === 'failed') {
          triggerFailureDesktopNotification(
            `TaskDeck 任务失败：${ev.job_key}`,
            ev.error_summary || ev.summary || '请前往调度与日志页面查看详情。',
          )
        }
      },
    }),
    [qc],
  )

  useEventSource({
    url: '/api/runtime/events',
    enabled,
    handlers: sseHandlers,
  })

  const runningJobs = useMemo(
    () => (jobsQuery.data?.items ?? []).filter((j) => j.status === 'running'),
    [jobsQuery.data?.items],
  )

  useEffect(() => {
    if (runningJobs.length === 0) return
    const timer = window.setInterval(() => setNowTs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [runningJobs.length])

  if (!enabled || runningJobs.length === 0) return null

  const primary = runningJobs[0]
  const startedMs = primary.last_run_at ? Date.parse(primary.last_run_at) : NaN
  const elapsedSec = Number.isFinite(startedMs) ? Math.max(0, Math.floor((nowTs - startedMs) / 1000)) : 0

  if (minimized) {
    return (
      <button
        type="button"
        onClick={() => setMinimized(false)}
        className="motion-widget-enter fixed bottom-24 left-4 z-40 inline-flex items-center gap-2 rounded-full border border-amber/30 bg-[#18181B]/95 px-3.5 py-2 text-xs font-medium text-white shadow-xl backdrop-blur-xl transition-transform hover:scale-[1.03] active:scale-[0.98] lg:bottom-6 lg:left-6 cursor-pointer"
        title="展开运行中任务"
      >
        <span className="size-2 rounded-full bg-amber motion-dot-breathe" />
        <span className="font-mono tabular-nums">{runningJobs.length} 运行中</span>
      </button>
    )
  }

  return (
    <div
      className={cn(
        'motion-widget-enter fixed bottom-24 left-4 z-40 w-72 max-w-[calc(100vw-2rem)] rounded-[20px] border border-white/12 bg-[#18181B]/95 p-3.5 text-white shadow-[0_18px_48px_-12px_rgba(0,0,0,0.45)] backdrop-blur-xl lg:bottom-6 lg:left-6',
      )}
      role="status"
      aria-live="polite"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="size-2 rounded-full bg-amber motion-dot-breathe" />
          <span className="font-mono text-[10px] tracking-[0.1em] text-amber-300 uppercase">
            RUNNING · {runningJobs.length}
          </span>
        </div>
        <button
          type="button"
          onClick={() => setMinimized(true)}
          className="rounded-full p-1 text-white/55 transition-colors hover:bg-white/10 hover:text-white cursor-pointer"
          aria-label="收起浮窗"
        >
          <Minimize2 className="size-3.5" />
        </button>
      </div>

      <div className="mt-2 space-y-1.5">
        {runningJobs.slice(0, 2).map((job) => (
          <div
            key={job.id}
            className="flex items-center justify-between gap-2 rounded-xl bg-white/[0.06] px-2.5 py-1.5 text-xs"
          >
            <div className="flex min-w-0 items-center gap-2">
              <Terminal className="size-3.5 shrink-0 text-emerald-400" />
              <span className="truncate font-medium text-white/95">{job.name}</span>
            </div>
            <span className="shrink-0 font-mono text-[10px] tabular-nums text-white/55">
              {elapsedSec > 0 ? `${elapsedSec}s` : 'LIVE'}
            </span>
          </div>
        ))}
      </div>

      <button
        type="button"
        onClick={() => void navigate({ to: '/admin/runtime' as string })}
        className="mt-2.5 inline-flex w-full items-center justify-center gap-1 rounded-full bg-white/10 py-1.5 text-[11px] font-medium text-white/90 transition-colors hover:bg-white/18 cursor-pointer"
      >
        查看实时 SSE 日志
        <ArrowUpRight className="size-3.5" />
      </button>
    </div>
  )
}
