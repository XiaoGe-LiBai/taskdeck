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
  getPointsSummary,
  listMyAccounts,
  listPointTransactions,
  listPublicProducts,
  performCheckIn,
  purchaseProduct,
  redeemCard,
  playLuckyFlip,
} from '@/lib/api/sdk.gen'
import { triggerCelebrateBurst } from '@/components/animations/ClickSpark'
import { MagicBentoCard, MagicBentoGrid } from '@/components/bento/MagicBento'
import { MembershipPassCard } from '@/components/bento/MembershipPassCard'
import { CheckinCalendar } from '@/features/points/CheckinCalendar'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MembershipBadge } from '@/components/ui/MembershipBadge'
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
    id: number
    choice: string
    outcome: string
    reward: number
    message: string
  } | null>(null)
  const [checkinFeedback, setCheckinFeedback] = useState<{ id: number; amount: number } | null>(null)
  const [checkinShake, setCheckinShake] = useState(0)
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

  const productsQuery = useQuery({
    queryKey: ['products'],
    queryFn: async () => unwrapOrThrow(await listPublicProducts()),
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
    qc.invalidateQueries({ queryKey: ['products'] })
    qc.invalidateQueries({ queryKey: ['checkin-calendar'] })
    qc.invalidateQueries({ queryKey: ['transactions'] })
    qc.invalidateQueries({ queryKey: ['dashboard'] })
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
    onSuccess: (res, kind) => {
      push(res.message, kind === 'gamble' && res.reward < 0 ? 'amber' : 'sage')
      setCheckinFeedback({ id: Date.now(), amount: res.reward })
      if (res.reward > 0) triggerCelebrateBurst()
      if (res.reward < 0) setCheckinShake((n) => n + 1)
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
        id: Date.now(),
        choice: res.choice,
        outcome: res.outcome,
        reward: res.reward,
        message: res.message,
      })
      if (res.cooldown_seconds > 0 && res.remaining_plays > 0 && res.remaining_cap > 0) {
        setCooldownLeft(res.cooldown_seconds)
      }
      push(res.message, res.reward > 0 ? 'sage' : 'neutral')
      if (res.reward > 0) triggerCelebrateBurst()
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
      triggerCelebrateBurst()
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
      triggerCelebrateBurst()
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

  const products = productsQuery.data ?? s.products
  const boundAccounts = accountsQuery.data?.items ?? []
  const txTotal = txQuery.data?.total ?? 0
  const txTotalPages = Math.max(1, Math.ceil(txTotal / txPageSize))

  return (
    <div className="mx-auto flex w-full max-w-[1360px] flex-col gap-5">
      <div className="grid items-stretch gap-5 lg:grid-cols-12">
        <div className="flex min-w-0 flex-col gap-5 lg:col-span-5">
          <MembershipPassCard compact user={passUser} />

          <Card className="min-w-0">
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
                className="min-w-0 flex-1 font-mono text-xs uppercase"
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

          {/* Compact Account / Slots & Rules card to balance left column height */}
          <Card className="flex min-w-0 flex-1 flex-col justify-between gap-4">
            <div>
              <CardHeaderMeta
                eyebrow={`SLOTS & RULES · ${s.slot_used}/${s.slot_effective}`}
                title="车位与签到规则"
                right={
                  <Badge tone={s.over_limit ? 'rose' : 'sage'} dot>
                    {s.over_limit ? 'OVER LIMIT' : 'ACTIVE'}
                  </Badge>
                }
              />

              <div className="mt-3.5 rounded-2xl border border-line bg-bg/65 p-3.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-medium text-ink">托管车位占用</span>
                  <span className="font-mono text-ink-muted">
                    {s.slot_used} / {s.slot_effective}（永久 {s.slot_total}）
                  </span>
                </div>
                <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-black/[0.06]">
                  <div
                    className={cn(
                      'h-full rounded-full transition-all duration-300',
                      s.over_limit ? 'bg-rose' : 'bg-pill',
                    )}
                    style={{
                      width: `${
                        s.slot_effective > 0
                          ? Math.min(100, (s.slot_used / s.slot_effective) * 100)
                          : s.slot_used > 0
                            ? 100
                            : 0
                      }%`,
                    }}
                  />
                </div>
              </div>

              <div className="mt-3 grid gap-2 text-[11px] leading-relaxed text-ink-muted">
                <div className="flex items-center justify-between rounded-xl border border-line bg-white/70 px-3 py-2">
                  <span>每日签到规则</span>
                  <span className="font-medium text-ink">日常 / 惊喜二选一</span>
                </div>
                <div className="flex items-center justify-between rounded-xl border border-line bg-white/70 px-3 py-2">
                  <span>VIP 签到倍率</span>
                  <span className="font-mono text-ink">{s.signin_mult}x (向下取整)</span>
                </div>
                <div className="flex items-center justify-between rounded-xl border border-line bg-white/70 px-3 py-2">
                  <span>惊喜扣分保护</span>
                  <span className="font-medium text-sage">余额不足按 0 兜底</span>
                </div>
              </div>
            </div>

            <PillButton
              variant="secondary"
              size="sm"
              className="w-full"
              onClick={() => navigate({ to: '/me' })}
            >
              前往管理应用宝账号与车位
            </PillButton>
          </Card>
        </div>

        <Card className="flex min-w-0 flex-col justify-between lg:col-span-7">
          <div>
            <CardHeaderMeta
              eyebrow="CHECK-IN · ASIA/SHANGHAI"
              title="每日签到与惊喜池"
              right={
                <Badge
                  tone={
                    s.checked_in_today || s.surprise_checked_in_today ? 'sage' : 'amber'
                  }
                  dot
                >
                  {s.checked_in_today || s.surprise_checked_in_today ? 'SIGNED' : 'READY'}
                </Badge>
              }
            />

            <div
              key={`pts-checkin-${checkinShake}`}
              className={cn(
                'relative mt-5 flex flex-wrap items-center justify-between gap-4 rounded-[20px] border border-line bg-bg/70 p-4',
                checkinShake > 0 && 'motion-shake',
              )}
            >
              {checkinFeedback && (
                <span
                  key={checkinFeedback.id}
                  className={cn(
                    'motion-float-delta pointer-events-none absolute -top-3 right-4 font-mono text-sm font-semibold tabular-nums',
                    checkinFeedback.amount < 0 ? 'text-rose' : 'text-sage',
                  )}
                >
                  {checkinFeedback.amount >= 0 ? '+' : ''}
                  {formatPoints(checkinFeedback.amount)} PTS
                </span>
              )}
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
                  disabled={
                    s.checked_in_today ||
                    Boolean(s.surprise_checked_in_today) ||
                    checkInMutation.isPending
                  }
                  onClick={() => checkInMutation.mutate('daily')}
                >
                  <CalendarCheck2 className="size-4" />
                  {s.checked_in_today ? '今日已日常签' : '日常签到'}
                </PillButton>
                <PillButton
                  variant="secondary"
                  disabled={
                    s.checked_in_today ||
                    Boolean(s.surprise_checked_in_today) ||
                    checkInMutation.isPending
                  }
                  onClick={() => checkInMutation.mutate('gamble')}
                >
                  <Gift className="size-4" />
                  {s.surprise_checked_in_today
                    ? `今日已惊喜签 (${(s.surprise_today_reward ?? 0) >= 0 ? '+' : ''}${formatPoints(s.surprise_today_reward ?? 0)})`
                    : '惊喜签到'}
                </PillButton>
              </div>
            </div>

            <div className="mt-3 rounded-2xl border border-amber/20 bg-amber-soft/70 px-3.5 py-2 text-[11px] leading-relaxed text-amber">
              日常签到与惊喜签到每日仅限<strong>二选一</strong>；惊喜签到可能扣分（余额不足按 0 兜底，自愿参与），当前奖池：
              <span className="ml-1 font-mono text-ink">
                [{(s.surprise_pool ?? [-50, -35, 0, 35, 50, 70]).map((v) => `${v >= 0 ? '+' : ''}${formatPoints(v)}`).join(', ')}] PTS
              </span>
            </div>

            <CheckinCalendar />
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

        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-muted">
          <span>
            每日限 <span className="font-mono text-ink">{flip.daily_limit}</span> 次（MEMBER 3 / PRO 4 / SUPREME 5）· 冷却 {flip.cooldown_seconds}s
          </span>
          <span className="font-mono text-ink-faint">
            单日封顶 {formatPoints(flip.daily_cap)} PTS 不变
          </span>
        </div>

        <div className="mt-4 grid gap-3 sm:grid-cols-3">
          {FLIP_CARDS.map((card) => {
            const isLast = lastFlip?.choice === card.id
            return (
              <button
                key={isLast ? `${card.id}-${lastFlip.id}` : card.id}
                type="button"
                disabled={flipDisabled}
                onClick={() => flipMutation.mutate(card.id)}
                className={cn(
                  'group relative flex flex-col items-center justify-between rounded-[22px] border p-5 text-center transition-all duration-200',
                  flipDisabled
                    ? 'cursor-not-allowed border-line bg-bg/60 opacity-60'
                    : 'cursor-pointer border-line bg-white/85 hover:-translate-y-0.5 hover:border-pill/25 hover:bg-white hover:shadow-[var(--shadow-soft)]',
                  isLast && 'border-violet/35 bg-violet-soft/40 motion-flip-pop',
                )}
              >
                {isLast && lastFlip && (
                  <span
                    key={`flip-delta-${lastFlip.id}`}
                    className={cn(
                      'motion-float-delta pointer-events-none absolute -top-2 right-3 font-mono text-xs font-semibold tabular-nums',
                      lastFlip.reward > 0 ? 'text-sage' : 'text-ink-muted',
                    )}
                  >
                    +{formatPoints(lastFlip.reward)} PTS
                  </span>
                )}
                <div className="flex w-full items-center justify-between">
                  <MonoLabel className="text-[10px]">CARD {card.label}</MonoLabel>
                  <Wand2 className="size-3.5 text-ink-faint transition-colors group-hover:text-violet" />
                </div>
                <div className="my-4 flex size-14 items-center justify-center rounded-2xl bg-pill font-mono text-lg font-semibold text-white dark:text-[#141416] shadow-[var(--shadow-pill)]">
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
          <div className="flex flex-wrap items-center gap-2">
            <MonoLabel>PASS & CAPACITY PACKAGES</MonoLabel>
            <MembershipBadge level={s.vip_level} compact />
          </div>
          <div className="flex items-center gap-1.5 text-[11px] text-ink-muted">
            <CreditCard className="size-3.5" />
            <span>
              {s.vip_expire
                ? `当前有效期至 ${s.vip_expire.slice(0, 10)}`
                : '积分实时抵扣开通，规则透明'}
            </span>
          </div>
        </div>

        {products.length > 0 ? (
          <MagicBentoGrid
            glowColor="#7C6FD6"
            spotlightRadius={300}
            className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3"
          >
            {products.map((prod, idx) => {
              const isVip = prod.product_type === 'vip'
              const isSlot = prod.product_type === 'slot'
              const targetLvl = prod.target_vip_level ?? 0
              const isSupreme = isVip && (targetLvl >= 2 || (targetLvl === 0 && prod.grant_value >= 180))
              const isPro = isVip && !isSupreme
              const needsAccount = prod.product_type === 'membership'
              const canPurchaseMembership = !needsAccount || boundAccounts.length > 0
              const isOrphanLast = products.length % 2 === 1 && idx === products.length - 1

              const monthlyProd = products.find(
                (p) =>
                  p.product_type === 'vip' &&
                  (p.target_vip_level === 1 || (p.target_vip_level === 0 && p.grant_value < 180)),
              )
              const monthsCount = Math.max(1, prod.grant_value / 30)
              const monthlyEquiv = isSupreme ? prod.pay_price / monthsCount : null
              const savePct =
                isSupreme && monthlyProd && monthlyProd.pay_price > 0 && monthlyProd.grant_value > 0
                  ? Math.round(
                      (1 -
                        prod.pay_price /
                          ((monthlyProd.pay_price / monthlyProd.grant_value) * prod.grant_value)) *
                        100,
                    )
                  : null

              const perks: Array<{ label: string; value: string }> = isSupreme
                ? [
                    { label: '签到倍率', value: '1.6x (基础+连签)' },
                    { label: '报名费折扣', value: '9 折 (priority 原价)' },
                    { label: '托管车位', value: '+10 额外车位' },
                    { label: '翻牌与身份', value: '每日 5 次 · SUPREME' },
                  ]
                : isPro
                  ? [
                      { label: '签到倍率', value: '1.3x (基础+连签)' },
                      { label: '报名费折扣', value: '95 折 (priority 原价)' },
                      { label: '托管车位', value: '+3 额外车位' },
                      { label: '翻牌与身份', value: '每日 4 次 · PRO' },
                    ]
                  : [
                      { label: '容量类型', value: '独立容量包' },
                      { label: '有效期', value: '永久有效' },
                      { label: '过期策略', value: '不随会员回收' },
                      { label: '适用范围', value: '跨活动共享复用' },
                    ]

              let ctaLabel = '立即兑换开通'
              let ctaDisabled =
                purchaseMutation.isPending ||
                !canPurchaseMembership ||
                prod.status === 'disabled'
              if (prod.status === 'disabled') {
                ctaLabel = '暂未上架'
              } else if (isSlot) {
                ctaLabel = `立即扩容 +${prod.grant_value}`
              } else if (isPro) {
                if (s.vip_level >= 2) {
                  ctaLabel = '已是更高等级'
                  ctaDisabled = true
                } else if (s.vip_level === 1) {
                  ctaLabel = `续期 +${prod.grant_value} 天`
                }
              } else if (isSupreme) {
                if (s.vip_level >= 2) {
                  ctaLabel = `续期 +${prod.grant_value} 天`
                } else if (s.vip_level === 1) {
                  ctaLabel = '升级 Supreme'
                }
              }

              return (
                <MagicBentoCard
                  key={prod.id}
                  interactive
                  glowColor={isSupreme ? '#7C6FD6' : isPro ? '#18181B' : '#4F9A7A'}
                  className={cn(
                    'flex h-full min-w-0 flex-col justify-between p-5',
                    isOrphanLast && 'sm:col-span-2 lg:col-span-1',
                    isSupreme &&
                      'border-violet/30 bg-gradient-to-b from-white via-white to-violet-soft/35 shadow-[0_10px_28px_rgba(124,111,214,0.10)]',
                    isPro && 'border-pill/20 bg-white',
                  )}
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge
                          tone={isSupreme ? 'dark' : isPro ? 'violet' : 'neutral'}
                        >
                          {prod.badge || (isSlot ? 'CAPACITY' : 'PASS')}
                        </Badge>
                        {isVip ? (
                          <MembershipBadge level={isSupreme ? 2 : 1} compact />
                        ) : (
                          <Badge tone="sage">永久容量包</Badge>
                        )}
                      </div>
                      <Sparkles className="size-4 shrink-0 text-ink-faint" />
                    </div>

                    <div className="mt-3 flex items-baseline justify-between gap-2">
                      <h3 className="text-base font-semibold text-ink">{prod.name}</h3>
                      <MonoLabel className="shrink-0 text-[10px] text-ink-faint">
                        {isSlot ? 'PERMANENT' : `${prod.grant_value} 天`}
                      </MonoLabel>
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-ink-muted">
                      {prod.description}
                    </p>

                    <div className="mt-3.5 grid grid-cols-2 gap-2">
                      {perks.map((perk) => (
                        <div
                          key={perk.label}
                          className="rounded-xl border border-line bg-bg/65 px-2.5 py-2"
                        >
                          <div className="text-[10px] text-ink-faint">{perk.label}</div>
                          <div className="mt-0.5 truncate text-[11px] font-medium text-ink">
                            {perk.value}
                          </div>
                        </div>
                      ))}
                    </div>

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
                            onClick={() => navigate({ to: '/me' })}
                            className="w-full rounded-xl border border-amber/25 bg-amber-soft px-3 py-2 text-left text-[11px] text-amber cursor-pointer"
                          >
                            请先在「我的」页绑定应用宝账号后再购买 →
                          </button>
                        )}
                      </div>
                    )}
                  </div>

                  <div className="mt-auto border-t border-line pt-4">
                    <div className="flex min-h-[48px] flex-col justify-end gap-1">
                      <div className="flex flex-wrap items-baseline justify-between gap-2">
                        <div className="flex items-baseline gap-1.5">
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
                      </div>
                      {monthlyEquiv !== null ? (
                        <span className="font-mono text-[10px] font-medium text-violet">
                          ≈ {formatPoints(Math.round(monthlyEquiv))} PTS/月
                          {savePct !== null && savePct > 0 ? ` · 省约 ${savePct}%` : ''}
                        </span>
                      ) : (
                        <span className="font-mono text-[10px] text-transparent select-none" aria-hidden="true">
                          &nbsp;
                        </span>
                      )}
                    </div>
                    <PillButton
                      className="mt-3 w-full"
                      variant={isSupreme ? 'primary' : isPro ? 'primary' : 'secondary'}
                      disabled={ctaDisabled}
                      onClick={() => {
                        if (isSupreme && s.vip_level === 1) {
                          if (
                            !window.confirm(
                              `确认升级为 SUPREME 至尊会员？将立即覆盖为 SUPREME 并在当前剩余有效期上叠加 +${prod.grant_value} 天（不折算退款）。`,
                            )
                          ) {
                            return
                          }
                        }
                        purchaseMutation.mutate({
                          productId: prod.id,
                          accountId:
                            needsAccount && selectedAccountId !== ''
                              ? Number(selectedAccountId)
                              : undefined,
                        })
                      }}
                    >
                      {purchaseMutation.isPending ? '处理中…' : ctaLabel}
                    </PillButton>
                  </div>
                </MagicBentoCard>
              )
            })}
          </MagicBentoGrid>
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
                        <span>
                          操作人{' '}
                          {(tx.operator_label || '系统').replace(/\s*\([^()]*@[^()]*\)\s*$/, '')}
                        </span>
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
