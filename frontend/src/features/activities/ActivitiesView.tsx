import { createPortal } from 'react-dom'
import type { ActivityItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  Activity,
  AlertTriangle,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Compass,
  Copy,
  RefreshCw,
  Search,
  Sparkles,
  UserCheck,
  X,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  authMe,
  cancelActivity,
  enrollActivity,
  listActivities,
  listMyAccounts,
} from '@/lib/api/sdk.gen'
import { BlurText } from '@/components/animations/BlurText'
import { triggerCelebrateBurst } from '@/components/animations/ClickSpark'
import { MagicBentoCard, MagicBentoGrid } from '@/components/bento/MagicBento'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { getMembershipTierMeta, MembershipBadge } from '@/components/ui/MembershipBadge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { SseLogViewer, type SseLogLine } from '@/components/ui/SseLogViewer'
import {
  formatScanChannelLabel,
  YybQrBindModal,
} from '@/components/yyb/YybQrBindModal'
import { unwrapOrThrow } from '@/lib/apiClient'
import { getStoredToken } from '@/lib/auth'
import { copyText } from '@/lib/clipboard'
import { useEventSource, type SseHandlers } from '@/lib/sse'
import { useDialogA11y } from '@/lib/useDialogA11y'
import { cn, formatPoints, formatTimeShort } from '@/lib/utils'

function parseMiniProgramLinks(raw?: string | null): string[] {
  if (!raw) return []
  return raw
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
}

export function ActivitiesView() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { push } = useToast()

  const [scope, setScope] = useState<'all' | 'enrolled'>('all')
  const [keyword, setKeyword] = useState('')

  // Enrollment confirm modal
  const [enrollingItem, setEnrollingItem] = useState<ActivityItem | null>(null)
  const [usePriority, setUsePriority] = useState(false)
  const [selectedBoundAccountIds, setSelectedBoundAccountIds] = useState<number[]>([])

  // Auto-open QR modal when enrolling a yyb_qr activity with no bound YYB account
  const [qrTarget, setQrTarget] = useState<ActivityItem | null>(null)

  // Manage enrolled accounts modal
  const [managingItem, setManagingItem] = useState<ActivityItem | null>(null)
  const [managingAccountIds, setManagingAccountIds] = useState<number[]>([])

  // Styled cancel confirmation modal (replaces native window.confirm)
  const [cancelingItem, setCancelingItem] = useState<ActivityItem | null>(null)
  // Multi-line mini program link copy modal
  const [miniLinkModalItem, setMiniLinkModalItem] = useState<ActivityItem | null>(null)
  const [copiedLinkKey, setCopiedLinkKey] = useState<string | null>(null)
  const copiedTimerRef = useRef<number | null>(null)
  const activeModalRef = useRef<HTMLDivElement | null>(null)
  const closeActiveModal = useCallback(() => {
    setEnrollingItem(null)
    setManagingItem(null)
    setCancelingItem(null)
    setMiniLinkModalItem(null)
  }, [])
  useDialogA11y(
    Boolean(enrollingItem || managingItem || cancelingItem || miniLinkModalItem),
    closeActiveModal,
    activeModalRef,
  )

  useEffect(() => {
    return () => {
      if (copiedTimerRef.current) window.clearTimeout(copiedTimerRef.current)
    }
  }, [])

  const handleCopyMiniLink = useCallback(
    async (text: string, key: string) => {
      const res = await copyText(text)
      if (res.ok) {
        setCopiedLinkKey(key)
        if (copiedTimerRef.current) window.clearTimeout(copiedTimerRef.current)
        copiedTimerRef.current = window.setTimeout(() => setCopiedLinkKey(null), 1800)
        push('已复制，去微信粘贴打开', 'sage')
      } else {
        push('复制失败，请手动长按或选中复制', 'amber')
      }
    },
    [push],
  )

  // Friend-scoped SSE live activity status & log drawer
  const [livePanelOpen, setLivePanelOpen] = useState(false)
  const [liveStreamEnabled, setLiveStreamEnabled] = useState(true)
  const [liveStatuses, setLiveStatuses] = useState<Record<string, 'enrolled' | 'running' | 'completed'>>({})
  const [liveLogs, setLiveLogs] = useState<SseLogLine[]>([])
  const [restRefreshing, setRestRefreshing] = useState(false)

  const fetchLiveStatusRest = useCallback(async () => {
    setRestRefreshing(true)
    try {
      const token = getStoredToken()
      const headers: Record<string, string> = {}
      if (token) headers.Authorization = `Bearer ${token}`
      const resp = await fetch('/api/activities/live-status', {
        credentials: 'include',
        headers,
      })
      if (!resp.ok) return
      const data = (await resp.json()) as {
        statuses?: Record<string, 'enrolled' | 'running' | 'completed'>
        logs?: SseLogLine[]
      }
      if (data.statuses) setLiveStatuses(data.statuses)
      if (Array.isArray(data.logs)) setLiveLogs(data.logs)
    } catch {
      // ignore fallback errors
    } finally {
      setRestRefreshing(false)
    }
  }, [])

  const liveSseHandlers: SseHandlers = useMemo(
    () => ({
      activity_snapshot: (raw) => {
        const snap = raw as {
          statuses?: Record<string, 'enrolled' | 'running' | 'completed'>
          logs?: SseLogLine[]
        }
        if (snap.statuses) setLiveStatuses(snap.statuses)
        if (Array.isArray(snap.logs)) setLiveLogs(snap.logs)
      },
      activity_log: (raw) => {
        const ev = raw as SseLogLine
        setLiveLogs((prev) => {
          if (prev.some((l) => l.id === ev.id)) return prev
          return [...prev.slice(-79), ev]
        })
      },
      activity_status: (raw) => {
        const ev = raw as { project_id?: number; status?: 'enrolled' | 'running' | 'completed' }
        if (ev.project_id != null && ev.status) {
          setLiveStatuses((prev) => ({ ...prev, [String(ev.project_id)]: ev.status! }))
        }
      },
    }),
    [],
  )

  const activitySse = useEventSource({
    url: '/api/activities/events',
    enabled: liveStreamEnabled,
    useTicket: true,
    handlers: liveSseHandlers,
  })

  // REST fallback seed on mount / reconnect exhaustion
  useEffect(() => {
    if (activitySse.state === 'closed') {
      void fetchLiveStatusRest()
    }
  }, [activitySse.state, fetchLiveStatusRest])

  const query = useQuery({
    queryKey: ['activities', scope, keyword],
    queryFn: async () =>
      unwrapOrThrow(
        await listActivities({
          query: {
            enrolled_only: scope === 'enrolled',
            q: keyword.trim() || undefined,
          },
        }),
      ),
  })

  const accountsQuery = useQuery({
    queryKey: ['my-accounts'],
    queryFn: async () => unwrapOrThrow(await listMyAccounts()),
  })

  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: async () => unwrapOrThrow(await authMe()),
    staleTime: 30_000,
  })
  const userVipLevel = meQuery.data?.vip_level ?? 0

  const invalidateAll = useCallback(() => {
    qc.invalidateQueries({ queryKey: ['activities'] })
    qc.invalidateQueries({ queryKey: ['admin-activities'] })
    qc.invalidateQueries({ queryKey: ['my-accounts'] })
    qc.invalidateQueries({ queryKey: ['me'] })
    qc.invalidateQueries({ queryKey: ['dashboard'] })
    qc.invalidateQueries({ queryKey: ['points-summary'], refetchType: 'inactive' })
    qc.invalidateQueries({ queryKey: ['transactions'], refetchType: 'inactive' })
  }, [qc])

  const enrollMutation = useMutation({
    mutationFn: async (vars: {
      activityId: number
      usePriority: boolean
      boundAccountIds: number[]
    }) =>
      unwrapOrThrow(
        await enrollActivity({
          path: { activity_id: vars.activityId },
          body: {
            use_priority: vars.usePriority,
            bound_account_id: vars.boundAccountIds[0] ?? null,
            bound_account_ids: vars.boundAccountIds.length > 0 ? vars.boundAccountIds : undefined,
          },
        }),
      ),
    onSuccess: (res) => {
      push(res.message, res.ql_sync_status === 'failed' ? 'amber' : 'sage')
      triggerCelebrateBurst()
      setEnrollingItem(null)
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const cancelMutation = useMutation({
    mutationFn: async (activityId: number) =>
      unwrapOrThrow(await cancelActivity({ path: { activity_id: activityId } })),
    onSuccess: (res) => {
      setCancelingItem(null)
      setManagingItem(null)
      push(res.message, 'neutral')
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const updateAccountsMutation = useMutation({
    mutationFn: async (vars: { activityId: number; boundAccountIds: number[] }) => {
      const token = getStoredToken()
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      if (token) headers.Authorization = `Bearer ${token}`
      const resp = await fetch(`/api/activities/${vars.activityId}/accounts`, {
        method: 'PUT',
        credentials: 'include',
        headers,
        body: JSON.stringify({ bound_account_ids: vars.boundAccountIds }),
      })
      const data = (await resp.json().catch(() => null)) as
        | { message?: string; ql_sync_status?: string }
        | null
      if (!resp.ok) {
        throw new Error(data?.message || `保存失败 (${resp.status})`)
      }
      return data
    },
    onSuccess: (res) => {
      setManagingItem(null)
      push(res?.message || '已更新参与账号', res?.ql_sync_status === 'failed' ? 'amber' : 'sage')
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const activeYybAccounts = (accountsQuery.data?.items ?? []).filter(
    (a) => a.channel === 'yyb' && a.status === 'active',
  )
  const yybAccountMap = new Map(activeYybAccounts.map((a) => [a.id, a]))

  const handleEnrollClick = (item: ActivityItem) => {
    if (item.bind_type === 'yyb_qr' && activeYybAccounts.length === 0) {
      setQrTarget(item)
      return
    }
    setEnrollingItem(item)
    setUsePriority(false)
    setSelectedBoundAccountIds(activeYybAccounts[0] ? [activeYybAccounts[0].id] : [])
  }

  const handleManageClick = (item: ActivityItem) => {
    const existing = item.selected_bound_account_ids ?? []
    const fallback = item.bound_account_id ? [item.bound_account_id] : []
    setManagingAccountIds(existing.length > 0 ? existing : fallback)
    setManagingItem(item)
  }

  const handleCancelClick = (item: ActivityItem) => {
    setCancelingItem(item)
  }

  const items = query.data?.items ?? []

  return (
    <div className="flex flex-col gap-5">
      {/* Minimal Header & Filter Bar */}
      <Card className="p-5 sm:p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <MonoLabel className="text-ink-faint">ACTIVITIES CENTER</MonoLabel>
            <h1 className="mt-1 min-h-[32px] text-2xl font-semibold tracking-tight text-ink">
              <BlurText text="活动中心" delay={24} stepDuration={0.32} blur={5} distance={10} trigger="view" />
            </h1>
            <p className="mt-1 text-xs text-ink-muted">
              选择真实可报名活动一键参与，报名/取消将自动同步至青龙配置。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setLivePanelOpen((v) => !v)}
              className={cn(
                'inline-flex items-center gap-2 rounded-full border px-3.5 py-2 text-xs transition-colors cursor-pointer',
                livePanelOpen
                  ? 'border-sage/35 bg-sage-soft text-sage font-medium'
                  : 'border-line bg-bg/70 text-ink-muted hover:bg-surface hover:text-ink',
              )}
            >
              <span
                className={cn(
                  'size-2 rounded-full',
                  activitySse.state === 'open'
                    ? 'bg-sage motion-dot-breathe'
                    : activitySse.state === 'reconnecting'
                      ? 'bg-amber motion-dot-breathe'
                      : 'bg-ink-faint',
                )}
              />
              <Activity className="size-3.5" />
              <span>实时动态</span>
              {livePanelOpen ? <ChevronUp className="size-3.5" /> : <ChevronDown className="size-3.5" />}
            </button>

            <button
              type="button"
              onClick={() => navigate({ to: '/me' })}
              className="inline-flex items-center gap-2 rounded-full border border-line bg-bg/70 px-3.5 py-2 text-xs text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
            >
              <UserCheck className="size-3.5 text-sage" />
              {activeYybAccounts.length > 0 ? (
                <span>
                  已绑 <span className="font-mono font-medium text-ink">{activeYybAccounts.length}</span> 个应用宝账号 · 管理
                </span>
              ) : (
                <span className="text-amber">尚未绑定应用宝账号 · 前往管理</span>
              )}
            </button>
          </div>
        </div>

        <div className="mt-5 flex flex-wrap items-center gap-3">
          <div className="relative min-w-[200px] flex-1">
            <Search className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
            <Input
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              placeholder="搜索活动名称或说明…"
              className="rounded-full pl-10"
            />
          </div>

          <SegmentedControl
            value={scope}
            onChange={setScope}
            options={[
              { value: 'all', label: '全部' },
              { value: 'enrolled', label: `已报名${query.data ? ` (${query.data.active_count})` : ''}` },
            ]}
          />
        </div>

        {query.data?.yyb_standby && (
          <div className="mt-4 flex items-center gap-2 rounded-2xl border border-amber/25 bg-amber-soft px-4 py-2.5 text-xs text-amber">
            <AlertTriangle className="size-4 shrink-0" />
            <span>应用宝端点当前处于 STANDBY 状态，暂不影响浏览活动列表。</span>
          </div>
        )}

        {livePanelOpen && (
          <div className="mt-4 border-t border-line pt-4">
            <SseLogViewer
              logs={liveLogs}
              sseState={activitySse.state}
              retryCount={activitySse.retryCount}
              streamEnabled={liveStreamEnabled}
              onToggleStream={() => setLiveStreamEnabled((v) => !v)}
              onReconnect={activitySse.reconnect}
              onRestFallback={() => void fetchLiveStatusRest()}
              restLoading={restRefreshing}
              emptyText="暂无已报名活动的运行记录，报名后将在此实时展示状态更新。"
              heightClass="h-48"
            />
          </div>
        )}
      </Card>

      {/* Activity Grid */}
      {query.isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="skeleton-block h-52" />
          <div className="skeleton-block h-52" />
        </div>
      ) : query.isError ? (
        <Card className="p-8 text-center">
          <MonoLabel className="text-rose">ERROR</MonoLabel>
          <div className="mt-2 text-base font-semibold text-ink">无法加载活动列表</div>
          <p className="mt-1 text-sm text-ink-muted">{(query.error as Error)?.message}</p>
          <PillButton className="mt-4" variant="secondary" onClick={() => query.refetch()}>
            <RefreshCw className="size-3.5" />
            重试
          </PillButton>
        </Card>
      ) : items.length === 0 ? (
        <Card>
          <EmptyState
            icon={<Compass className="size-5" />}
            code={scope === 'enrolled' ? 'NO ENROLLMENTS' : 'NO ACTIVITIES'}
            title={scope === 'enrolled' ? '还没有已报名的活动' : '暂无可报名的活动'}
            description={
              scope === 'enrolled'
                ? '切换到「全部」查看当前开放的活动并一键报名。'
                : '管理员发布新活动后将在这里展示。'
            }
            action={
              scope === 'enrolled' ? (
                <PillButton size="sm" variant="secondary" onClick={() => setScope('all')}>
                  查看全部活动
                </PillButton>
              ) : undefined
            }
          />
        </Card>
      ) : (
        <MagicBentoGrid glowColor="#4F9A7A" spotlightRadius={300} className="grid gap-4 sm:grid-cols-2">
          {items.map((item) => {
            const isFree = item.pay_points_cost === 0
            const liveState = item.enrolled
              ? liveStatuses[String(item.id)] ?? (item.last_run_at ? 'completed' : 'enrolled')
              : 'available'
            return (
              <MagicBentoCard
                key={item.id}
                interactive
                glowColor={
                  liveState === 'running'
                    ? '#C57B38'
                    : item.enrolled
                      ? '#4F9A7A'
                      : '#18181B'
                }
                className="flex flex-col justify-between gap-4 p-5 sm:p-6"
              >
                <div>
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {liveState === 'running' ? (
                          <Badge tone="amber" dot pulse>
                            任务运行中
                          </Badge>
                        ) : liveState === 'completed' ? (
                          <Badge tone="sage">
                            <CheckCircle2 className="size-3" />
                            已完成
                          </Badge>
                        ) : item.enrolled ? (
                          <Badge tone="sage" dot>
                            已报名
                          </Badge>
                        ) : (
                          <Badge tone="neutral" dot>
                            可报名
                          </Badge>
                        )}
                        {item.min_vip_level > 0 && (
                          <MembershipBadge level={item.min_vip_level} compact suffix="专享" />
                        )}
                      </div>
                      <h2 className="mt-2 truncate text-lg font-semibold tracking-tight text-ink">
                        {item.name}
                      </h2>
                    </div>

                    <div className="shrink-0 text-right">
                      <MonoLabel className="text-[10px]">报名费</MonoLabel>
                      <div className="mt-0.5 font-mono text-sm font-semibold text-ink tabular-nums">
                        {isFree ? (
                          <span className="text-sage">免费</span>
                        ) : item.pay_points_cost < item.points_cost ? (
                          <span className="inline-flex items-baseline gap-1.5">
                            <span>{formatPoints(item.pay_points_cost)} PTS</span>
                            <span className="text-[11px] font-normal text-ink-faint line-through">
                              {formatPoints(item.points_cost)}
                            </span>
                          </span>
                        ) : (
                          `${formatPoints(item.pay_points_cost)} PTS`
                        )}
                      </div>
                      {item.priority_cost > 0 && (
                        <div className="mt-0.5 font-mono text-[10px] text-amber tabular-nums">
                          可插队 +{formatPoints(item.priority_cost)} PTS（原价）
                        </div>
                      )}
                    </div>
                  </div>

                  {item.description && (
                    <p className="mt-2.5 line-clamp-2 text-xs leading-relaxed text-ink-muted">
                      {item.description}
                    </p>
                  )}

                  {item.reward_hint && (
                    <div className="mt-2.5">
                      <Badge tone="amber" className="max-w-full">
                        收益提示：{item.reward_hint}
                      </Badge>
                    </div>
                  )}

                  <div className="mt-3 flex flex-wrap items-center gap-3 font-mono text-[11px] text-ink-faint">
                    {item.schedule_hint && (
                      <span className="inline-flex items-center gap-1">
                        <Clock className="size-3.5" />
                        运行时间：{item.schedule_hint}
                      </span>
                    )}
                    {item.deadline_at && (
                      <span>截止 {formatTimeShort(item.deadline_at)}</span>
                    )}
                    <span>{item.enrolled_count} 人参与</span>
                  </div>

                  {item.enrolled && item.bind_type === 'yyb_qr' && (() => {
                    const selIds =
                      (item.selected_bound_account_ids ?? []).length > 0
                        ? item.selected_bound_account_ids!
                        : item.bound_account_id
                          ? [item.bound_account_id]
                          : []
                    if (selIds.length === 0) return null
                    return (
                      <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                        {selIds.map((aid) => {
                          const acc = yybAccountMap.get(aid)
                          return (
                            <Badge key={aid} tone="sage" className="text-[10px]">
                              {acc ? acc.nickname || acc.external_ref : `账号 #${aid}`}
                            </Badge>
                          )
                        })}
                      </div>
                    )
                  })()}
                </div>

                {(() => {
                  const miniLinks = parseMiniProgramLinks(item.mini_program_link)
                  const singleCopyKey = `card:${item.id}`
                  const isCopied = copiedLinkKey === singleCopyKey
                  return (
                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3.5">
                      <div>
                        {miniLinks.length > 0 && (
                          <PillButton
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                              if (miniLinks.length === 1) {
                                void handleCopyMiniLink(miniLinks[0], singleCopyKey)
                              } else {
                                setMiniLinkModalItem(item)
                              }
                            }}
                          >
                            {isCopied ? (
                              <Check className="size-3.5 text-sage" />
                            ) : (
                              <Copy className="size-3.5" />
                            )}
                            {isCopied
                              ? '已复制'
                              : miniLinks.length > 1
                                ? `复制小程序链接 (${miniLinks.length})`
                                : '复制小程序链接'}
                          </PillButton>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center justify-end gap-2">
                        {item.enrolled ? (
                          <>
                            {item.bind_type === 'yyb_qr' && activeYybAccounts.length > 0 && (() => {
                              const selCount =
                                (item.selected_bound_account_ids ?? []).length > 0
                                  ? item.selected_bound_account_ids!.length
                                  : item.bound_account_id
                                    ? 1
                                    : 0
                              return (
                                <PillButton
                                  size="sm"
                                  variant="primary"
                                  onClick={() => handleManageClick(item)}
                                >
                                  <Check className="size-3.5" />
                                  管理账号 ({selCount}/{activeYybAccounts.length})
                                </PillButton>
                              )
                            })()}
                            <PillButton
                              size="sm"
                              variant="secondary"
                              disabled={cancelMutation.isPending}
                              onClick={() => handleCancelClick(item)}
                            >
                              取消报名
                            </PillButton>
                          </>
                        ) : userVipLevel < item.min_vip_level ? (
                          <PillButton
                            variant="secondary"
                            onClick={() => navigate({ to: '/points' })}
                            className="w-full sm:w-auto"
                          >
                            需升级 {getMembershipTierMeta(item.min_vip_level).code}
                          </PillButton>
                        ) : (
                          <PillButton
                            variant="primary"
                            onClick={() => handleEnrollClick(item)}
                            className="w-full sm:w-auto"
                          >
                            <Sparkles className="size-3.5" />
                            立即报名
                          </PillButton>
                        )}
                      </div>
                    </div>
                  )
                })()}
              </MagicBentoCard>
            )
          })}
        </MagicBentoGrid>
      )}

      {/* Enroll Confirmation Modal */}
      {enrollingItem &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
            role="dialog"
            aria-modal="true"
          >
            <div
              ref={activeModalRef}
              style={{ backgroundColor: 'var(--color-modal-surface)' }}
              className="motion-modal-panel relative flex max-h-[calc(100dvh-48px)] w-full max-w-md flex-col overflow-y-auto rounded-[24px] border border-line-strong p-6 text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
            >
            <div className="flex items-start justify-between gap-3">
              <div>
                <MonoLabel className="text-ink-faint">CONFIRM ENROLL</MonoLabel>
                <h3 className="mt-1 text-lg font-semibold text-ink">{enrollingItem.name}</h3>
              </div>
              <button
                type="button"
                onClick={() => setEnrollingItem(null)}
                className="flex size-9 items-center justify-center rounded-full border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
                aria-label="关闭"
              >
                <X className="size-4" />
              </button>
            </div>

            <div className="mt-4 space-y-3 rounded-2xl border border-line bg-bg/65 p-4 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-ink-muted">报名费用</span>
                <span className="font-mono font-semibold text-ink">
                  {enrollingItem.pay_points_cost === 0
                    ? '免费'
                    : `${formatPoints(enrollingItem.pay_points_cost)} PTS`}
                </span>
              </div>

              {activeYybAccounts.length > 0 && (
                <div>
                  <div className="mb-1.5 flex items-center justify-between gap-2">
                    <span className="text-ink-muted">
                      选择参与账号（可多选，未选中不参与）
                    </span>
                    {activeYybAccounts.length > 1 && (
                      <button
                        type="button"
                        onClick={() =>
                          setSelectedBoundAccountIds(
                            selectedBoundAccountIds.length === activeYybAccounts.length
                              ? []
                              : activeYybAccounts.map((a) => a.id),
                          )
                        }
                        className="text-[11px] font-medium text-ink hover:underline cursor-pointer"
                      >
                        {selectedBoundAccountIds.length === activeYybAccounts.length
                          ? '清空'
                          : '全选'}
                      </button>
                    )}
                  </div>
                  <div className="max-h-44 space-y-1.5 overflow-y-auto pr-1">
                    {activeYybAccounts.map((a) => {
                      const checked = selectedBoundAccountIds.includes(a.id)
                      return (
                        <label
                          key={a.id}
                          className={cn(
                            'flex cursor-pointer items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs transition-colors',
                            checked
                              ? 'border-pill/40 bg-surface text-ink'
                              : 'border-line bg-bg/40 text-ink-muted hover:text-ink',
                          )}
                        >
                          <div className="flex min-w-0 items-center gap-2">
                            <input
                              type="checkbox"
                              checked={checked}
                              onChange={() =>
                                setSelectedBoundAccountIds((prev) =>
                                  prev.includes(a.id)
                                    ? prev.filter((id) => id !== a.id)
                                    : [...prev, a.id],
                                )
                              }
                              className="size-3.5 accent-pill"
                            />
                            <span className="truncate font-medium">
                              {a.nickname || a.external_ref}
                            </span>
                            {a.remark && (
                              <span className="truncate text-[10px] text-ink-faint">
                                · {a.remark}
                              </span>
                            )}
                          </div>
                          <span className="shrink-0 font-mono text-[10px] text-ink-faint">
                            {formatScanChannelLabel(a.login_channel || a.channel)}
                          </span>
                        </label>
                      )
                    })}
                  </div>
                </div>
              )}

              {enrollingItem.priority_cost > 0 && (
                <label className="flex cursor-pointer items-start justify-between gap-2 pt-1">
                  <div className="text-ink">
                    <div>
                      优先插队费 (+{formatPoints(enrollingItem.priority_cost)} PTS)
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-faint">
                      提升调度/处理优先级，原价不打折
                    </div>
                  </div>
                  <input
                    type="checkbox"
                    checked={usePriority}
                    onChange={(e) => setUsePriority(e.target.checked)}
                    className={cn('mt-0.5 size-4 accent-pill')}
                  />
                </label>
              )}
            </div>

            <div className="mt-5 flex items-center justify-end gap-2">
              <PillButton variant="secondary" onClick={() => setEnrollingItem(null)}>
                取消
              </PillButton>
              <PillButton
                disabled={
                  enrollMutation.isPending ||
                  (enrollingItem.bind_type === 'yyb_qr' &&
                    activeYybAccounts.length > 0 &&
                    selectedBoundAccountIds.length === 0)
                }
                onClick={() =>
                  enrollMutation.mutate({
                    activityId: enrollingItem.id,
                    usePriority,
                    boundAccountIds: selectedBoundAccountIds,
                  })
                }
              >
                {enrollMutation.isPending ? '提交中…' : '确认报名'}
              </PillButton>
              </div>
            </div>
          </div>,
          document.body,
        )}

      {/* Manage Enrolled Accounts Modal */}
      {managingItem &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
            role="dialog"
            aria-modal="true"
            onClick={(e) => {
              if (e.target === e.currentTarget) setManagingItem(null)
            }}
          >
            <div
              ref={activeModalRef}
              style={{ backgroundColor: 'var(--color-modal-surface)' }}
              className="motion-modal-panel relative flex max-h-[calc(100dvh-48px)] w-full max-w-md flex-col overflow-hidden rounded-[24px] border border-line-strong p-6 text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
            >
              <div className="flex items-start justify-between gap-3">
                <div>
                  <MonoLabel className="text-ink-faint">MANAGE ACCOUNTS</MonoLabel>
                  <h3 className="mt-1 text-lg font-semibold text-ink">{managingItem.name}</h3>
                </div>
                <button
                  type="button"
                  onClick={() => setManagingItem(null)}
                  className="flex size-8 items-center justify-center rounded-full border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
                  aria-label="关闭"
                >
                  <X className="size-4" />
                </button>
              </div>

              <div className="mt-4 flex-1 overflow-y-auto space-y-2 pr-1">
                <div className="mb-1 flex items-center justify-between text-xs text-ink-muted">
                  <span>勾选要参与此活动的账号</span>
                  {activeYybAccounts.length > 1 && (
                    <button
                      type="button"
                      onClick={() =>
                        setManagingAccountIds(
                          managingAccountIds.length === activeYybAccounts.length
                            ? []
                            : activeYybAccounts.map((a) => a.id),
                        )
                      }
                      className="text-[11px] font-medium text-ink hover:underline cursor-pointer"
                    >
                      {managingAccountIds.length === activeYybAccounts.length ? '清空' : '全选'}
                    </button>
                  )}
                </div>

                {activeYybAccounts.map((a) => {
                  const checked = managingAccountIds.includes(a.id)
                  return (
                    <label
                      key={a.id}
                      className={cn(
                        'flex cursor-pointer items-center justify-between gap-2 rounded-xl border px-3 py-2.5 text-xs transition-colors',
                        checked
                          ? 'border-pill/40 bg-surface text-ink'
                          : 'border-line bg-bg/40 text-ink-muted hover:text-ink',
                      )}
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() =>
                            setManagingAccountIds((prev) =>
                              prev.includes(a.id)
                                ? prev.filter((id) => id !== a.id)
                                : [...prev, a.id],
                            )
                          }
                          className="size-3.5 accent-pill"
                        />
                        <span className="truncate font-medium">{a.nickname || a.external_ref}</span>
                        {a.remark && (
                          <span className="truncate text-[10px] text-ink-faint">· {a.remark}</span>
                        )}
                      </div>
                      <Badge tone="sage" className="shrink-0 text-[10px]">
                        在线
                      </Badge>
                    </label>
                  )
                })}
              </div>

              <div className="mt-5 flex items-center justify-end gap-2 border-t border-line pt-4">
                <PillButton variant="secondary" size="sm" onClick={() => setManagingItem(null)}>
                  取消
                </PillButton>
                <PillButton
                  size="sm"
                  disabled={updateAccountsMutation.isPending}
                  onClick={() => {
                    if (managingAccountIds.length === 0) {
                      const target = managingItem
                      setManagingItem(null)
                      setCancelingItem(target)
                      return
                    }
                    updateAccountsMutation.mutate({
                      activityId: managingItem.id,
                      boundAccountIds: managingAccountIds,
                    })
                  }}
                >
                  {updateAccountsMutation.isPending ? '保存中…' : '保存更改'}
                </PillButton>
              </div>
            </div>
          </div>,
          document.body,
        )}

      {/* Styled Cancel Enrollment Confirmation Modal */}
      {cancelingItem &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
            role="dialog"
            aria-modal="true"
            onClick={(e) => {
              if (e.target === e.currentTarget) setCancelingItem(null)
            }}
          >
            <div
              ref={activeModalRef}
              style={{ backgroundColor: 'var(--color-modal-surface)' }}
              className="motion-modal-panel relative w-full max-w-sm rounded-[24px] border border-line-strong p-6 text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
            >
              <MonoLabel className="text-rose">CANCEL ENROLLMENT</MonoLabel>
              <h3 className="mt-1 text-lg font-semibold text-ink">确认取消报名？</h3>
              <p className="mt-2 text-xs leading-relaxed text-ink-muted">
                取消「{cancelingItem.name}」后将移除您的参与账号并同步更新青龙配置（符合退款规则的积分将自动退回）。
              </p>
              <div className="mt-5 flex items-center justify-end gap-2">
                <PillButton variant="secondary" size="sm" onClick={() => setCancelingItem(null)}>
                  再想想
                </PillButton>
                <PillButton
                  variant="danger"
                  size="sm"
                  disabled={cancelMutation.isPending}
                  onClick={() => cancelMutation.mutate(cancelingItem.id)}
                >
                  {cancelMutation.isPending ? '取消中…' : '确认取消报名'}
                </PillButton>
              </div>
            </div>
          </div>,
          document.body,
        )}

      {/* Multi-line Mini Program Link Modal */}
      {miniLinkModalItem &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
            role="dialog"
            aria-modal="true"
            onClick={(e) => {
              if (e.target === e.currentTarget) setMiniLinkModalItem(null)
            }}
          >
            <div
              ref={activeModalRef}
              style={{ backgroundColor: 'var(--color-modal-surface)' }}
              className="motion-modal-panel relative flex max-h-[calc(100dvh-48px)] w-full max-w-md flex-col overflow-y-auto rounded-[24px] border border-line-strong p-6 text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0">
                  <MonoLabel className="text-ink-faint">MINI PROGRAM LINKS</MonoLabel>
                  <h3 className="mt-1 truncate text-lg font-semibold text-ink">
                    {miniLinkModalItem.name}
                  </h3>
                  <p className="mt-1 text-xs text-ink-muted">
                    点击复制链接后，去微信聊天窗口粘贴发送即可打开对应小程序。
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setMiniLinkModalItem(null)}
                  className="flex size-9 shrink-0 items-center justify-center rounded-full border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
                  aria-label="关闭"
                >
                  <X className="size-4" />
                </button>
              </div>

              {(() => {
                const links = parseMiniProgramLinks(miniLinkModalItem.mini_program_link)
                const allKey = `all:${miniLinkModalItem.id}`
                const allCopied = copiedLinkKey === allKey
                return (
                  <>
                    <div className="mt-4 flex flex-col gap-2">
                      {links.map((line, idx) => {
                        const lineKey = `line:${miniLinkModalItem.id}:${idx}`
                        const isLineCopied = copiedLinkKey === lineKey
                        return (
                          <div
                            key={lineKey}
                            className="flex items-center justify-between gap-2 rounded-2xl border border-line bg-bg/65 px-3.5 py-2.5"
                          >
                            <code className="min-w-0 flex-1 break-all font-mono text-xs text-ink select-all">
                              {line}
                            </code>
                            <PillButton
                              size="sm"
                              variant="secondary"
                              className="shrink-0"
                              onClick={() => void handleCopyMiniLink(line, lineKey)}
                            >
                              {isLineCopied ? (
                                <Check className="size-3.5 text-sage" />
                              ) : (
                                <Copy className="size-3.5" />
                              )}
                              {isLineCopied ? '已复制' : '复制'}
                            </PillButton>
                          </div>
                        )
                      })}
                    </div>

                    <div className="mt-5 flex items-center justify-end gap-2">
                      <PillButton
                        size="sm"
                        variant="secondary"
                        onClick={() => setMiniLinkModalItem(null)}
                      >
                        关闭
                      </PillButton>
                      <PillButton
                        size="sm"
                        variant="primary"
                        onClick={() => void handleCopyMiniLink(links.join('\n'), allKey)}
                      >
                        {allCopied ? (
                          <Check className="size-3.5" />
                        ) : (
                          <Copy className="size-3.5" />
                        )}
                        {allCopied ? '已复制全部' : '复制全部'}
                      </PillButton>
                    </div>
                  </>
                )
              })()}
            </div>
          </div>,
          document.body,
        )}

      {/* Auto-triggered YYB QR Modal when enrolling without a bound account */}
      <YybQrBindModal
        open={Boolean(qrTarget)}
        title="先绑定应用宝账号"
        subtitle={
          qrTarget
            ? `报名「${qrTarget.name}」需要先绑定一个应用宝账号（默认 PCMgr 渠道）`
            : undefined
        }
        projectId={qrTarget?.id ?? null}
        endpointId={qrTarget?.endpoint_id ?? null}
        initialChannel="pcmgr"
        onClose={() => setQrTarget(null)}
        onConfirmed={(res) => {
          const item = qrTarget
          setQrTarget(null)
          if (item) {
            setEnrollingItem(item)
            setUsePriority(false)
            setSelectedBoundAccountIds(res.bound_account_id ? [res.bound_account_id] : [])
          }
        }}
      />
    </div>
  )
}
