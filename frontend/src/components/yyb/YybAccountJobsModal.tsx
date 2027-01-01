import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowLeft,
  CalendarClock,
  Check,
  Copy,
  FileText,
  Play,
  RefreshCw,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  getMyAccountJobLog,
  getMyAccountRunLog,
  listMyAccountJobs,
  listMyAccountRuns,
  runMyAccountJob,
  toggleMyAccountJob,
} from '@/lib/api/sdk.gen'
import type { BoundAccountOut } from '@/lib/api/types.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { copyText } from '@/lib/clipboard'
import { useDialogA11y } from '@/lib/useDialogA11y'
import { cn, formatTimeShort } from '@/lib/utils'

function formatEpoch(sec?: number | null): string {
  if (!sec || sec <= 0) return '从未执行'
  return formatTimeShort(new Date(sec * 1000).toISOString())
}

export function YybAccountJobsModal({
  open,
  account,
  onClose,
}: {
  open: boolean
  account: BoundAccountOut | null
  onClose: () => void
}) {
  const qc = useQueryClient()
  const { push } = useToast()
  const panelRef = useRef<HTMLDivElement | null>(null)
  useDialogA11y(open && Boolean(account), onClose, panelRef)

  const [tab, setTab] = useState<'jobs' | 'runs'>('jobs')
  const [logView, setLogView] = useState<{
    title: string
    log: string
    truncated: boolean
  } | null>(null)
  const [logLoading, setLogLoading] = useState(false)
  const [copiedLog, setCopiedLog] = useState(false)
  const [togglingKey, setTogglingKey] = useState<string | null>(null)
  const [runningKey, setRunningKey] = useState<string | null>(null)

  useEffect(() => {
    if (!open) {
      setLogView(null)
      setTab('jobs')
      setCopiedLog(false)
    }
  }, [open, account?.id])

  const jobsQuery = useQuery({
    queryKey: ['my-account-jobs', account?.id],
    enabled: open && Boolean(account) && tab === 'jobs',
    queryFn: async () =>
      unwrapOrThrow(
        await listMyAccountJobs({
          path: { account_id: account!.id },
        }),
      ),
    retry: false,
  })

  const runsQuery = useQuery({
    queryKey: ['my-account-runs', account?.id],
    enabled: open && Boolean(account) && tab === 'runs',
    queryFn: async () =>
      unwrapOrThrow(
        await listMyAccountRuns({
          path: { account_id: account!.id },
        }),
      ),
    retry: false,
  })

  const toggleMutation = useMutation({
    mutationFn: async (vars: { scriptKey: string; enabled: boolean }) => {
      setTogglingKey(vars.scriptKey)
      return unwrapOrThrow(
        await toggleMyAccountJob({
          path: { account_id: account!.id },
          body: { script_key: vars.scriptKey, enabled: vars.enabled },
        }),
      )
    },
    onSuccess: (res, vars) => {
      push(res.enabled ? `已启用定时任务 (${vars.scriptKey})` : `已暂停定时任务 (${vars.scriptKey})`, 'sage')
      void qc.invalidateQueries({ queryKey: ['my-account-jobs', account?.id] })
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
    onSettled: () => setTogglingKey(null),
  })

  const runMutation = useMutation({
    mutationFn: async (scriptKey: string) => {
      setRunningKey(scriptKey)
      return unwrapOrThrow(
        await runMyAccountJob({
          path: { account_id: account!.id },
          body: { script_key: scriptKey },
        }),
      )
    },
    onSuccess: (res) => {
      push(`已提交立即运行：${res.name || res.script_key}`, 'sage')
      void qc.invalidateQueries({ queryKey: ['my-account-jobs', account?.id] })
      void qc.invalidateQueries({ queryKey: ['my-account-runs', account?.id] })
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
    onSettled: () => setRunningKey(null),
  })

  const openJobLog = async (scriptKey: string, title: string) => {
    if (!account) return
    setLogLoading(true)
    try {
      const res = unwrapOrThrow(
        await getMyAccountJobLog({
          path: { account_id: account.id },
          query: { script_key: scriptKey },
        }),
      )
      setLogView({
        title,
        log: res.log || '(暂无日志输出)',
        truncated: Boolean(res.truncated),
      })
    } catch (err) {
      push(extractApiError(err), 'rose')
    } finally {
      setLogLoading(false)
    }
  }

  const openRunLog = async (logKey: string, scriptKey: string, title: string) => {
    if (!account) return
    setLogLoading(true)
    try {
      const res = unwrapOrThrow(
        await getMyAccountRunLog({
          path: { account_id: account.id },
          body: { log_key: logKey, script_key: scriptKey },
        }),
      )
      setLogView({
        title,
        log: res.log || '(暂无日志输出)',
        truncated: Boolean(res.truncated),
      })
    } catch (err) {
      push(extractApiError(err), 'rose')
    } finally {
      setLogLoading(false)
    }
  }

  if (!open || !account || typeof document === 'undefined') return null

  const activeQuery = tab === 'jobs' ? jobsQuery : runsQuery
  const jobs = jobsQuery.data?.items ?? []
  const runs = runsQuery.data?.items ?? []

  return createPortal(
    <div
      className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label="账号调度与运行日志"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose()
      }}
    >
      <div
        ref={panelRef}
        style={{ backgroundColor: 'var(--color-modal-surface)' }}
        className="motion-modal-panel relative flex max-h-[88dvh] w-full max-w-2xl flex-col overflow-hidden rounded-[24px] border border-line-strong text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-line px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <MonoLabel className="text-ink-faint">ACCOUNT DISPATCH</MonoLabel>
            <h3 className="mt-1 truncate text-base font-semibold text-ink sm:text-lg">
              账号调度 · {account.nickname || account.external_ref}
            </h3>
            <p className="mt-0.5 truncate font-mono text-[11px] text-ink-muted">
              {account.external_ref}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex size-9 shrink-0 items-center justify-center rounded-full border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
            aria-label="关闭"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-line bg-bg/40 px-5 py-3 sm:px-6">
          {logView ? (
            <div className="flex min-w-0 flex-1 items-center gap-2">
              <PillButton size="sm" variant="secondary" onClick={() => setLogView(null)}>
                <ArrowLeft className="size-3.5" />
                返回列表
              </PillButton>
              <span className="truncate text-xs font-semibold text-ink">{logView.title}</span>
            </div>
          ) : (
            <SegmentedControl
              value={tab}
              onChange={(v) => setTab(v)}
              options={[
                { value: 'jobs', label: `托管任务${jobsQuery.data ? ` (${jobs.length})` : ''}` },
                { value: 'runs', label: `运行记录${runsQuery.data ? ` (${runs.length})` : ''}` },
              ]}
            />
          )}

          {logView ? (
            <PillButton
              size="sm"
              variant="secondary"
              onClick={async () => {
                const res = await copyText(logView.log)
                if (res.ok) {
                  setCopiedLog(true)
                  window.setTimeout(() => setCopiedLog(false), 1600)
                  push('已复制脱敏日志', 'sage')
                } else {
                  push('复制失败，请手动选中复制', 'amber')
                }
              }}
            >
              {copiedLog ? <Check className="size-3.5 text-sage" /> : <Copy className="size-3.5" />}
              {copiedLog ? '已复制' : '复制日志'}
            </PillButton>
          ) : (
            <PillButton
              size="sm"
              variant="secondary"
              disabled={activeQuery.isFetching}
              onClick={() => void activeQuery.refetch()}
            >
              <RefreshCw className={cn('size-3.5', activeQuery.isFetching && 'animate-spin')} />
              刷新
            </PillButton>
          )}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 sm:px-6">
          {logLoading ? (
            <div className="space-y-2.5">
              <div className="skeleton-block h-10" />
              <div className="skeleton-block h-44" />
            </div>
          ) : logView ? (
            <div className="flex flex-col gap-2">
              {logView.truncated && (
                <div className="rounded-xl border border-amber/30 bg-amber-soft px-3 py-1.5 text-[11px] text-amber">
                  日志较长，已自动截取末尾 64KB 并完成敏感字段脱敏。
                </div>
              )}
              <pre className="max-h-[48dvh] overflow-auto rounded-2xl border border-line bg-[#141416] p-4 font-mono text-[11px] leading-relaxed text-[#E4E4E7] whitespace-pre-wrap break-all select-text">
                {logView.log}
              </pre>
            </div>
          ) : activeQuery.isLoading ? (
            <div className="space-y-3">
              <div className="skeleton-block h-20" />
              <div className="skeleton-block h-20" />
            </div>
          ) : activeQuery.isError ? (
            <div className="flex items-start gap-2.5 rounded-2xl border border-amber/30 bg-amber-soft p-4 text-xs text-amber">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <div className="font-medium">暂时无法加载该账号的调度信息</div>
                <p className="mt-1 leading-relaxed">{extractApiError(activeQuery.error)}</p>
              </div>
            </div>
          ) : tab === 'jobs' ? (
            jobs.length === 0 ? (
              <div className="rounded-2xl border border-line bg-bg/50 px-4 py-10 text-center text-xs text-ink-muted">
                <CalendarClock className="mx-auto size-6 text-ink-faint" />
                <div className="mt-2 font-medium text-ink">当前容器暂无可调度脚本</div>
                <p className="mt-1 text-ink-faint">
                  请先在应用宝容器中关联青龙面板并同步支持的脚本目录。
                </p>
              </div>
            ) : (
              <div className="flex flex-col gap-2.5">
                {jobs.map((job) => {
                  const isBusy = togglingKey === job.script_key || runningKey === job.script_key
                  return (
                    <div
                      key={job.script_key}
                      className="flex flex-col gap-2.5 rounded-2xl border border-line bg-bg/50 p-3.5 sm:flex-row sm:items-center sm:justify-between"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate text-sm font-semibold text-ink">
                            {job.name}
                          </span>
                          {job.running ? (
                            <Badge tone="amber" dot pulse>
                              运行中
                            </Badge>
                          ) : job.enabled ? (
                            <Badge tone="sage" dot>
                              已启用
                            </Badge>
                          ) : job.provisioned ? (
                            <Badge tone="neutral">已暂停</Badge>
                          ) : (
                            <Badge tone="neutral">未创建</Badge>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-0.5 font-mono text-[11px] text-ink-faint">
                          <span className="truncate">{job.script_key}</span>
                          {job.schedule && <span>Cron: {job.schedule}</span>}
                          <span>最近：{formatEpoch(job.last_execution_at)}</span>
                        </div>
                      </div>

                      <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                        <PillButton
                          size="sm"
                          variant={job.enabled ? 'secondary' : 'primary'}
                          disabled={isBusy}
                          onClick={() =>
                            toggleMutation.mutate({
                              scriptKey: job.script_key,
                              enabled: !job.enabled,
                            })
                          }
                        >
                          {togglingKey === job.script_key
                            ? '处理中…'
                            : job.enabled
                              ? '暂停'
                              : '启用'}
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          disabled={isBusy}
                          onClick={() => runMutation.mutate(job.script_key)}
                        >
                          <Play className="size-3" />
                          {runningKey === job.script_key ? '提交中…' : '运行'}
                        </PillButton>
                        {job.provisioned && (
                          <PillButton
                            size="sm"
                            variant="secondary"
                            onClick={() => void openJobLog(job.script_key, `${job.name} · 最新日志`)}
                          >
                            <FileText className="size-3" />
                            日志
                          </PillButton>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )
          ) : runs.length === 0 ? (
            <div className="rounded-2xl border border-line bg-bg/50 px-4 py-10 text-center text-xs text-ink-muted">
              暂无该账号的历史运行记录。
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {runs.map((run) => (
                <div
                  key={run.log_key}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/50 px-3.5 py-2.5 text-xs"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="truncate font-medium text-ink">
                        {run.name || run.script_key}
                      </span>
                      {run.running ? (
                        <Badge tone="amber" dot pulse>
                          运行中
                        </Badge>
                      ) : (
                        <Badge tone="neutral">{run.status || '已完成'}</Badge>
                      )}
                    </div>
                    <div className="mt-0.5 flex flex-wrap gap-2 font-mono text-[10px] text-ink-faint">
                      <span>{formatEpoch(run.started_at)}</span>
                      {run.size ? <span>{(run.size / 1024).toFixed(1)} KB</span> : null}
                    </div>
                  </div>
                  <PillButton
                    size="sm"
                    variant="secondary"
                    onClick={() =>
                      void openRunLog(
                        run.log_key,
                        run.script_key || '',
                        `${run.name || run.script_key} · ${formatEpoch(run.started_at)}`,
                      )
                    }
                  >
                    <FileText className="size-3" />
                    查看日志
                  </PillButton>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  )
}
