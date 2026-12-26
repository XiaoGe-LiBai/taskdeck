import type {
  ActivityItem,
  ActivityPreferences,
  YybQrStartResponse,
  YybQrStatusResponse,
} from '@/lib/api/types.gen'
import type { SseQrStatusEvent } from '@/lib/sseTypes'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Compass,
  QrCode,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Sparkles,
  WifiOff,
  X,
  XCircle,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  cancelActivity,
  cancelYybQr,
  enrollActivity,
  getYybQrStatus,
  listActivities,
  listMyAccounts,
  startYybQr,
  updateActivityPreferences,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { ApiError, parseApiError, unwrapOrThrow } from '@/lib/apiClient'
import { useEventSource } from '@/lib/sse'
import { cn, formatPoints, formatTimeShort } from '@/lib/utils'

const CHANNELS = [
  { key: 'all', label: '全部渠道' },
  { key: 'yyb', label: 'YYB' },
  { key: 'qinglong', label: 'QINGLONG' },
  { key: 'xiaocan', label: 'XIAOCAN' },
  { key: 'custom', label: 'CUSTOM' },
] as const

const CATEGORIES = [
  { key: 'all', label: '全部' },
  { key: 'daily', label: '日常' },
  { key: 'snipe', label: '抢兑' },
  { key: 'monitor', label: '监控' },
  { key: 'custom', label: '自定义' },
] as const

const WINDOWS = ['ANY', '09:00', '11:00', '12:00', '18:00', '20:00'] as const

type QrStatus = YybQrStatusResponse['status']

const TERMINAL_QR_STATUSES = new Set<QrStatus>(['confirmed', 'expired', 'cancelled', 'failed'])

const QR_STATUS_META: Record<
  QrStatus,
  { label: string; tone: 'amber' | 'violet' | 'sage' | 'rose' | 'neutral'; hint: string }
> = {
  waiting: { label: 'WAITING SCAN', tone: 'amber', hint: '请使用手机端扫码授权应用宝账号绑定' },
  scanned: { label: 'SCANNED · CONFIRM', tone: 'violet', hint: '已扫码，请在手机端点击确认授权' },
  confirmed: { label: 'BOUND', tone: 'sage', hint: '应用宝账号绑定成功，已自动占用 1 个车位' },
  expired: { label: 'EXPIRED', tone: 'rose', hint: '二维码已过期，请点击重新生成' },
  cancelled: { label: 'CANCELLED', tone: 'neutral', hint: '已取消本次扫码绑定' },
  failed: { label: 'FAILED', tone: 'rose', hint: '扫码绑定失败，请查看提示或重试' },
}

const DEFAULT_PREFS: ActivityPreferences = {
  auto_retry: true,
  notify_on_hit: true,
  max_budget_yuan: 30,
  preferred_window: 'ANY',
  remark: '',
}

export function ActivitiesView() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { push } = useToast()

  const [channel, setChannel] = useState<string>('all')
  const [category, setCategory] = useState<string>('all')
  const [enrolledOnly, setEnrolledOnly] = useState(false)
  const [keyword, setKeyword] = useState('')

  // Enrollment / preferences modal state
  const [enrollingItem, setEnrollingItem] = useState<ActivityItem | null>(null)
  const [usePriority, setUsePriority] = useState(false)
  const [selectedBoundAccountId, setSelectedBoundAccountId] = useState<number | ''>('')
  const [editingPrefsItem, setEditingPrefsItem] = useState<ActivityItem | null>(null)
  const [draftPrefs, setDraftPrefs] = useState<ActivityPreferences>(DEFAULT_PREFS)

  // YYB QR modal state
  const [qrModalOpen, setQrModalOpen] = useState(false)
  const [qrTarget, setQrTarget] = useState<ActivityItem | null>(null)
  const [qrSession, setQrSession] = useState<YybQrStartResponse | null>(null)
  const [qrStatus, setQrStatus] = useState<QrStatus>('waiting')
  const [qrMeta, setQrMeta] = useState<{
    external_ref?: string | null
    nickname?: string | null
    bound_account_id?: number | null
    error_message?: string | null
    expires_at?: string
  }>({})
  const [qrStartError, setQrStartError] = useState<ApiError | null>(null)
  const [qrCacheBust, setQrCacheBust] = useState<number>(() => Date.now())
  const [qrCountdown, setQrCountdown] = useState(0)
  const qrModalOpenRef = useRef(false)
  const qrStartSeqRef = useRef(0)
  const qrSessionIdRef = useRef<string | null>(null)
  const notifiedConfirmedSidRef = useRef<string | null>(null)

  const query = useQuery({
    queryKey: ['activities', channel, category, enrolledOnly, keyword],
    queryFn: async () =>
      unwrapOrThrow(
        await listActivities({
          query: {
            channel: channel === 'all' ? undefined : channel,
            category: category === 'all' ? undefined : category,
            enrolled_only: enrolledOnly,
            q: keyword.trim() || undefined,
          },
        }),
      ),
  })

  const accountsQuery = useQuery({
    queryKey: ['my-accounts'],
    queryFn: async () => unwrapOrThrow(await listMyAccounts()),
  })

  const invalidateAll = useCallback(() => {
    qc.invalidateQueries({ queryKey: ['activities'] })
    qc.invalidateQueries({ queryKey: ['my-accounts'] })
    qc.invalidateQueries({ queryKey: ['me'] })
    qc.invalidateQueries({ queryKey: ['dashboard'], refetchType: 'inactive' })
    qc.invalidateQueries({ queryKey: ['points-summary'], refetchType: 'inactive' })
    qc.invalidateQueries({ queryKey: ['transactions'], refetchType: 'inactive' })
  }, [qc])

  const isQrTerminal = TERMINAL_QR_STATUSES.has(qrStatus)

  // Countdown for QR expiration
  useEffect(() => {
    if (!qrSession || isQrTerminal) {
      setQrCountdown(0)
      return
    }
    const updateCountdown = () => {
      const diff = Math.max(0, Math.ceil((Date.parse(qrMeta.expires_at ?? qrSession.expires_at) - Date.now()) / 1000))
      setQrCountdown(diff)
      if (diff === 0 && !TERMINAL_QR_STATUSES.has(qrStatus)) {
        setQrStatus('expired')
      }
    }
    updateCountdown()
    const timer = window.setInterval(updateCountdown, 1000)
    return () => window.clearInterval(timer)
  }, [qrSession, qrMeta.expires_at, qrStatus, isQrTerminal])

  const applyQrSnapshot = useCallback(
    (payload: {
      session_id?: string
      status: QrStatus
      external_ref?: string | null
      nickname?: string | null
      bound_account_id?: number | null
      error_message?: string | null
      expires_at?: string
    }) => {
      if (!qrModalOpenRef.current) return
      if (
        payload.session_id &&
        qrSessionIdRef.current &&
        payload.session_id !== qrSessionIdRef.current
      ) {
        return
      }
      setQrStatus(payload.status)
      setQrMeta((prev) => ({
        external_ref: payload.external_ref ?? prev.external_ref,
        nickname: payload.nickname ?? prev.nickname,
        bound_account_id: payload.bound_account_id ?? prev.bound_account_id,
        error_message: payload.error_message ?? prev.error_message,
        expires_at: payload.expires_at ?? prev.expires_at,
      }))
      if (payload.status === 'confirmed') {
        const sid = payload.session_id ?? qrSessionIdRef.current ?? '__confirmed__'
        if (notifiedConfirmedSidRef.current !== sid) {
          notifiedConfirmedSidRef.current = sid
          push(`应用宝账号绑定成功${payload.nickname ? `（${payload.nickname}）` : ''}`, 'sage')
          invalidateAll()
        }
      }
    },
    [invalidateAll, push],
  )

  const sseHandlers = useMemo(
    () => ({
      qr_status: (raw: unknown) => {
        const ev = raw as SseQrStatusEvent
        applyQrSnapshot(ev)
      },
    }),
    [applyQrSnapshot],
  )

  const sse = useEventSource({
    url: qrModalOpen && qrSession ? qrSession.events_url : null,
    enabled: qrModalOpen && Boolean(qrSession) && !isQrTerminal,
    handlers: sseHandlers,
    useTicket: true,
    maxRetries: 8,
  })

  // REST polling fallback when SSE is not open during active QR session
  useEffect(() => {
    if (!qrModalOpen || !qrSession || isQrTerminal || sse.state === 'open') return
    let cancelled = false
    const timer = window.setInterval(async () => {
      try {
        const res = unwrapOrThrow(await getYybQrStatus({ path: { sid: qrSession.session_id } }))
        if (!cancelled) {
          applyQrSnapshot(res)
        }
      } catch {
        // Ignore transient poll errors; manual refresh / SSE retry remains available
      }
    }, 3000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [qrModalOpen, qrSession, isQrTerminal, sse.state, applyQrSnapshot])

  const startQrMutation = useMutation({
    mutationFn: async ({ target }: { target: ActivityItem | null; seq: number }) =>
      unwrapOrThrow(
        await startYybQr({
          body: {
            project_id: target?.id ?? null,
            endpoint_id: target?.endpoint_id ?? null,
          },
        }),
      ),
    onMutate: () => {
      setQrStartError(null)
    },
    onSuccess: (session, variables) => {
      if (!qrModalOpenRef.current || variables.seq !== qrStartSeqRef.current) {
        return
      }
      qrSessionIdRef.current = session.session_id
      notifiedConfirmedSidRef.current = null
      setQrSession(session)
      setQrStatus(session.status)
      setQrMeta({ expires_at: session.expires_at })
      setQrCacheBust(Date.now())
    },
    onError: (rawErr: unknown, variables) => {
      if (!qrModalOpenRef.current || variables.seq !== qrStartSeqRef.current) {
        return
      }
      const err = parseApiError(rawErr, '创建应用宝扫码会话失败')
      setQrStartError(err)
      qrSessionIdRef.current = null
      setQrSession(null)
    },
  })

  const refreshQrStatusMutation = useMutation({
    mutationFn: async (sid: string) => unwrapOrThrow(await getYybQrStatus({ path: { sid } })),
    onSuccess: (res) => {
      applyQrSnapshot(res)
    },
    onError: (err: Error) => push(err.message, 'amber'),
  })

  const cancelQrMutation = useMutation({
    mutationFn: async (sid: string) => unwrapOrThrow(await cancelYybQr({ path: { sid } })),
    onSuccess: (res) => {
      applyQrSnapshot(res)
      push('已取消扫码绑定', 'neutral')
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const enrollMutation = useMutation({
    mutationFn: async ({
      id,
      preferences,
      use_priority,
      bound_account_id,
    }: {
      id: number
      preferences: ActivityPreferences
      use_priority: boolean
      bound_account_id?: number | null
    }) =>
      unwrapOrThrow(
        await enrollActivity({
          path: { activity_id: id },
          body: { preferences, use_priority, bound_account_id },
        }),
      ),
    onSuccess: (res) => {
      push(res.message, 'sage')
      setEnrollingItem(null)
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const cancelMutation = useMutation({
    mutationFn: async (id: number) =>
      unwrapOrThrow(await cancelActivity({ path: { activity_id: id } })),
    onSuccess: (res) => {
      const refunded = res.refunded ?? 0
      const desc =
        refunded > 0
          ? `已退还 ${formatPoints(refunded)} PTS`
          : '已取消报名（免费活动或已过退分截止）'
      push(res.message, 'neutral', desc)
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const savePrefsMutation = useMutation({
    mutationFn: async ({ id, prefs }: { id: number; prefs: ActivityPreferences }) =>
      unwrapOrThrow(await updateActivityPreferences({ path: { activity_id: id }, body: prefs })),
    onSuccess: (res) => {
      push(res.message, 'sage')
      setEditingPrefsItem(null)
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const openEnrollModal = (item: ActivityItem) => {
    setEnrollingItem(item)
    setUsePriority(false)
    setDraftPrefs({
      auto_retry: item.preferences?.auto_retry ?? true,
      notify_on_hit: item.preferences?.notify_on_hit ?? true,
      max_budget_yuan: item.preferences?.max_budget_yuan ?? 30,
      preferred_window: item.preferences?.preferred_window ?? 'ANY',
      remark: item.preferences?.remark ?? '',
    })
    const matchingAccounts = (accountsQuery.data?.items ?? []).filter(
      (acc) => item.channel === 'custom' || item.channel === 'xiaocan' || acc.channel === item.channel,
    )
    const fallbackList = matchingAccounts.length > 0 ? matchingAccounts : (accountsQuery.data?.items ?? [])
    setSelectedBoundAccountId(item.bound_account_id ?? fallbackList[0]?.id ?? '')
  }

  const openPrefsModal = (item: ActivityItem) => {
    setEditingPrefsItem(item)
    setDraftPrefs({
      auto_retry: item.preferences?.auto_retry ?? true,
      notify_on_hit: item.preferences?.notify_on_hit ?? true,
      max_budget_yuan: item.preferences?.max_budget_yuan ?? 30,
      preferred_window: item.preferences?.preferred_window ?? 'ANY',
      remark: item.preferences?.remark ?? '',
    })
  }

  const triggerStartQr = (target: ActivityItem | null) => {
    qrSessionIdRef.current = null
    notifiedConfirmedSidRef.current = null
    setQrSession(null)
    setQrStatus('waiting')
    setQrMeta({})
    setQrStartError(null)
    const seq = ++qrStartSeqRef.current
    startQrMutation.mutate({ target, seq })
  }

  const openYybQrModal = (target: ActivityItem | null) => {
    qrModalOpenRef.current = true
    setQrModalOpen(true)
    setQrTarget(target)
    triggerStartQr(target)
  }

  const closeYybQrModal = () => {
    qrStartSeqRef.current += 1
    qrModalOpenRef.current = false
    qrSessionIdRef.current = null
    notifiedConfirmedSidRef.current = null
    setQrModalOpen(false)
    setQrTarget(null)
    setQrSession(null)
    setQrStartError(null)
  }

  const boundAccounts = accountsQuery.data?.items ?? []
  const canBindMore = accountsQuery.data?.can_bind_more ?? true
  const isOverLimit = accountsQuery.data?.over_limit ?? false
  const qrStatusInfo = QR_STATUS_META[qrStatus] ?? QR_STATUS_META.waiting

  return (
    <div className="flex flex-col gap-5">
      <Card className="p-5">
        <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
          <div>
            <MonoLabel>ACTIVITY CENTER · {query.data?.active_count ?? 0} ENROLLED</MonoLabel>
            <h2 className="mt-1 text-xl font-semibold tracking-tight text-ink">活动与自动化编排</h2>
          </div>

          <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center">
            <PillButton
              size="sm"
              variant="secondary"
              disabled={!canBindMore}
              title={!canBindMore ? '车位已满或已超限，无法新增绑定' : '应用宝扫码绑号'}
              onClick={() => openYybQrModal(null)}
            >
              <QrCode className="size-3.5" />
              应用宝扫码绑号
            </PillButton>
            <div className="relative w-full md:w-64">
              <Search className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
              <Input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索活动或渠道…"
                className="h-10 rounded-full pl-10"
              />
            </div>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-2">
          {CHANNELS.map((c) => (
            <button
              key={c.key}
              type="button"
              onClick={() => setChannel(c.key)}
              className={cn(
                'rounded-full px-3.5 py-1.5 font-mono text-[11px] tracking-[0.06em] transition-all cursor-pointer',
                channel === c.key
                  ? 'pill-primary'
                  : 'border border-line bg-white/75 text-ink-muted hover:bg-white hover:text-ink',
              )}
            >
              {c.label}
            </button>
          ))}
          <span className="mx-1 hidden h-4 w-px bg-line-strong sm:block" />
          {CATEGORIES.map((cat) => (
            <button
              key={cat.key}
              type="button"
              onClick={() => setCategory(cat.key)}
              className={cn(
                'rounded-full px-3 py-1.5 text-xs font-medium transition-all cursor-pointer',
                category === cat.key
                  ? 'border border-violet/25 bg-violet-soft text-violet'
                  : 'border border-line bg-white/60 text-ink-muted hover:text-ink',
              )}
            >
              {cat.label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => setEnrolledOnly((v) => !v)}
            className={cn(
              'ml-auto rounded-full px-3.5 py-1.5 text-xs font-medium transition-all cursor-pointer',
              enrolledOnly
                ? 'border border-sage/25 bg-sage-soft text-sage'
                : 'border border-line bg-white/75 text-ink-muted hover:bg-white hover:text-ink',
            )}
          >
            仅看已报名
          </button>
        </div>
      </Card>

      {query.data?.yyb_standby && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[22px] border border-amber/25 bg-amber-soft px-5 py-3.5 text-xs text-amber">
          <div className="flex items-center gap-2.5">
            <AlertTriangle className="size-4 shrink-0" />
            <span>
              应用宝（YYB）端点当前处于 <strong className="font-mono">STANDBY / DEGRADED</strong>{' '}
              状态，常规活动浏览与积分功能不受影响；扫码绑号需管理员在后台启用有效 YYB 实例后方可使用。
            </span>
          </div>
          <Badge tone="amber" dot>
            YYB STANDBY
          </Badge>
        </div>
      )}

      {isOverLimit && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[22px] border border-rose/25 bg-rose-soft px-5 py-3.5 text-xs text-rose">
          <div className="flex items-center gap-2.5">
            <AlertTriangle className="size-4 shrink-0" />
            <span>
              当前车位已超限（{accountsQuery.data?.slot_used}/{accountsQuery.data?.slot_effective}），现有账号可继续报名活动，但暂时无法新增外部账号绑定。
            </span>
          </div>
          <PillButton size="sm" variant="danger" onClick={() => navigate({ to: '/me' })}>
            查看车位
          </PillButton>
        </div>
      )}

      {query.isLoading ? (
        <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
          {[1, 2, 3].map((i) => (
            <div key={i} className="skeleton-block h-64" />
          ))}
        </div>
      ) : query.isError ? (
        <Card className="p-8 text-center">
          <MonoLabel className="text-rose">ERROR</MonoLabel>
          <div className="mt-2 text-base font-semibold text-ink">无法加载活动列表</div>
          <p className="mt-1 text-sm text-ink-muted">{(query.error as Error)?.message}</p>
          <PillButton className="mt-5" variant="secondary" onClick={() => query.refetch()}>
            <RefreshCw className="size-3.5" />
            重试
          </PillButton>
        </Card>
      ) : query.data?.items.length ? (
        <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
          {query.data.items.map((item) => {
            const hasDiscount = item.points_cost > 0 && item.pay_points_cost < item.points_cost
            const isPreDeadline = !item.deadline_at || Date.now() <= Date.parse(item.deadline_at)
            const hasPaidCost = item.points_cost > 0 || item.priority_cost > 0
            const isCancelledBefore = !item.enrolled && item.enrollment_status === 'cancelled'
            const supportsYybQr = item.bind_type === 'yyb_qr' || item.channel === 'yyb'

            return (
              <Card key={item.id} interactive className="flex flex-col justify-between p-6">
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <Badge tone={item.enrolled ? 'sage' : isCancelledBefore ? 'amber' : 'neutral'} dot>
                        {item.enrolled
                          ? 'ENROLLED'
                          : isCancelledBefore
                            ? 'CANCELLED'
                            : 'AVAILABLE'}
                      </Badge>
                      <Badge tone="neutral">{item.bind_type.toUpperCase()}</Badge>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {item.min_vip_level > 0 && (
                        <Badge tone="amber">VIP{item.min_vip_level}+</Badge>
                      )}
                      <Badge tone="violet">{item.channel.toUpperCase()}</Badge>
                    </div>
                  </div>

                  <h3 className="mt-4 text-base font-semibold tracking-tight text-ink">{item.name}</h3>
                  <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">{item.description}</p>

                  <div className="mt-4 flex flex-wrap items-center gap-2 font-mono text-[10px] text-ink-muted">
                    <span className="rounded-full bg-bg px-2.5 py-1">{item.schedule_hint}</span>
                    <span className="rounded-full bg-sage-soft px-2.5 py-1 text-sage">
                      {item.reward_hint}
                    </span>
                    <span className="rounded-full bg-bg px-2.5 py-1">{item.enrolled_count} 人参与</span>
                  </div>

                  <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px]">
                    {hasPaidCost && (
                      <span
                        className={cn(
                          'inline-flex items-center gap-1 rounded-full px-2.5 py-0.5',
                          isPreDeadline
                            ? 'bg-sage-soft text-sage'
                            : 'bg-black/[0.04] text-ink-muted',
                        )}
                      >
                        <Clock className="size-3" />
                        {isPreDeadline ? '截止前取消全额退分' : '已过截止·取消不退分'}
                      </span>
                    )}
                    {item.deadline_at && (
                      <span className="font-mono text-[10px] text-ink-faint">
                        截止 {formatTimeShort(item.deadline_at)}
                      </span>
                    )}
                  </div>

                  {item.priority_cost > 0 && (
                    <div className="mt-2 text-[11px] text-ink-muted">
                      可选优先权{' '}
                      <span className="font-mono font-medium text-ink">
                        +{formatPoints(item.priority_cost)} PTS
                      </span>{' '}
                      <span className="text-ink-faint">（原价不参与 VIP 折扣）</span>
                    </div>
                  )}
                </div>

                <div className="mt-5 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-4">
                  <div>
                    <MonoLabel className="block text-[9px] text-ink-faint">COST</MonoLabel>
                    <div className="flex items-baseline gap-1.5 font-mono text-sm font-semibold tabular-nums text-ink">
                      {item.points_cost > 0 ? (
                        <>
                          <span>{formatPoints(item.pay_points_cost)} PTS</span>
                          {hasDiscount && (
                            <span className="text-[11px] font-normal text-ink-faint line-through">
                              {formatPoints(item.points_cost)}
                            </span>
                          )}
                        </>
                      ) : (
                        'FREE'
                      )}
                    </div>
                  </div>

                  <div className="flex items-center gap-1.5">
                    {supportsYybQr && (
                      <PillButton
                        size="icon"
                        variant="secondary"
                        disabled={!canBindMore}
                        onClick={() => openYybQrModal(item)}
                        title={!canBindMore ? '车位已满或已超限，无法新增绑定' : '应用宝扫码绑号'}
                      >
                        <QrCode className="size-3.5" />
                      </PillButton>
                    )}

                    {item.enrolled ? (
                      <>
                        <PillButton
                          size="icon"
                          variant="secondary"
                          onClick={() => openPrefsModal(item)}
                          title="自定义偏好"
                        >
                          <SlidersHorizontal className="size-3.5" />
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          disabled={cancelMutation.isPending}
                          onClick={() => cancelMutation.mutate(item.id)}
                        >
                          取消报名
                        </PillButton>
                      </>
                    ) : (
                      <PillButton
                        size="sm"
                        disabled={enrollMutation.isPending}
                        onClick={() => openEnrollModal(item)}
                      >
                        {isCancelledBefore ? '重新报名' : '立即报名'}
                      </PillButton>
                    )}
                  </div>
                </div>
              </Card>
            )
          })}
        </div>
      ) : (
        <EmptyState
          icon={<Compass className="size-5" />}
          code="NO MATCH"
          title="没有匹配的活动"
          description="尝试切换渠道筛选或清空搜索关键词。"
          action={
            <PillButton
              variant="secondary"
              onClick={() => {
                setChannel('all')
                setCategory('all')
                setEnrolledOnly(false)
                setKeyword('')
              }}
            >
              重置筛选
            </PillButton>
          }
        />
      )}

      {/* Enroll Modal */}
      {enrollingItem && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-sm"
          onClick={() => setEnrollingItem(null)}
        >
          <Card
            className="max-h-[90dvh] w-full max-w-md overflow-y-auto bg-white/95 p-6 shadow-[var(--shadow-soft-hover)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <MonoLabel>ENROLL ACTIVITY</MonoLabel>
                <h3 className="mt-1 text-lg font-semibold text-ink">{enrollingItem.name}</h3>
              </div>
              <button
                type="button"
                onClick={() => setEnrollingItem(null)}
                className="rounded-full p-1.5 text-ink-muted transition-colors hover:bg-black/5 cursor-pointer"
              >
                <X className="size-4" />
              </button>
            </div>

            <div className="mt-4 flex flex-col gap-4">
              <div className="rounded-2xl border border-line bg-bg/70 px-4 py-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="text-ink-muted">基础报名费（VIP 折扣后）</span>
                  <span className="font-mono font-semibold text-ink">
                    {enrollingItem.points_cost > 0
                      ? `${formatPoints(enrollingItem.pay_points_cost)} PTS`
                      : 'FREE'}
                  </span>
                </div>
                {enrollingItem.priority_cost > 0 && (
                  <button
                    type="button"
                    onClick={() => setUsePriority((v) => !v)}
                    className="mt-2.5 flex w-full items-center justify-between rounded-xl border border-line bg-white/80 px-3 py-2 text-left cursor-pointer"
                  >
                    <div>
                      <div className="font-medium text-ink">启用优先队列权</div>
                      <div className="text-[11px] text-ink-muted">
                        +{formatPoints(enrollingItem.priority_cost)} PTS（原价不打折，截止前取消可退）
                      </div>
                    </div>
                    <span
                      className={cn(
                        'flex size-5 shrink-0 items-center justify-center rounded-full border transition-colors',
                        usePriority ? 'border-sage bg-sage text-white' : 'border-line-strong bg-white',
                      )}
                    >
                      {usePriority && <Check className="size-3" />}
                    </span>
                  </button>
                )}
              </div>

              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <MonoLabel>BOUND ACCOUNT</MonoLabel>
                  {(enrollingItem.bind_type === 'yyb_qr' || enrollingItem.channel === 'yyb') && (
                    <button
                      type="button"
                      disabled={!canBindMore}
                      title={!canBindMore ? '车位已满或已超限，无法新增绑定' : '扫码新增 YYB 账号'}
                      onClick={() => {
                        const target = enrollingItem
                        setEnrollingItem(null)
                        openYybQrModal(target)
                      }}
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-violet hover:underline cursor-pointer disabled:cursor-not-allowed disabled:opacity-40 disabled:no-underline"
                    >
                      <QrCode className="size-3" />
                      扫码新增 YYB 账号
                    </button>
                  )}
                </div>
                {boundAccounts.length > 0 ? (
                  <select
                    value={selectedBoundAccountId}
                    onChange={(e) =>
                      setSelectedBoundAccountId(e.target.value ? Number(e.target.value) : '')
                    }
                    className="h-11 w-full rounded-2xl border border-line-strong bg-white px-4 text-sm text-ink outline-none focus:border-pill/40"
                  >
                    <option value="">不指定具体绑定账号</option>
                    {boundAccounts.map((acc) => (
                      <option key={acc.id} value={acc.id}>
                        [{acc.channel.toUpperCase()}] {acc.nickname || acc.external_ref}
                      </option>
                    ))}
                  </select>
                ) : (
                  <div className="rounded-2xl border border-line bg-bg/60 px-3.5 py-2.5 text-xs text-ink-muted">
                    当前暂无已绑定外部账号，可直接报名或先点击上方扫码绑定应用宝账号。
                  </div>
                )}
              </div>

              <div>
                <MonoLabel className="mb-2 block">PREFERRED WINDOW</MonoLabel>
                <div className="flex flex-wrap gap-1.5">
                  {WINDOWS.map((win) => (
                    <button
                      key={win}
                      type="button"
                      onClick={() => setDraftPrefs((p) => ({ ...p, preferred_window: win }))}
                      className={cn(
                        'rounded-full px-3 py-1.5 font-mono text-xs transition-all cursor-pointer',
                        draftPrefs.preferred_window === win
                          ? 'pill-primary'
                          : 'border border-line bg-bg/80 text-ink-muted',
                      )}
                    >
                      {win}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <MonoLabel className="mb-1.5 block">REMARK (OPTIONAL)</MonoLabel>
                <Input
                  value={draftPrefs.remark}
                  onChange={(e) => setDraftPrefs((p) => ({ ...p, remark: e.target.value }))}
                  placeholder="可选备注，例如执行时段或门店偏好"
                />
              </div>
            </div>

            <div className="mt-6 flex items-center justify-between gap-2 border-t border-line pt-4">
              <div className="font-mono text-xs text-ink-muted">
                合计{' '}
                <strong className="text-ink">
                  {formatPoints(
                    enrollingItem.pay_points_cost +
                      (usePriority ? enrollingItem.priority_cost : 0),
                  )}{' '}
                  PTS
                </strong>
              </div>
              <div className="flex gap-2">
                <PillButton variant="secondary" onClick={() => setEnrollingItem(null)}>
                  取消
                </PillButton>
                <PillButton
                  disabled={enrollMutation.isPending}
                  onClick={() =>
                    enrollMutation.mutate({
                      id: enrollingItem.id,
                      preferences: draftPrefs,
                      use_priority: usePriority,
                      bound_account_id:
                        selectedBoundAccountId === '' ? null : Number(selectedBoundAccountId),
                    })
                  }
                >
                  <Sparkles className="size-3.5" />
                  {enrollMutation.isPending ? '提交中…' : '确认报名'}
                </PillButton>
              </div>
            </div>
          </Card>
        </div>
      )}

      {/* Preferences Modal (Enrolled activities) */}
      {editingPrefsItem && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-sm"
          onClick={() => setEditingPrefsItem(null)}
        >
          <Card
            className="max-h-[90dvh] w-full max-w-md overflow-y-auto bg-white/95 p-6 shadow-[var(--shadow-soft-hover)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <MonoLabel>PREFERENCES</MonoLabel>
                <h3 className="mt-1 text-lg font-semibold text-ink">{editingPrefsItem.name}</h3>
              </div>
              <button
                type="button"
                onClick={() => setEditingPrefsItem(null)}
                className="rounded-full p-1.5 text-ink-muted transition-colors hover:bg-black/5 cursor-pointer"
              >
                <X className="size-4" />
              </button>
            </div>

            <div className="mt-5 flex flex-col gap-4">
              <div>
                <MonoLabel className="mb-2 block">PREFERRED WINDOW</MonoLabel>
                <div className="flex flex-wrap gap-1.5">
                  {WINDOWS.map((win) => (
                    <button
                      key={win}
                      type="button"
                      onClick={() => setDraftPrefs((p) => ({ ...p, preferred_window: win }))}
                      className={cn(
                        'rounded-full px-3 py-1.5 font-mono text-xs transition-all cursor-pointer',
                        draftPrefs.preferred_window === win
                          ? 'pill-primary'
                          : 'border border-line bg-bg/80 text-ink-muted',
                      )}
                    >
                      {win}
                    </button>
                  ))}
                </div>
              </div>

              <div>
                <MonoLabel className="mb-1.5 block">MAX BUDGET (YUAN)</MonoLabel>
                <Input
                  type="number"
                  min={0}
                  max={500}
                  value={draftPrefs.max_budget_yuan}
                  onChange={(e) =>
                    setDraftPrefs((p) => ({ ...p, max_budget_yuan: Number(e.target.value) || 0 }))
                  }
                />
              </div>

              <div className="flex flex-col gap-2">
                <button
                  type="button"
                  onClick={() => setDraftPrefs((p) => ({ ...p, auto_retry: !p.auto_retry }))}
                  className="flex items-center justify-between rounded-2xl border border-line bg-bg/60 px-4 py-3 text-sm cursor-pointer"
                >
                  <span>命中失败自动重试</span>
                  <span
                    className={cn(
                      'flex size-5 items-center justify-center rounded-full border transition-colors',
                      draftPrefs.auto_retry ? 'border-sage bg-sage text-white' : 'border-line-strong bg-white',
                    )}
                  >
                    {draftPrefs.auto_retry && <Check className="size-3" />}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => setDraftPrefs((p) => ({ ...p, notify_on_hit: !p.notify_on_hit }))}
                  className="flex items-center justify-between rounded-2xl border border-line bg-bg/60 px-4 py-3 text-sm cursor-pointer"
                >
                  <span>成功后推送通知</span>
                  <span
                    className={cn(
                      'flex size-5 items-center justify-center rounded-full border transition-colors',
                      draftPrefs.notify_on_hit ? 'border-sage bg-sage text-white' : 'border-line-strong bg-white',
                    )}
                  >
                    {draftPrefs.notify_on_hit && <Check className="size-3" />}
                  </span>
                </button>
              </div>

              <div>
                <MonoLabel className="mb-1.5 block">REMARK</MonoLabel>
                <Input
                  value={draftPrefs.remark}
                  onChange={(e) => setDraftPrefs((p) => ({ ...p, remark: e.target.value }))}
                  placeholder="可选备注"
                />
              </div>
            </div>

            <div className="mt-6 flex justify-end gap-2">
              <PillButton variant="secondary" onClick={() => setEditingPrefsItem(null)}>
                取消
              </PillButton>
              <PillButton
                disabled={savePrefsMutation.isPending}
                onClick={() =>
                  savePrefsMutation.mutate({ id: editingPrefsItem.id, prefs: draftPrefs })
                }
              >
                {savePrefsMutation.isPending ? '保存中…' : '保存偏好'}
              </PillButton>
            </div>
          </Card>
        </div>
      )}

      {/* YYB In-Activity QR Binding Modal */}
      {qrModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/25 p-4 backdrop-blur-sm"
          onClick={closeYybQrModal}
        >
          <Card
            className="max-h-[90dvh] w-full max-w-md overflow-y-auto bg-white/95 p-6 shadow-[var(--shadow-soft-hover)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <MonoLabel>YYB ACCOUNT BINDING</MonoLabel>
                <h3 className="mt-1 text-lg font-semibold text-ink">
                  {qrTarget ? `${qrTarget.name} · 扫码绑号` : '应用宝扫码绑号'}
                </h3>
              </div>
              <button
                type="button"
                onClick={closeYybQrModal}
                className="rounded-full p-1.5 text-ink-muted transition-colors hover:bg-black/5 cursor-pointer"
              >
                <X className="size-4" />
              </button>
            </div>

            {sse.state === 'reconnecting' && !isQrTerminal && qrSession && (
              <div className="mt-3 flex items-center gap-2 rounded-2xl border border-amber/25 bg-amber-soft px-3.5 py-2 text-xs text-amber">
                <WifiOff className="size-3.5 shrink-0" />
                <span>SSE 实时通道重连中（第 {sse.retryCount} 次），已自动切换 REST 轮询兜底…</span>
              </div>
            )}

            {qrStartError ? (
              <div className="mt-5 flex flex-col items-center rounded-[22px] border border-rose/20 bg-rose-soft/50 p-6 text-center">
                <XCircle className="size-9 text-rose" />
                <div className="mt-3 text-sm font-semibold text-ink">{qrStartError.message}</div>
                <MonoLabel className="mt-1 text-[10px] text-rose">{qrStartError.code}</MonoLabel>
                <p className="mt-2 text-xs text-ink-muted">
                  {qrStartError.code === 'SLOT_LIMIT_EXCEEDED'
                    ? '您的车位已满或处于超限状态，请先前往个人中心解绑旧账号或升级/扩容车位。'
                    : '当应用宝端点处于 STANDBY / DEGRADED / DISABLED 时，请等待管理员启用端点后再试。'}
                </p>
                <div className="mt-5 flex flex-wrap justify-center gap-2">
                  {qrStartError.code === 'SLOT_LIMIT_EXCEEDED' && (
                    <PillButton
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        closeYybQrModal()
                        navigate({ to: '/me' })
                      }}
                    >
                      管理车位
                    </PillButton>
                  )}
                  <PillButton
                    size="sm"
                    disabled={startQrMutation.isPending}
                    onClick={() => triggerStartQr(qrTarget)}
                  >
                    <RefreshCw className={cn('size-3.5', startQrMutation.isPending && 'animate-spin')} />
                    重试生成
                  </PillButton>
                </div>
              </div>
            ) : (
              <div className="mt-5 flex flex-col items-center text-center">
                <div className="mb-4 flex flex-wrap items-center justify-center gap-2">
                  <Badge tone={qrStatusInfo.tone} dot>
                    {qrStatusInfo.label}
                  </Badge>
                  {qrSession && !isQrTerminal && (
                    <MonoLabel className="text-[10px] text-ink-faint">
                      {qrCountdown}s · SSE {sse.state === 'open' ? 'LIVE' : sse.state.toUpperCase()}
                    </MonoLabel>
                  )}
                </div>

                <div className="relative flex size-[224px] items-center justify-center overflow-hidden rounded-[22px] border border-line bg-white p-3 shadow-[inset_0_1px_2px_rgba(0,0,0,0.03)]">
                  {startQrMutation.isPending ? (
                    <div className="flex flex-col items-center gap-2 text-ink-muted">
                      <RefreshCw className="size-7 animate-spin opacity-60" />
                      <span className="text-xs">正在生成二维码…</span>
                    </div>
                  ) : qrSession && qrStatus !== 'expired' && qrStatus !== 'cancelled' ? (
                    <img
                      src={`${qrSession.qr_image_url}?t=${qrCacheBust}`}
                      alt="应用宝绑定二维码"
                      className={cn(
                        'size-full rounded-xl object-contain transition-opacity duration-300',
                        (qrStatus === 'confirmed' || qrStatus === 'failed') && 'opacity-20',
                      )}
                    />
                  ) : (
                    <div className="flex flex-col items-center gap-2 text-ink-muted">
                      <QrCode className="size-8 opacity-40" />
                      <span className="text-xs">
                        {qrStatus === 'expired' ? '二维码已过期' : '扫码已取消'}
                      </span>
                    </div>
                  )}

                  {qrStatus === 'confirmed' && (
                    <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-white/80 backdrop-blur-sm">
                      <CheckCircle2 className="size-10 text-sage" />
                      <MonoLabel className="text-sage">BIND CONFIRMED</MonoLabel>
                      {(qrMeta.nickname || qrMeta.external_ref) && (
                        <div className="px-3 text-xs font-medium text-ink">
                          {qrMeta.nickname || qrMeta.external_ref}
                        </div>
                      )}
                    </div>
                  )}

                  {qrStatus === 'failed' && (
                    <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-white/85 px-4 backdrop-blur-sm">
                      <XCircle className="size-10 text-rose" />
                      <MonoLabel className="text-rose">BIND FAILED</MonoLabel>
                      {qrMeta.error_message && (
                        <div className="text-xs text-rose">{qrMeta.error_message}</div>
                      )}
                    </div>
                  )}
                </div>

                <p className="mt-4 text-xs text-ink-muted">
                  {qrStatus === 'failed' && qrMeta.error_message
                    ? qrMeta.error_message
                    : qrStatusInfo.hint}
                </p>

                <div className="mt-5 flex w-full flex-wrap gap-2">
                  {qrSession && !isQrTerminal && (
                    <>
                      <PillButton
                        variant="secondary"
                        className="flex-1"
                        disabled={refreshQrStatusMutation.isPending}
                        onClick={() => refreshQrStatusMutation.mutate(qrSession.session_id)}
                      >
                        <RefreshCw
                          className={cn(
                            'size-3.5',
                            refreshQrStatusMutation.isPending && 'animate-spin',
                          )}
                        />
                        刷新状态
                      </PillButton>
                      <PillButton
                        variant="danger"
                        className="flex-1"
                        disabled={cancelQrMutation.isPending}
                        onClick={() => cancelQrMutation.mutate(qrSession.session_id)}
                      >
                        取消扫码
                      </PillButton>
                    </>
                  )}

                  {isQrTerminal && qrStatus !== 'confirmed' && (
                    <PillButton
                      className="w-full"
                      disabled={startQrMutation.isPending}
                      onClick={() => triggerStartQr(qrTarget)}
                    >
                      <RefreshCw className="size-3.5" />
                      重新生成二维码
                    </PillButton>
                  )}

                  {qrStatus === 'confirmed' && (
                    <PillButton className="w-full" onClick={closeYybQrModal}>
                      完成并返回活动中心
                    </PillButton>
                  )}
                </div>
              </div>
            )}
          </Card>
        </div>
      )}
    </div>
  )
}
