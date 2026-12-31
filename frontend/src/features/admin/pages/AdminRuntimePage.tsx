import { Fragment, useEffect, useMemo, useState } from 'react'
import type {
  JobListResponse,
  LogEntry,
  SseLogEvent,
  SseNotificationEvent,
  SseTaskRunEvent,
} from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Bell,
  BellOff,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  Play,
  Power,
  RefreshCw,
} from 'lucide-react'
import {
  adminListAuditLogs,
  adminListRuntimeJobs,
  adminListRuntimeLogs,
  adminListTaskRuns,
  adminRunRuntimeJob,
  adminToggleRuntimeJob,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl, type SegmentedOption } from '@/components/ui/SegmentedControl'
import { SseLogViewer, type SseLogLine } from '@/components/ui/SseLogViewer'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { useEventSource, type SseHandlers } from '@/lib/sse'
import { formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import { maskSensitiveText, useAdminPrefs } from '@/features/admin/lib/adminPrefs'
import {
  ADMIN_SELECT_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  PaginationBar,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'
import { formatDurationMs, formatJsonSummary } from '@/features/admin/components/UnitHelpers'

type RuntimeSection = 'jobs_sse' | 'runs' | 'audit'

const SECTION_OPTIONS: ReadonlyArray<SegmentedOption<RuntimeSection>> = [
  { value: 'jobs_sse', label: '任务与实时日志' },
  { value: 'runs', label: '执行历史' },
  { value: 'audit', label: '操作审计' },
]

export function AdminRuntimePage() {
  return (
    <AdminLayout
      title="调度与日志"
      description="触发与启停调度任务、订阅实时 SSE 运行流 (/api/runtime/events)，以及检索 task_runs 与审计日志。"
    >
      <AdminRuntimeContent />
    </AdminLayout>
  )
}

function AdminRuntimeContent() {
  const qc = useQueryClient()
  const { push } = useToast()
  const { maskSensitive, toggleMaskSensitive, desktopNotify, setDesktopNotify } = useAdminPrefs()
  const [section, setSection] = useState<RuntimeSection>('jobs_sse')

  // Live SSE console state
  const [streamEnabled, setStreamEnabled] = useState(true)
  const [channelFilter, setChannelFilter] = useState('all')
  const [levelFilter, setLevelFilter] = useState('all')
  const [liveLogs, setLiveLogs] = useState<LogEntry[]>([])

  // Task runs filters & pagination
  const [runJobKeyInput, setRunJobKeyInput] = useState('')
  const [runJobKey, setRunJobKey] = useState('')
  const [runStatus, setRunStatus] = useState('')
  const [runPage, setRunPage] = useState(1)
  const runSize = 20

  // Audit logs filters & pagination
  const [auditActionInput, setAuditActionInput] = useState('')
  const [auditTargetInput, setAuditTargetInput] = useState('')
  const [auditReqInput, setAuditReqInput] = useState('')
  const [auditAction, setAuditAction] = useState('')
  const [auditTargetType, setAuditTargetType] = useState('')
  const [auditRequestId, setAuditRequestId] = useState('')
  const [auditPage, setAuditPage] = useState(1)
  const [expandedAuditId, setExpandedAuditId] = useState<number | null>(null)
  const auditSize = 20

  const jobsQuery = useQuery({
    queryKey: ['admin-runtime-jobs'],
    queryFn: async () => unwrapOrThrow(await adminListRuntimeJobs()),
  })

  const logsSeedQuery = useQuery({
    queryKey: ['admin-runtime-logs-seed'],
    queryFn: async () => unwrapOrThrow(await adminListRuntimeLogs({ query: { limit: 100 } })),
  })

  useEffect(() => {
    if (!logsSeedQuery.data?.items) return
    setLiveLogs((prev) => {
      const seen = new Set(prev.map((l) => l.id))
      const merged = [...logsSeedQuery.data.items.filter((l) => !seen.has(l.id)), ...prev]
      merged.sort((a, b) => a.id - b.id)
      return merged.slice(-250)
    })
  }, [logsSeedQuery.data])

  const runsQuery = useQuery({
    queryKey: ['admin-task-runs', runPage, runSize, runJobKey, runStatus],
    enabled: section === 'runs',
    queryFn: async () =>
      unwrapOrThrow(
        await adminListTaskRuns({
          query: {
            page: runPage,
            size: runSize,
            job_key: runJobKey || undefined,
            status: runStatus || undefined,
          },
        }),
      ),
  })

  const auditQuery = useQuery({
    queryKey: ['admin-audit-logs', auditPage, auditSize, auditAction, auditTargetType, auditRequestId],
    enabled: section === 'audit',
    queryFn: async () =>
      unwrapOrThrow(
        await adminListAuditLogs({
          query: {
            page: auditPage,
            size: auditSize,
            action: auditAction || undefined,
            target_type: auditTargetType || undefined,
            request_id: auditRequestId || undefined,
          },
        }),
      ),
  })

  const sseHandlers: SseHandlers = useMemo(
    () => ({
      log: (raw) => {
        const ev = raw as SseLogEvent
        setLiveLogs((prev) => {
          if (prev.some((item) => item.id === ev.id)) return prev
          const next: LogEntry = {
            id: ev.id,
            job_id: ev.job_id ?? null,
            job_key: ev.job_key,
            level: ev.level,
            channel: ev.channel,
            message: ev.message,
            created_at: ev.created_at,
          }
          return [...prev.slice(-249), next]
        })
      },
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
        if (ev.status !== 'running') {
          void qc.invalidateQueries({ queryKey: ['admin-task-runs'] })
        }
      },
      notification: (raw) => {
        const ev = raw as SseNotificationEvent
        const tone =
          ev.level === 'success'
            ? 'sage'
            : ev.level === 'warning'
              ? 'amber'
              : ev.level === 'error'
                ? 'rose'
                : 'neutral'
        push(ev.title, tone, ev.message)
      },
    }),
    [qc, push],
  )

  const sse = useEventSource({
    url: '/api/runtime/events',
    enabled: streamEnabled,
    handlers: sseHandlers,
  })

  const filteredLogs: SseLogLine[] = useMemo(() => {
    return liveLogs
      .filter((line) => {
        if (channelFilter !== 'all' && line.channel.toLowerCase() !== channelFilter) return false
        if (levelFilter !== 'all' && line.level.toUpperCase() !== levelFilter) return false
        return true
      })
      .map((l) => ({
        id: l.id,
        level: l.level,
        channel: l.channel,
        sublabel: l.job_key,
        message: l.message,
        created_at: l.created_at,
      }))
  }, [liveLogs, channelFilter, levelFilter])

  const runJobMutation = useMutation({
    mutationFn: async (jobId: number) =>
      unwrapOrThrow(await adminRunRuntimeJob({ path: { job_id: jobId } })),
    onSuccess: (res) => {
      push(res.message, res.ok === false ? 'amber' : 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-runtime-jobs'] })
      void qc.invalidateQueries({ queryKey: ['admin-task-runs'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const toggleJobMutation = useMutation({
    mutationFn: async (jobId: number) =>
      unwrapOrThrow(await adminToggleRuntimeJob({ path: { job_id: jobId }, body: {} })),
    onSuccess: (job) => {
      push(`任务 ${job.name} 已${job.enabled ? '启用' : '停用'}`, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-runtime-jobs'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  return (
    <>
      <AdminHeaderActions>
        <SegmentedControl options={SECTION_OPTIONS} value={section} onChange={setSection} />
      </AdminHeaderActions>
      {section === 'jobs_sse' && (
        <div className="flex flex-col gap-5">
          {/* Runtime Jobs */}
          <Card>
            <CardHeaderMeta
              eyebrow="SCHEDULER JOBS"
              title="调度任务列表"
              right={
                <div className="flex items-center gap-2">
                  {jobsQuery.data && (
                    <StatusBadge
                      status={jobsQuery.data.scheduler_status}
                      label={`SCHEDULER: ${jobsQuery.data.scheduler_status.toUpperCase()} (${jobsQuery.data.active_count})`}
                    />
                  )}
                  <PillButton
                    size="sm"
                    variant="secondary"
                    onClick={() => void jobsQuery.refetch()}
                  >
                    <RefreshCw className="size-3.5" />
                    刷新
                  </PillButton>
                </div>
              }
            />

            {jobsQuery.isLoading ? (
              <div className="mt-4">
                <AdminListSkeleton rows={3} />
              </div>
            ) : jobsQuery.isError ? (
              <div className="mt-4">
                <AdminErrorCard
                  title="无法加载调度任务"
                  message={extractApiError(jobsQuery.error)}
                  onRetry={() => jobsQuery.refetch()}
                />
              </div>
            ) : (jobsQuery.data?.items.length ?? 0) === 0 ? (
              <div className="mt-4">
                <EmptyState
                  icon={<Power className="size-5" />}
                  code="NO JOBS"
                  title="暂无调度任务"
                  description="后端初始化后会自动注册清理与集成同步任务。"
                />
              </div>
            ) : (
              <>
                <div className="mt-4 hidden overflow-x-auto md:block">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line text-xs text-ink-muted">
                        <th className="pb-2.5 pr-4 font-medium">任务 / Key</th>
                        <th className="pb-2.5 pr-4 font-medium">Cron / 通道</th>
                        <th className="pb-2.5 pr-4 font-medium">状态</th>
                        <th className="pb-2.5 pr-4 font-medium">最近运行与摘要</th>
                        <th className="pb-2.5 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {jobsQuery.data?.items.map((job) => (
                        <tr key={job.id}>
                          <td className="py-3 pr-4">
                            <div className="font-medium text-ink">{job.name}</div>
                            <div className="font-mono text-xs text-ink-faint">{job.job_key}</div>
                          </td>
                          <td className="py-3 pr-4 text-xs">
                            <div className="font-mono text-ink">{job.cron_expr}</div>
                            <Badge tone="neutral" className="mt-1">
                              {job.channel}
                            </Badge>
                          </td>
                          <td className="py-3 pr-4">
                            <div className="flex flex-wrap gap-1.5">
                              <StatusBadge status={job.status} />
                              <StatusBadge
                                status={job.enabled ? 'enabled' : 'disabled'}
                                label={job.enabled ? 'ON' : 'OFF'}
                              />
                            </div>
                          </td>
                          <td className="py-3 pr-4 text-xs">
                            <div className="font-mono text-ink-muted">
                              {formatTimeShort(job.last_run_at)} ·{' '}
                              {formatDurationMs(job.last_duration_ms)}
                            </div>
                            <div className="mt-0.5 max-w-xs truncate text-ink-faint">
                              {job.last_summary || '—'}
                            </div>
                          </td>
                          <td className="py-3">
                            <div className="flex justify-end gap-1.5">
                              <PillButton
                                size="sm"
                                variant="secondary"
                                disabled={runJobMutation.isPending}
                                onClick={() => runJobMutation.mutate(job.id)}
                              >
                                <Play className="size-3.5" />
                                执行
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant={job.enabled ? 'amber' : 'sage'}
                                disabled={toggleJobMutation.isPending}
                                onClick={() => toggleJobMutation.mutate(job.id)}
                              >
                                {job.enabled ? '停用' : '启用'}
                              </PillButton>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="mt-4 flex flex-col gap-3 md:hidden">
                  {jobsQuery.data?.items.map((job) => (
                    <div
                      key={job.id}
                      className="rounded-2xl border border-line bg-white/80 p-3.5"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="truncate font-semibold text-ink">{job.name}</div>
                          <div className="font-mono text-[11px] text-ink-faint">
                            {job.job_key} · {job.cron_expr}
                          </div>
                        </div>
                        <StatusBadge status={job.status} />
                      </div>
                      {job.last_summary && (
                        <p className="mt-2 text-xs text-ink-muted">{job.last_summary}</p>
                      )}
                      <div className="mt-3 flex flex-wrap gap-2">
                        <PillButton
                          size="sm"
                          variant="secondary"
                          disabled={runJobMutation.isPending}
                          onClick={() => runJobMutation.mutate(job.id)}
                        >
                          立即执行
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant={job.enabled ? 'amber' : 'sage'}
                          disabled={toggleJobMutation.isPending}
                          onClick={() => toggleJobMutation.mutate(job.id)}
                        >
                          {job.enabled ? '停用' : '启用'}
                        </PillButton>
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </Card>

          {/* Live SSE Console */}
          <Card>
            <CardHeaderMeta
              eyebrow="SSE STREAM · /api/runtime/events"
              title="实时运行日志流"
              right={
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      toggleMaskSensitive()
                      push(maskSensitive ? '已关闭敏感变量脱敏' : '已开启敏感变量脱敏', 'sage')
                    }}
                    className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors cursor-pointer ${
                      maskSensitive
                        ? 'border-violet/30 bg-violet-soft text-violet'
                        : 'border-line bg-bg/70 text-ink-muted hover:text-ink'
                    }`}
                    title="按需掩码 YYB_SERVER / Token / UID 等敏感标识"
                  >
                    {maskSensitive ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                    <span>{maskSensitive ? '脱敏已开' : '敏感脱敏'}</span>
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      const res = await setDesktopNotify(!desktopNotify)
                      if (res.ok) {
                        push(desktopNotify ? '已关闭任务失败桌面通知' : '已开启任务失败桌面通知', 'sage')
                      } else {
                        push(res.reason || '无法开启桌面通知', 'amber')
                      }
                    }}
                    className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors cursor-pointer ${
                      desktopNotify
                        ? 'border-sage/30 bg-sage-soft text-sage'
                        : 'border-line bg-bg/70 text-ink-muted hover:text-ink'
                    }`}
                    title="任务失败时发送浏览器桌面通知（仅管理员）"
                  >
                    {desktopNotify ? <Bell className="size-3.5" /> : <BellOff className="size-3.5" />}
                    <span>{desktopNotify ? '失败通知已开' : '失败桌面通知'}</span>
                  </button>
                </div>
              }
            />

            <SseLogViewer
              className="mt-4"
              logs={filteredLogs}
              sseState={sse.state}
              retryCount={sse.retryCount}
              streamEnabled={streamEnabled}
              onToggleStream={() => setStreamEnabled((prev) => !prev)}
              onReconnect={sse.reconnect}
              onRestFallback={() => void logsSeedQuery.refetch()}
              restLoading={logsSeedQuery.isFetching}
              onClear={() => setLiveLogs([])}
              maskMessage={(msg) => maskSensitiveText(msg, maskSensitive)}
              emptyText={logsSeedQuery.isLoading ? '正在加载历史日志...' : '暂无匹配日志，等待实时事件...'}
              toolbarLeft={
                <>
                  <select
                    aria-label="日志通道过滤"
                    className="h-8 rounded-full border border-line-strong bg-surface px-3 text-xs text-ink outline-none"
                    value={channelFilter}
                    onChange={(e) => setChannelFilter(e.target.value)}
                  >
                    <option value="all">全部通道</option>
                    <option value="system">system</option>
                    <option value="qinglong">qinglong</option>
                    <option value="daidai">daidai</option>
                    <option value="yyb">yyb</option>
                  </select>
                  <select
                    aria-label="日志级别过滤"
                    className="h-8 rounded-full border border-line-strong bg-surface px-3 text-xs text-ink outline-none"
                    value={levelFilter}
                    onChange={(e) => setLevelFilter(e.target.value)}
                  >
                    <option value="all">全部级别</option>
                    <option value="INFO">INFO</option>
                    <option value="OK">OK</option>
                    <option value="WARN">WARN</option>
                    <option value="ERR">ERR</option>
                  </select>
                </>
              }
            />
          </Card>
        </div>
      )}

      {section === 'runs' && (
        <div className="flex flex-col gap-4">
          <Card className="p-4">
            <form
              className="grid gap-3 sm:grid-cols-12"
              onSubmit={(ev) => {
                ev.preventDefault()
                setRunPage(1)
                setRunJobKey(runJobKeyInput.trim())
              }}
            >
              <div className="sm:col-span-6">
                <Input
                  value={runJobKeyInput}
                  onChange={(e) => setRunJobKeyInput(e.target.value)}
                  placeholder="按 job_key 精确筛选 (例如 vip_cleanup)..."
                />
              </div>
              <div className="sm:col-span-4">
                <select
                  aria-label="运行状态"
                  className={ADMIN_SELECT_CLASS}
                  value={runStatus}
                  onChange={(e) => {
                    setRunStatus(e.target.value)
                    setRunPage(1)
                  }}
                >
                  <option value="">全部状态</option>
                  <option value="running">running</option>
                  <option value="success">success</option>
                  <option value="failed">failed</option>
                  <option value="skipped">skipped</option>
                </select>
              </div>
              <div className="sm:col-span-2">
                <PillButton type="submit" className="w-full">
                  查询
                </PillButton>
              </div>
            </form>
          </Card>

          {runsQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : runsQuery.isError ? (
            <AdminErrorCard
              title="无法加载任务执行历史"
              message={extractApiError(runsQuery.error)}
              onRetry={() => runsQuery.refetch()}
            />
          ) : (runsQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<RefreshCw className="size-5" />}
              code="EMPTY RUNS"
              title="暂无任务执行记录"
              description="触发任务或等待定时调度运行后，执行记录将在此展示。"
            />
          ) : (
            <>
              <Card className="hidden overflow-hidden p-0 md:block">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                        <th className="px-4 py-3 font-medium">Run / 任务</th>
                        <th className="px-4 py-3 font-medium">触发方式</th>
                        <th className="px-4 py-3 font-medium">状态</th>
                        <th className="px-4 py-3 font-medium">耗时 / 开始时间</th>
                        <th className="px-4 py-3 font-medium">输出与错误摘要</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {runsQuery.data?.items.map((run) => (
                        <tr key={run.id}>
                          <td className="px-4 py-3 font-mono text-xs">
                            <span className="text-ink-faint">#{run.id} </span>
                            <span className="font-semibold text-ink">{run.job_key}</span>
                          </td>
                          <td className="px-4 py-3 text-xs">
                            <Badge tone="neutral">{run.trigger_type}</Badge>
                            <div className="mt-1 font-mono text-[11px] text-ink-faint">
                              {run.triggered_by || 'system'}
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <StatusBadge status={run.status} />
                          </td>
                          <td className="px-4 py-3 font-mono text-xs tabular-nums text-ink-muted">
                            <div>{formatDurationMs(run.duration_ms)}</div>
                            <div className="text-[11px] text-ink-faint">
                              {formatTimeShort(run.started_at)}
                            </div>
                          </td>
                          <td className="px-4 py-3 text-xs">
                            {run.error_summary ? (
                              <span className="text-rose">{run.error_summary}</span>
                            ) : (
                              <span className="text-ink-muted">{run.output_excerpt || '—'}</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {runsQuery.data?.items.map((run) => (
                  <Card key={run.id} className="p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-ink">
                        #{run.id} · {run.job_key}
                      </span>
                      <StatusBadge status={run.status} />
                    </div>
                    <div className="mt-2 flex justify-between font-mono text-[11px] text-ink-muted">
                      <span>
                        {run.trigger_type} · {run.triggered_by || 'system'}
                      </span>
                      <span>{formatDurationMs(run.duration_ms)}</span>
                    </div>
                    {(run.error_summary || run.output_excerpt) && (
                      <p className="mt-2 text-xs text-ink-muted">
                        {run.error_summary || run.output_excerpt}
                      </p>
                    )}
                  </Card>
                ))}
              </div>

              <PaginationBar
                page={runPage}
                size={runSize}
                total={runsQuery.data?.total ?? 0}
                onPageChange={setRunPage}
              />
            </>
          )}
        </div>
      )}

      {section === 'audit' && (
        <div className="flex flex-col gap-4">
          <Card className="p-4">
            <form
              className="grid gap-3 md:grid-cols-12"
              onSubmit={(ev) => {
                ev.preventDefault()
                setAuditPage(1)
                setAuditAction(auditActionInput.trim())
                setAuditTargetType(auditTargetInput.trim())
                setAuditRequestId(auditReqInput.trim())
              }}
            >
              <div className="md:col-span-3">
                <Input
                  value={auditActionInput}
                  onChange={(e) => setAuditActionInput(e.target.value)}
                  placeholder="action (精确匹配)..."
                />
              </div>
              <div className="md:col-span-3">
                <Input
                  value={auditTargetInput}
                  onChange={(e) => setAuditTargetInput(e.target.value)}
                  placeholder="target_type (例如 endpoint)..."
                />
              </div>
              <div className="md:col-span-4">
                <Input
                  value={auditReqInput}
                  onChange={(e) => setAuditReqInput(e.target.value)}
                  placeholder="request_id..."
                />
              </div>
              <div className="md:col-span-2">
                <PillButton type="submit" className="w-full">
                  查询
                </PillButton>
              </div>
            </form>
          </Card>

          {auditQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : auditQuery.isError ? (
            <AdminErrorCard
              title="无法加载审计日志"
              message={extractApiError(auditQuery.error)}
              onRetry={() => auditQuery.refetch()}
            />
          ) : (auditQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<MonoLabel>AUDIT</MonoLabel>}
              code="EMPTY AUDIT"
              title="暂无审计日志"
              description="没有匹配当前筛选条件的管理审计记录。"
            />
          ) : (
            <>
              <Card className="hidden overflow-hidden p-0 md:block">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                        <th className="px-4 py-3 font-medium">时间</th>
                        <th className="px-4 py-3 font-medium">操作人</th>
                        <th className="px-4 py-3 font-medium">动作</th>
                        <th className="px-4 py-3 font-medium">目标</th>
                        <th className="px-4 py-3 font-medium">Request ID</th>
                        <th className="px-4 py-3 text-right font-medium">详情</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {auditQuery.data?.items.map((log) => {
                        const expanded = expandedAuditId === log.id
                        return (
                          <Fragment key={log.id}>
                            <tr>
                              <td className="px-4 py-3 font-mono text-xs tabular-nums text-ink-muted">
                                {formatTimeShort(log.created_at)}
                              </td>
                              <td className="px-4 py-3 text-xs font-medium text-ink">
                                {log.operator_label}
                              </td>
                              <td className="px-4 py-3">
                                <Badge tone="neutral">{log.action}</Badge>
                              </td>
                              <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                                {log.target_type}#{log.target_id}
                              </td>
                              <td className="px-4 py-3 font-mono text-[11px] text-ink-faint">
                                {log.request_id}
                              </td>
                              <td className="px-4 py-3 text-right">
                                <button
                                  type="button"
                                  className="inline-flex items-center gap-1 text-xs font-medium text-ink-muted hover:text-ink cursor-pointer"
                                  onClick={() =>
                                    setExpandedAuditId(expanded ? null : log.id)
                                  }
                                >
                                  {expanded ? (
                                    <>
                                      <ChevronDown className="size-3.5" />
                                      收起
                                    </>
                                  ) : (
                                    <>
                                      <ChevronRight className="size-3.5" />
                                      摘要
                                    </>
                                  )}
                                </button>
                              </td>
                            </tr>
                            {expanded && (
                              <tr className="bg-bg/40">
                                <td colSpan={6} className="px-4 py-3">
                                  <div className="grid gap-3 md:grid-cols-2">
                                    <div>
                                      <MonoLabel className="text-[10px]">BEFORE SUMMARY</MonoLabel>
                                      <pre className="mt-1.5 max-h-40 overflow-auto rounded-xl border border-line bg-white/80 p-2.5 font-mono text-[11px] text-ink-muted whitespace-pre-wrap break-all">
                                        {formatJsonSummary(log.before_summary)}
                                      </pre>
                                    </div>
                                    <div>
                                      <MonoLabel className="text-[10px]">AFTER SUMMARY</MonoLabel>
                                      <pre className="mt-1.5 max-h-40 overflow-auto rounded-xl border border-line bg-white/80 p-2.5 font-mono text-[11px] text-ink whitespace-pre-wrap break-all">
                                        {formatJsonSummary(log.after_summary)}
                                      </pre>
                                    </div>
                                  </div>
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {auditQuery.data?.items.map((log) => {
                  const expanded = expandedAuditId === log.id
                  return (
                    <Card key={log.id} className="p-4">
                      <div className="flex items-center justify-between gap-2">
                        <Badge tone="neutral">{log.action}</Badge>
                        <MonoLabel className="text-ink-faint">
                          {formatTimeShort(log.created_at)}
                        </MonoLabel>
                      </div>
                      <div className="mt-2 text-xs font-medium text-ink">
                        {log.operator_label} ·{' '}
                        <span className="font-mono text-ink-muted">
                          {log.target_type}#{log.target_id}
                        </span>
                      </div>
                      <div className="mt-1 truncate font-mono text-[10px] text-ink-faint">
                        REQ: {log.request_id}
                      </div>
                      <div className="mt-2">
                        <button
                          type="button"
                          className="inline-flex items-center gap-1 text-xs font-medium text-ink-muted cursor-pointer"
                          onClick={() => setExpandedAuditId(expanded ? null : log.id)}
                        >
                          {expanded ? '收起前后摘要' : '查看前后摘要'}
                        </button>
                      </div>
                      {expanded && (
                        <div className="mt-2 flex flex-col gap-2">
                          <pre className="max-h-32 overflow-auto rounded-xl border border-line bg-bg/60 p-2 font-mono text-[10px] text-ink-muted whitespace-pre-wrap break-all">
                            BEFORE: {formatJsonSummary(log.before_summary)}
                          </pre>
                          <pre className="max-h-32 overflow-auto rounded-xl border border-line bg-bg/60 p-2 font-mono text-[10px] text-ink whitespace-pre-wrap break-all">
                            AFTER: {formatJsonSummary(log.after_summary)}
                          </pre>
                        </div>
                      )}
                    </Card>
                  )
                })}
              </div>

              <PaginationBar
                page={auditPage}
                size={auditSize}
                total={auditQuery.data?.total ?? 0}
                onPageChange={setAuditPage}
              />
            </>
          )}
        </div>
      )}
    </>
  )
}
