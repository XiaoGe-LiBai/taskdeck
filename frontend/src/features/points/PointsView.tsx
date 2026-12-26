import type { PointsSummaryResponse, UserProfile } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  ArrowDownLeft,
  ArrowUpRight,
  CalendarCheck2,
  ChevronLeft,
  ChevronRight,
  Clock,
  CreditCard,
  Flame,
  Gift,
  RefreshCw,
  Sparkles,
  Ticket,
  Wand2,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  authMe,
  getCheckinCalendar,
  getPointsSummary,
  listMyAccounts,
  listPointTransactions,
  performCheckIn,
  purchaseProduct,
  redeemCard,
  playLuckyFlip,
} from '@/lib/api/sdk.gen'
import { MembershipPassCard } from '@/components/bento/MembershipPassCard'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { ApiError, parseApiError, unwrapOrThrow } from '@/lib/apiClient'
import { cn, formatPoints, formatTimeShort } from '@/lib/utils'

const FLIP_CARDS = [
  { id: 'card_1', label: 'A', subtitle: '星轨卡' },
  { id: 'card_2', label: 'B', subtitle: '琥珀卡' },
  { id: 'card_3', label: 'C', subtitle: '翡翠卡' },
] as const

export function PointsView() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { push } = useToast()

  const [cardCode, setCardCode] = useState('')
  const [txPage, setTxPage] = useState(1)
  const txPageSize = 12
  const [cooldownLeft, setCooldownLeft] = useState(0)
  const [lastFlip, setLastFlip] = useState<{
    choice: string
    outcome: string
    reward: number
    message: string
  } | null>(null)
  const [selectedAccountId, setSelectedAccountId] = useState<number | ''>('')

  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: async () => unwrapOrThrow(await authMe()),
    staleTime: 30_000,
  })

  const summaryQuery = useQuery({
    queryKey: ['points-summary'],
    queryFn: async () => unwrapOrThrow(await getPointsSummary()),
  })

  const calendarQuery = useQuery({
    queryKey: ['checkin-calendar'],
    queryFn: async () => unwrapOrThrow(await getCheckinCalendar()),
  })

  const accountsQuery = useQuery({
    queryKey: ['my-accounts'],
    queryFn: async () => unwrapOrThrow(await listMyAccounts()),
  })

  const txQuery = useQuery({
    queryKey: ['transactions', txPage, txPageSize],
    queryFn: async () =>
      unwrapOrThrow(await listPointTransactions({ query: { page: txPage, size: txPageSize } })),
  })

  useEffect(() => {
    const initial = summaryQuery.data?.lucky_flip.cooldown_remaining ?? 0
    if (initial > 0) {
      setCooldownLeft((prev) => Math.max(prev, initial))
    }
  }, [summaryQuery.data?.lucky_flip.cooldown_remaining])

  const isCoolingDown = cooldownLeft > 0

  useEffect(() => {
    if (!isCoolingDown) return
    const timer = window.setInterval(() => {
      setCooldownLeft((prev) => (prev > 1 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [isCoolingDown])

  useEffect(() => {
    const items = accountsQuery.data?.items ?? []
    if (items.length > 0 && selectedAccountId === '') {
      setSelectedAccountId(items[0].id)
    }
  }, [accountsQuery.data?.items, selectedAccountId])

  const invalidateAll = () => {
    qc.invalidateQueries({ queryKey: ['points-summary'] })
    qc.invalidateQueries({ queryKey: ['checkin-calendar'] })
    qc.invalidateQueries({ queryKey: ['transactions'] })
    qc.invalidateQueries({ queryKey: ['dashboard'], refetchType: 'inactive' })
    qc.invalidateQueries({ queryKey: ['me'] })
    qc.invalidateQueries({ queryKey: ['my-accounts'], refetchType: 'inactive' })
  }

  const checkInMutation = useMutation({
    mutationFn: async (kind: 'daily' | 'gamble') =>
      unwrapOrThrow(await performCheckIn({ body: { kind } })),
    onMutate: async (kind) => {
      await qc.cancelQueries({ queryKey: ['points-summary'] })
      const prev = qc.getQueryData<PointsSummaryResponse>(['points-summary'])
      if (prev && !prev.checked_in_today && kind === 'daily') {
        const est = Math.floor(prev.daily_base_reward * prev.signin_mult)
        qc.setQueryData<PointsSummaryResponse>(['points-summary'], {
          ...prev,
          checked_in_today: true,
          streak_days: prev.streak_days + 1,
          today_reward: est,
          balance: prev.balance + est,
        })
      }
      return { prev }
    },
    onSuccess: (res) => {
      push(res.message, 'sage')
      invalidateAll()
    },
    onError: (err: Error, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(['points-summary'], ctx.prev)
      push(err.message, 'amber')
    },
  })

  const flipMutation = useMutation({
    mutationFn: async (choice: string) =>
      unwrapOrThrow(await playLuckyFlip({ body: { choice } })),
    onSuccess: (res) => {
      setLastFlip({
        choice: res.choice,
        outcome: res.outcome,
        reward: res.reward,
        message: res.message,
      })
      if (res.cooldown_seconds > 0 && res.remaining_plays > 0 && res.remaining_cap > 0) {
        setCooldownLeft(res.cooldown_seconds)
      }
      push(res.message, res.reward > 0 ? 'sage' : 'neutral')
      invalidateAll()
    },
    onError: (rawErr: unknown) => {
      const err: ApiError = parseApiError(rawErr, '翻牌失败')
      if (err.status === 429 || err.code === 'MINIGAME_COOLDOWN') {
        const matched = err.message.match(/(\d+)\s*秒/)
        const sec = err.retryAfter ?? (matched ? Number(matched[1]) : 30)
        if (sec > 0) setCooldownLeft(sec)
      }
      push(err.message, err.status === 429 ? 'amber' : 'rose')
    },
  })

  const redeemMutation = useMutation({
    mutationFn: async () => unwrapOrThrow(await redeemCard({ body: { code: cardCode.trim() } })),
    onSuccess: (res) => {
      setCardCode('')
      push(res.message, 'sage', `+${formatPoints(res.added_points)} PTS`)
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const purchaseMutation = useMutation({
    mutationFn: async ({ productId, accountId }: { productId: number; accountId?: number }) =>
      unwrapOrThrow(
        await purchaseProduct({
          body: { product_id: productId, account_id: accountId ?? null },
        }),
      ),
    onSuccess: (res) => {
      push(
        res.message,
        'sage',
        `实付 ${formatPoints(res.paid)} PTS · 剩余 ${formatPoints(res.balance)} PTS`,
      )
      invalidateAll()
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  if (summaryQuery.isLoading) {
    return (
      <div className="flex flex-col gap-5">
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="skeleton-block h-72 lg:col-span-5" />
          <div className="skeleton-block h-72 lg:col-span-7" />
        </div>
        <div className="skeleton-block h-52" />
        <div className="skeleton-block h-56" />
      </div>
    )
  }

  if (summaryQuery.isError || !summaryQuery.data) {
    return (
      <Card className="p-8 text-center">
        <MonoLabel className="text-rose">ERROR</MonoLabel>
        <div className="mt-2 text-base font-semibold text-ink">无法加载积分中心</div>
        <p className="mt-1 text-sm text-ink-muted">
          {(summaryQuery.error as Error)?.message ?? '网络异常'}
        </p>
        <PillButton className="mt-5" variant="secondary" onClick={() => summaryQuery.refetch()}>
          <RefreshCw className="size-3.5" />
          重试
        </PillButton>
      </Card>
    )
  }

  const s = summaryQuery.data
  const passUser: UserProfile = meQuery.data
    ? {
        ...meQuery.data,
        points_balance: s.balance,
        points_spent: s.spent,
        slot_total: s.slot_total,
        slot_used: s.slot_used,
        slot_effective: s.slot_effective,
        over_limit: s.over_limit ?? meQuery.data.over_limit,
        vip_level: s.vip_level,
        vip_level_name: s.vip_level_name,
        vip_code: s.vip_code,
        vip_expire: s.vip_expire,
        signin_mult: s.signin_mult,
        pay_bps: s.pay_bps,
      }
    : {
        id: 0,
        email: '',
        nickname: '',
        role: 'user',
        status: 'normal',
        points_balance: s.balance,
        points_spent: s.spent,
        slot_total: s.slot_total,
        slot_used: s.slot_used,
        slot_effective: s.slot_effective,
        over_limit: s.over_limit ?? false,
        vip_level: s.vip_level,
        vip_level_name: s.vip_level_name,
        vip_code: s.vip_code,
        vip_expire: s.vip_expire,
        signin_mult: s.signin_mult,
        pay_bps: s.pay_bps,
        member_no: `DISCOUNT ${(s.pay_bps / 100).toFixed(0)}%`,
        created_at: '',
      }

  const flip = s.lucky_flip
  const flipDisabled =
    flipMutation.isPending ||
    cooldownLeft > 0 ||
    flip.remaining_plays <= 0 ||
    flip.remaining_cap <= 0

  const boundAccounts = accountsQuery.data?.items ?? []
  const txTotal = txQuery.data?.total ?? 0
  const txTotalPages = Math.max(1, Math.ceil(txTotal / txPageSize))

  return (
    <div className="flex flex-col gap-5">
      <div className="grid gap-5 lg:grid-cols-12">
        <div className="flex flex-col gap-5 lg:col-span-5">
          <MembershipPassCard compact user={passUser} />

          <Card>
            <CardHeaderMeta
              eyebrow="REDEEM CODE"
              title="兑换积分卡密"
              right={<Ticket className="size-4 text-ink-muted" />}
            />
            <form
              className="mt-4 flex flex-col gap-2.5 sm:flex-row"
              onSubmit={(e) => {
                e.preventDefault()
                if (cardCode.trim()) redeemMutation.mutate()
              }}
            >
              <Input
                value={cardCode}
                onChange={(e) => setCardCode(e.target.value)}
                placeholder="输入积分卡密（区分批次校验）"
                className="font-mono text-xs uppercase"
              />
              <PillButton
                type="submit"
                className="shrink-0"
                disabled={!cardCode.trim() || redeemMutation.isPending}
              >
                {redeemMutation.isPending ? '兑换中…' : '兑换'}
              </PillButton>
            </form>
          </Card>
        </div>

        <Card className="flex flex-col justify-between lg:col-span-7">
          <div>
            <CardHeaderMeta
              eyebrow={`CHECK-IN · ${calendarQuery.data?.month ?? 'ASIA/SHANGHAI'}`}
              title="每日签到与惊喜池"
              right={
                <Badge tone={s.checked_in_today ? 'sage' : 'amber'} dot>
                  {s.checked_in_today ? 'COMPLETED' : 'READY'}
                </Badge>
              }
            />

            <div className="mt-5 flex flex-wrap items-center justify-between gap-4 rounded-[20px] border border-line bg-bg/70 p-4">
              <div className="flex items-center gap-3">
                <span className="flex size-11 items-center justify-center rounded-2xl bg-amber-soft text-amber">
                  <Flame className="size-5" />
                </span>
                <div>
                  <div className="text-sm font-semibold text-ink">
                    当前连签 <span className="font-mono tabular-nums">{s.streak_days}</span> 天
                  </div>
                  <div className="text-xs text-ink-muted">
                    日常基础 {formatPoints(s.daily_base_reward)} PTS · VIP 倍率 {s.signin_mult}x
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <PillButton
                  disabled={s.checked_in_today || checkInMutation.isPending}
                  onClick={() => checkInMutation.mutate('daily')}
                >
                  <CalendarCheck2 className="size-4" />
                  {s.checked_in_today ? '今日已签' : '日常签到'}
                </PillButton>
                <PillButton
                  variant="secondary"
                  disabled={s.checked_in_today || checkInMutation.isPending}
                  onClick={() => checkInMutation.mutate('gamble')}
                >
                  <Gift className="size-4" />
                  惊喜签到
                </PillButton>
              </div>
            </div>

            <div className="mt-3 rounded-2xl border border-line bg-white/65 px-3.5 py-2 text-[11px] leading-relaxed text-ink-muted">
              日常签到按 <span className="font-mono text-ink">Math.floor((基础 + 连签加成) × VIP倍率)</span> 向下取整；
              惊喜签到从非负池 <span className="font-mono text-ink">[0, 0, 0.50, 1.00, 1.50, 2.00] PTS</span> 随机抽取（不倒扣，不乘 VIP 倍率）。
            </div>

            {calendarQuery.isLoading ? (
              <div className="mt-4 grid grid-cols-7 gap-2">
                {Array.from({ length: 14 }).map((_, idx) => (
                  <div key={idx} className="skeleton-block h-10" />
                ))}
              </div>
            ) : (
              <div className="mt-4 grid grid-cols-7 gap-2">
                {calendarQuery.data?.days.map((day) => (
                  <div
                    key={day.date}
                    title={
                      day.checked
                        ? `${day.date} · ${day.kind === 'gamble' ? '惊喜' : '日常'} +${formatPoints(day.reward)} PTS`
                        : day.date
                    }
                    className={cn(
                      'flex h-10 flex-col items-center justify-center rounded-xl border font-mono text-xs transition-colors',
                      day.checked
                        ? 'border-sage/30 bg-sage-soft font-semibold text-sage'
                        : 'border-line bg-white/60 text-ink-muted',
                    )}
                  >
                    <span>{Number(day.date.slice(-2))}</span>
                    {day.checked && (
                      <span className="text-[8px] leading-none opacity-80">
                        {day.kind === 'gamble' ? 'SURPRISE' : 'DAILY'}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </Card>
      </div>

      {/* Lucky Flip Minigame */}
      <Card>
        <CardHeaderMeta
          eyebrow="LUCKY FLIP MINIGAME"
          title="幸运翻牌挑战"
          right={
            <div className="flex flex-wrap items-center gap-2">
              {cooldownLeft > 0 && (
                <Badge tone="amber" dot>
                  <Clock className="size-3" />
                  冷却 {cooldownLeft}s
                </Badge>
              )}
              <Badge tone={flip.remaining_plays > 0 && flip.remaining_cap > 0 ? 'violet' : 'neutral'}>
                今日剩余 {flip.remaining_plays}/{flip.daily_limit} 次
              </Badge>
            </div>
          }
        />

        <div className="mt-3 flex flex-wrap items-center gap-3 text-xs text-ink-muted">
          <span>
            今日已获 <strong className="font-mono text-ink">{formatPoints(flip.earned_today)}</strong> /{' '}
            <span className="font-mono">{formatPoints(flip.daily_cap)}</span> PTS 封顶
          </span>
          <span>·</span>
          <span>单次最高 {formatPoints(flip.max_single_reward)} PTS</span>
          <span>·</span>
          <span>冷却 {flip.cooldown_seconds}s</span>
        </div>

        <div className="mt-5 grid gap-3 sm:grid-cols-3">
          {FLIP_CARDS.map((card) => {
            const isLast = lastFlip?.choice === card.id
            return (
              <button
                key={card.id}
                type="button"
                disabled={flipDisabled}
                onClick={() => flipMutation.mutate(card.id)}
                className={cn(
                  'group flex flex-col items-center justify-between rounded-[22px] border p-5 text-center transition-all duration-200',
                  flipDisabled
                    ? 'cursor-not-allowed border-line bg-bg/60 opacity-60'
                    : 'cursor-pointer border-line bg-white/85 hover:-translate-y-0.5 hover:border-pill/25 hover:bg-white hover:shadow-[var(--shadow-soft)]',
                  isLast && 'border-violet/35 bg-violet-soft/40',
                )}
              >
                <div className="flex w-full items-center justify-between">
                  <MonoLabel className="text-[10px]">CARD {card.label}</MonoLabel>
                  <Wand2 className="size-3.5 text-ink-faint transition-colors group-hover:text-violet" />
                </div>
                <div className="my-4 flex size-14 items-center justify-center rounded-2xl bg-pill font-mono text-lg font-semibold text-white shadow-[var(--shadow-pill)]">
                  {card.label}
                </div>
                <div className="text-sm font-medium text-ink">{card.subtitle}</div>
                <div className="mt-1 text-[11px] text-ink-muted">
                  {flipMutation.isPending
                    ? '翻开中…'
                    : cooldownLeft > 0
                      ? `${cooldownLeft}s 后可翻牌`
                      : flip.remaining_plays <= 0
                        ? '今日次数已用完'
                        : flip.remaining_cap <= 0
                          ? '已达今日产出上限'
                          : '点击翻开'}
                </div>
              </button>
            )
          })}
        </div>

        {lastFlip && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/65 px-4 py-3 text-xs">
            <div className="flex items-center gap-2">
              <Badge tone={lastFlip.reward > 0 ? 'sage' : 'neutral'} dot>
                {lastFlip.outcome.toUpperCase()}
              </Badge>
              <span className="text-ink">{lastFlip.message}</span>
            </div>
            <span className="font-mono font-semibold text-sage">
              +{formatPoints(lastFlip.reward)} PTS
            </span>
          </div>
        )}
      </Card>

      {/* Packages / Products */}
      <div>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 px-1">
          <div className="flex items-center gap-2">
            <MonoLabel>PASS & CAPACITY PACKAGES</MonoLabel>
            <Badge tone="violet">VIP DISCOUNT ACTIVE</Badge>
          </div>
          <div className="flex items-center gap-1.5 text-[11px] text-ink-muted">
            <CreditCard className="size-3.5" />
            <span>积分实时抵扣开通（在线支付回调通道已预留）</span>
          </div>
        </div>

        {s.products.length > 0 ? (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {s.products.map((prod) => {
              const isVip = prod.product_type === 'vip'
              const needsAccount = prod.product_type === 'membership'
              const canPurchaseMembership = !needsAccount || boundAccounts.length > 0
              return (
                <Card
                  key={prod.id}
                  interactive
                  className={cn(
                    'flex flex-col justify-between p-5',
                    isVip && prod.badge === 'BEST VALUE' && 'border-pill/20 bg-white',
                  )}
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <Badge tone={prod.badge === 'BEST VALUE' ? 'dark' : isVip ? 'violet' : 'neutral'}>
                        {prod.badge || prod.product_type.toUpperCase()}
                      </Badge>
                      <Sparkles className="size-4 text-ink-faint" />
                    </div>
                    <h3 className="mt-3 text-base font-semibold text-ink">{prod.name}</h3>
                    <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">{prod.description}</p>

                    {needsAccount && (
                      <div className="mt-3">
                        <MonoLabel className="mb-1 block text-[9px] text-ink-faint">
                          TARGET BOUND ACCOUNT
                        </MonoLabel>
                        {boundAccounts.length > 0 ? (
                          <select
                            value={selectedAccountId}
                            onChange={(e) => setSelectedAccountId(Number(e.target.value))}
                            className="h-9 w-full rounded-xl border border-line-strong bg-white px-3 text-xs text-ink outline-none focus:border-pill/40"
                          >
                            {boundAccounts.map((acc) => (
                              <option key={acc.id} value={acc.id}>
                                [{acc.channel.toUpperCase()}] {acc.nickname || acc.external_ref}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <button
                            type="button"
                            onClick={() => navigate({ to: '/activities' })}
                            className="w-full rounded-xl border border-amber/25 bg-amber-soft px-3 py-2 text-left text-[11px] text-amber cursor-pointer"
                          >
                            请先在活动中心绑定外部账号后再购买成员套餐 →
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  <div className="mt-5 border-t border-line pt-4">
                    <div className="flex items-baseline gap-2">
                      <span className="font-mono text-2xl font-semibold tabular-nums text-ink">
                        {formatPoints(prod.pay_price)}
                      </span>
                      <MonoLabel className="text-[10px]">PTS</MonoLabel>
                      {prod.discounted && (
                        <span className="font-mono text-xs text-ink-faint line-through">
                          {formatPoints(prod.list_price)}
                        </span>
                      )}
                    </div>
                    <PillButton
                      className="mt-3 w-full"
                      variant={isVip ? 'primary' : 'secondary'}
                      disabled={
                        purchaseMutation.isPending ||
                        !canPurchaseMembership ||
                        prod.status === 'disabled'
                      }
                      onClick={() =>
                        purchaseMutation.mutate({
                          productId: prod.id,
                          accountId: needsAccount && selectedAccountId !== '' ? Number(selectedAccountId) : undefined,
                        })
                      }
                    >
                      {prod.status === 'disabled' ? '暂未上架' : '立即兑换开通'}
                    </PillButton>
                  </div>
                </Card>
              )
            })}
          </div>
        ) : (
          <EmptyState
            icon={<CreditCard className="size-5" />}
            code="NO PRODUCTS"
            title="暂无可兑换套餐"
            description="管理员暂未上架会员或车位扩容商品。"
          />
        )}
      </div>

      {/* Points Ledger */}
      <div>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 px-1">
          <MonoLabel>POINTS LEDGER</MonoLabel>
          <div className="flex items-center gap-2">
            <MonoLabel className="text-ink-faint">{txTotal} RECORDS</MonoLabel>
            {txTotalPages > 1 && (
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  disabled={txPage <= 1}
                  onClick={() => setTxPage((p) => Math.max(1, p - 1))}
                  className="flex size-7 items-center justify-center rounded-full border border-line bg-white/80 text-ink-muted transition-colors hover:bg-white hover:text-ink disabled:opacity-40 cursor-pointer"
                  aria-label="上一页"
                >
                  <ChevronLeft className="size-3.5" />
                </button>
                <span className="px-1.5 font-mono text-[11px] text-ink-muted">
                  {txPage}/{txTotalPages}
                </span>
                <button
                  type="button"
                  disabled={txPage >= txTotalPages}
                  onClick={() => setTxPage((p) => Math.min(txTotalPages, p + 1))}
                  className="flex size-7 items-center justify-center rounded-full border border-line bg-white/80 text-ink-muted transition-colors hover:bg-white hover:text-ink disabled:opacity-40 cursor-pointer"
                  aria-label="下一页"
                >
                  <ChevronRight className="size-3.5" />
                </button>
              </div>
            )}
          </div>
        </div>

        {txQuery.isLoading ? (
          <div className="grid gap-3 sm:grid-cols-2">
            {[1, 2, 3, 4].map((i) => (
              <div key={i} className="skeleton-block h-20" />
            ))}
          </div>
        ) : txQuery.isError ? (
          <Card className="p-6 text-center">
            <div className="text-sm font-medium text-rose">积分流水加载失败</div>
            <p className="mt-1 text-xs text-ink-muted">{(txQuery.error as Error)?.message}</p>
            <PillButton size="sm" variant="secondary" className="mt-3" onClick={() => txQuery.refetch()}>
              重试
            </PillButton>
          </Card>
        ) : txQuery.data?.items.length ? (
          <div className="grid gap-3 sm:grid-cols-2">
            {txQuery.data.items.map((tx) => {
              const positive = tx.amount >= 0
              return (
                <div
                  key={tx.id}
                  className="glass-card flex items-center justify-between gap-4 px-5 py-4"
                >
                  <div className="flex min-w-0 items-center gap-3.5">
                    <span
                      className={cn(
                        'flex size-10 shrink-0 items-center justify-center rounded-2xl',
                        positive ? 'bg-sage-soft text-sage' : 'bg-amber-soft text-amber',
                      )}
                    >
                      {positive ? <ArrowDownLeft className="size-4" /> : <ArrowUpRight className="size-4" />}
                    </span>
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium text-ink">
                        {tx.note || tx.type_label}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[10px] text-ink-muted">
                        <span className="rounded-full bg-bg px-2 py-0.5 text-ink uppercase">
                          {tx.type_label}
                        </span>
                        <span>操作人 {tx.operator_label}</span>
                        <span>·</span>
                        <span>{formatTimeShort(tx.created_at)}</span>
                      </div>
                    </div>
                  </div>
                  <div className="shrink-0 text-right">
                    <div
                      className={cn(
                        'font-mono text-base font-semibold tabular-nums',
                        positive ? 'text-sage' : 'text-ink',
                      )}
                    >
                      {positive ? '+' : ''}
                      {formatPoints(tx.amount)}
                    </div>
                    <div className="mt-0.5 font-mono text-[10px] tabular-nums text-ink-faint">
                      余额 {formatPoints(tx.balance_after)}
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <EmptyState
            icon={<Sparkles className="size-5" />}
            code="NO LEDGER"
            title="暂无积分流水"
            description="完成每日签到、翻牌挑战或兑换卡密后，收支记录将在此以卡片形式展示。"
          />
        )}
      </div>
    </div>
  )
}
