import { useState } from 'react'
import type { DashboardResponse } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Flame,
  Gift,
  Megaphone,
  RefreshCw,
  Shield,
  Sparkles,
  Terminal,
  UserCheck,
} from 'lucide-react'
import { getDashboard, performCheckIn } from '@/lib/api/sdk.gen'
import { triggerCelebrateBurst } from '@/components/animations/ClickSpark'
import { MagicBentoCard, MagicBentoGrid } from '@/components/bento/MagicBento'
import { MembershipPassCard } from '@/components/bento/MembershipPassCard'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { unwrapOrThrow } from '@/lib/apiClient'
import { formatClock, formatPoints, formatTimeShort } from '@/lib/utils'

function integrationTone(status: string): 'sage' | 'rose' | 'amber' | 'neutral' {
  switch (status) {
    case 'active':
      return 'sage'
    case 'degraded':
      return 'rose'
    case 'standby':
      return 'amber'
    default:
      return 'neutral'
  }
}

export function DashboardView() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { push } = useToast()
  const [deltaFeedback, setDeltaFeedback] = useState<{ id: number; amount: number } | null>(null)
  const [shakeCount, setShakeCount] = useState(0)

  const query = useQuery({
    queryKey: ['dashboard'],
    queryFn: async () => unwrapOrThrow(await getDashboard()),
  })

  const checkInMutation = useMutation({
    mutationFn: async (kind: 'daily' | 'gamble') =>
      unwrapOrThrow(await performCheckIn({ body: { kind } })),
    onMutate: async (kind) => {
      await qc.cancelQueries({ queryKey: ['dashboard'] })
      const prev = qc.getQueryData<DashboardResponse>(['dashboard'])
      if (prev && kind === 'daily' && !prev.checked_in_today) {
        const est = Math.floor(prev.daily_base_reward * prev.user.signin_mult)
        qc.setQueryData<DashboardResponse>(['dashboard'], {
          ...prev,
          checked_in_today: true,
          streak_days: prev.streak_days + 1,
          today_reward: est,
          user: { ...prev.user, points_balance: prev.user.points_balance + est },
        })
      }
      return { prev }
    },
    onSuccess: (res, kind) => {
      push(res.message, kind === 'gamble' && res.reward < 0 ? 'amber' : 'sage')
      setDeltaFeedback({ id: Date.now(), amount: res.reward })
      if (res.reward > 0) {
        triggerCelebrateBurst()
      }
      if (res.reward < 0) {
        setShakeCount((n) => n + 1)
      }
      qc.setQueryData<DashboardResponse>(['dashboard'], (curr) =>
        curr
          ? {
              ...curr,
              checked_in_today: kind === 'daily' ? true : curr.checked_in_today,
              streak_days: kind === 'daily' ? res.streak_days : curr.streak_days,
              today_reward: kind === 'daily' ? res.reward : curr.today_reward,
              surprise_checked_in_today:
                kind === 'gamble' ? true : curr.surprise_checked_in_today,
              surprise_today_reward:
                kind === 'gamble' ? res.reward : curr.surprise_today_reward,
              user: { ...curr.user, points_balance: res.balance },
            }
          : curr,
      )
      qc.setQueryData(['me'], (curr: DashboardResponse['user'] | undefined) =>
        curr ? { ...curr, points_balance: res.balance } : curr,
      )
      qc.invalidateQueries({ queryKey: ['points-summary'], refetchType: 'inactive' })
      qc.invalidateQueries({ queryKey: ['checkin-calendar'], refetchType: 'inactive' })
      qc.invalidateQueries({ queryKey: ['transactions'], refetchType: 'inactive' })
    },
    onError: (err: Error, _v, ctx) => {
      if (ctx?.prev) qc.setQueryData(['dashboard'], ctx.prev)
      push(err.message, 'amber')
    },
  })

  if (query.isLoading) {
    return (
      <div className="flex flex-col gap-5">
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="skeleton-block h-64 lg:col-span-7" />
          <div className="skeleton-block h-64 lg:col-span-5" />
        </div>
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="skeleton-block h-72 lg:col-span-5" />
          <div className="skeleton-block h-72 lg:col-span-7" />
        </div>
      </div>
    )
  }

  if (query.isError || !query.data) {
    return (
      <Card className="p-8 text-center">
        <MonoLabel className="text-rose">ERROR</MonoLabel>
        <div className="mt-2 text-base font-semibold text-ink">无法加载控制台数据</div>
        <p className="mt-1 text-sm text-ink-muted">{(query.error as Error)?.message ?? '网络异常'}</p>
        <PillButton className="mt-5" variant="secondary" onClick={() => query.refetch()}>
          <RefreshCw className="size-3.5" />
          重试
        </PillButton>
      </Card>
    )
  }

  const data = query.data
  const isAdmin = data.user.role === 'admin'
  const estReward = Math.floor(data.daily_base_reward * data.user.signin_mult)
  const announcements =
    data.announcements.length > 0
      ? data.announcements
      : data.announcement_title
        ? [
            {
              id: 0,
              title: data.announcement_title,
              content: data.announcement_content ?? '',
              published_at: '',
            },
          ]
        : []
  const hasStandbyOrDegraded = data.integrations.some(
    (intg) => intg.status === 'standby' || intg.status === 'degraded',
  )

  return (
    <div className="flex flex-col gap-5">
      {data.over_limit && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[22px] border border-rose/25 bg-rose-soft px-5 py-3.5 text-xs text-rose">
          <div className="flex items-center gap-2.5">
            <AlertTriangle className="size-4 shrink-0" />
            <span>
              当前绑定账号数（{data.slot_used}）已超过可用车位上限（{data.slot_effective}），现有绑定已保留但无法新增绑定。
            </span>
          </div>
          <PillButton size="sm" variant="danger" onClick={() => navigate({ to: '/me' })}>
            管理车位
          </PillButton>
        </div>
      )}

      <MagicBentoGrid glowColor="#18181B" spotlightRadius={300} className="grid gap-5 lg:grid-cols-12">
        <MembershipPassCard
          user={data.user}
          className="lg:col-span-7"
          onAction={() => navigate({ to: '/points' })}
        />

        <MagicBentoCard
          key={`checkin-card-${shakeCount}`}
          interactive
          glowColor="#C57B38"
          className={
            shakeCount > 0
              ? 'motion-shake flex flex-col justify-between lg:col-span-5'
              : 'flex flex-col justify-between lg:col-span-5'
          }
        >
          <CardHeaderMeta
            eyebrow="DAILY & SURPRISE CHECK-IN"
            title={
              data.checked_in_today && data.surprise_checked_in_today
                ? '今日签到已全部完成'
                : '每日签到与惊喜池'
            }
            right={
              <Badge
                tone={
                  data.checked_in_today && data.surprise_checked_in_today ? 'sage' : 'amber'
                }
                dot
              >
                {data.checked_in_today && data.surprise_checked_in_today ? 'ALL DONE' : 'READY'}
              </Badge>
            }
          />

          <div className="my-4 flex items-end justify-between gap-4">
            <div>
              <div className="flex items-center gap-1.5 text-ink-muted">
                <Flame className="size-4 text-amber" />
                <MonoLabel>STREAK</MonoLabel>
              </div>
              <div className="mt-1 flex items-baseline gap-1.5">
                <span className="font-mono text-4xl font-semibold tabular-nums tracking-tight text-ink">
                  {data.streak_days}
                </span>
                <span className="text-sm text-ink-muted">天连签</span>
              </div>
            </div>

            <div className="relative text-right">
              {deltaFeedback && (
                <span
                  key={deltaFeedback.id}
                  className={`motion-float-delta pointer-events-none absolute -top-5 right-0 font-mono text-sm font-semibold tabular-nums ${
                    deltaFeedback.amount < 0 ? 'text-rose' : 'text-sage'
                  }`}
                >
                  {deltaFeedback.amount >= 0 ? '+' : ''}
                  {formatPoints(deltaFeedback.amount)} PTS
                </span>
              )}
              <MonoLabel>{data.checked_in_today ? 'DAILY REWARD' : 'EST. DAILY'}</MonoLabel>
              <div className="mt-1 font-mono text-lg font-medium tabular-nums text-ink">
                {data.checked_in_today
                  ? `+${formatPoints(data.today_reward ?? 0)}`
                  : `+${formatPoints(estReward)}`}
              </div>
              {data.surprise_checked_in_today && (
                <div
                  className={`mt-0.5 font-mono text-[11px] ${
                    (data.surprise_today_reward ?? 0) < 0 ? 'text-rose' : 'text-sage'
                  }`}
                >
                  惊喜 {(data.surprise_today_reward ?? 0) >= 0 ? '+' : ''}
                  {formatPoints(data.surprise_today_reward ?? 0)}
                </div>
              )}
            </div>
          </div>

          <div className="mb-3 rounded-2xl border border-amber/20 bg-amber-soft/70 px-3 py-2 text-[11px] leading-relaxed text-amber">
            日常签到与惊喜签到每日仅限二选一；惊喜签到可能扣分，余额不足按 0 兜底，自愿参与。
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <PillButton
              variant={data.checked_in_today ? 'sage' : 'primary'}
              className="flex-1"
              disabled={
                data.checked_in_today ||
                Boolean(data.surprise_checked_in_today) ||
                checkInMutation.isPending
              }
              onClick={() => checkInMutation.mutate('daily')}
            >
              {data.checked_in_today ? (
                <CheckCircle2 className="size-4" />
              ) : (
                <Sparkles className="size-4" />
              )}
              {data.checked_in_today
                ? '日常已签'
                : checkInMutation.isPending
                  ? '签到中…'
                  : '日常签到'}
            </PillButton>
            <PillButton
              variant="secondary"
              className="flex-1"
              disabled={
                data.checked_in_today ||
                Boolean(data.surprise_checked_in_today) ||
                checkInMutation.isPending
              }
              onClick={() => checkInMutation.mutate('gamble')}
            >
              <Gift className="size-4" />
              {data.surprise_checked_in_today ? '惊喜已签' : '惊喜签到'}
            </PillButton>
          </div>
        </MagicBentoCard>
      </MagicBentoGrid>

      {announcements.length > 0 && (
        <Card className="p-5">
          <CardHeaderMeta
            eyebrow="ANNOUNCEMENTS"
            title="平台公告"
            right={<Megaphone className="size-4 text-amber" />}
          />
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {announcements.map((item) => (
              <div
                key={item.id}
                className="rounded-[18px] border border-line bg-bg/65 px-4 py-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="text-sm font-medium text-ink">{item.title}</div>
                  {item.published_at && (
                    <MonoLabel className="text-[9px] text-ink-faint">
                      {formatTimeShort(item.published_at)}
                    </MonoLabel>
                  )}
                </div>
                {item.content && (
                  <p className="mt-1 text-xs leading-relaxed text-ink-muted">{item.content}</p>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      <div className="grid gap-5 lg:grid-cols-12">
        <Card className="lg:col-span-5">
          <CardHeaderMeta
            eyebrow={isAdmin ? 'SLOTS & INTEGRATIONS' : 'ACCOUNT OVERVIEW'}
            title={isAdmin ? '车位与节点状态' : '我的车位与活动'}
            right={
              isAdmin ? (
                <Badge
                  tone={
                    data.runtime_state === 'ACTIVE' || data.runtime_state === 'RUNNING'
                      ? 'sage'
                      : 'amber'
                  }
                  dot
                >
                  {data.runtime_state}
                </Badge>
              ) : undefined
            }
          />

          <div className={isAdmin ? 'mt-5 grid grid-cols-3 gap-3' : 'mt-5 grid grid-cols-2 gap-3'}>
            <div className="rounded-[18px] border border-line bg-bg/70 p-3.5">
              <MonoLabel className="text-[10px]">SLOTS</MonoLabel>
              <div className="mt-1.5 font-mono text-2xl font-semibold tabular-nums text-ink">
                {data.slot_used}/{data.slot_effective}
              </div>
              <div className="mt-0.5 text-[10px] text-ink-faint">
                永久 {data.user.slot_total}
              </div>
            </div>
            {isAdmin && (
              <div className="rounded-[18px] border border-line bg-bg/70 p-3.5">
                <MonoLabel className="text-[10px]">JOBS</MonoLabel>
                <div className="mt-1.5 font-mono text-2xl font-semibold tabular-nums text-ink">
                  {data.active_jobs}/{data.total_jobs}
                </div>
                <div className="mt-0.5 text-[10px] text-ink-faint">{data.scheduler_status}</div>
              </div>
            )}
            <div className="rounded-[18px] border border-line bg-bg/70 p-3.5">
              <MonoLabel className="text-[10px]">ENROLLED</MonoLabel>
              <div className="mt-1.5 font-mono text-2xl font-semibold tabular-nums text-ink">
                {data.enrolled_activities}
              </div>
              <div className="mt-0.5 text-[10px] text-ink-faint">已参与活动</div>
            </div>
          </div>

          {isAdmin && data.integrations.length > 0 && (
            <div className="mt-4 flex flex-col gap-2">
              {data.integrations.map((intg) => (
                <div
                  key={intg.key}
                  className="flex items-center justify-between gap-2 rounded-2xl border border-line bg-white/75 px-3.5 py-2.5"
                >
                  <div className="min-w-0">
                    <MonoLabel className="block text-[10px] text-ink">{intg.label}</MonoLabel>
                    <div className="mt-0.5 truncate text-[11px] text-ink-muted">{intg.detail}</div>
                  </div>
                  <Badge tone={integrationTone(intg.status)} dot>
                    {intg.status.toUpperCase()}
                  </Badge>
                </div>
              ))}
            </div>
          )}

          {isAdmin && hasStandbyOrDegraded && (
            <div className="mt-3 rounded-2xl border border-amber/20 bg-amber-soft px-3.5 py-2 text-[11px] text-amber">
              部分上游端点处于 STANDBY / DEGRADED 状态，签到与积分主流程可正常使用。
            </div>
          )}

          <div className="mt-4 flex flex-wrap gap-2">
            <PillButton
              variant="secondary"
              className="flex-1"
              onClick={() => navigate({ to: '/me' })}
            >
              <UserCheck className="size-4" />
              账号与车位管理
            </PillButton>
            {isAdmin && (
              <PillButton
                variant="primary"
                className="flex-1"
                onClick={() => navigate({ to: '/admin/endpoints' })}
              >
                <Shield className="size-4" />
                服务节点
              </PillButton>
            )}
          </div>
        </Card>

        <Card className="flex flex-col lg:col-span-7">
          <CardHeaderMeta
            eyebrow="RECOMMENDED ACTIVITIES"
            title="热门活动与自动化"
            right={
              <PillButton size="sm" variant="secondary" onClick={() => navigate({ to: '/activities' })}>
                全部活动
                <ArrowRight className="size-3.5" />
              </PillButton>
            }
          />

          {data.featured_activities.length > 0 ? (
            <div className="mt-5 grid gap-3.5 sm:grid-cols-2">
              {data.featured_activities.map((act) => {
                const hasDiscount = act.points_cost > 0 && act.pay_points_cost < act.points_cost
                return (
                  <div
                    key={act.id}
                    onClick={() => navigate({ to: '/activities' })}
                    className="flex cursor-pointer flex-col justify-between rounded-[20px] border border-line bg-white/80 p-4 transition-all duration-200 hover:border-line-strong hover:bg-white hover:shadow-[var(--shadow-soft)]"
                  >
                    <div>
                      <div className="flex items-center justify-between gap-2">
                        <Badge tone={act.enrolled ? 'sage' : 'violet'} dot>
                          {act.enrolled ? 'ENROLLED' : act.channel.toUpperCase()}
                        </Badge>
                        <MonoLabel className="text-[10px] text-ink-faint">{act.schedule_hint}</MonoLabel>
                      </div>
                      <div className="mt-3 text-sm font-semibold text-ink">{act.name}</div>
                      <p className="mt-1 line-clamp-2 text-xs leading-relaxed text-ink-muted">
                        {act.description}
                      </p>
                    </div>
                    <div className="mt-4 flex items-center justify-between border-t border-line pt-3">
                      <span className="text-xs font-medium text-sage">{act.reward_hint}</span>
                      <div className="flex items-baseline gap-1.5 font-mono text-[11px]">
                        {act.points_cost > 0 ? (
                          <>
                            <span className="font-semibold text-ink">
                              {formatPoints(act.pay_points_cost)} PTS
                            </span>
                            {hasDiscount && (
                              <span className="text-[10px] text-ink-faint line-through">
                                {formatPoints(act.points_cost)}
                              </span>
                            )}
                          </>
                        ) : (
                          <MonoLabel className="text-[10px]">FREE</MonoLabel>
                        )}
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          ) : (
            <div className="mt-5">
              <EmptyState
                icon={<Sparkles className="size-5" />}
                code="NO FEATURED"
                title="暂无推荐活动"
                description="前往活动中心查看全部可用活动与绑定方式。"
                action={
                  <PillButton size="sm" variant="secondary" onClick={() => navigate({ to: '/activities' })}>
                    浏览活动中心
                  </PillButton>
                }
              />
            </div>
          )}
        </Card>
      </div>

      {isAdmin && (
      <Card>
        <CardHeaderMeta
          eyebrow="RECENT EVENTS"
          title="最近运行动态"
          right={
            <button
              type="button"
              onClick={() => navigate({ to: '/admin/runtime' })}
              className="inline-flex items-center gap-1 font-mono text-[11px] tracking-[0.08em] text-ink-muted uppercase transition-colors hover:text-ink cursor-pointer"
            >
              <Terminal className="size-3.5" />
              VIEW SSE STREAM →
            </button>
          }
        />
        {data.recent_logs && data.recent_logs.length > 0 ? (
          <div className="mt-4 grid gap-2 sm:grid-cols-2">
            {data.recent_logs.map((log) => (
              <div
                key={log.id}
                className="flex min-w-0 items-start gap-3 rounded-2xl border border-line bg-bg/55 px-3.5 py-2.5"
              >
                <span
                  className={`mt-1.5 size-1.5 shrink-0 rounded-full ${
                    log.level === 'OK'
                      ? 'bg-sage'
                      : log.level === 'WARN'
                        ? 'bg-amber'
                        : log.level === 'ERR'
                          ? 'bg-rose'
                          : 'bg-violet'
                  }`}
                />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-xs text-ink">{log.message}</div>
                  <div className="mt-0.5 flex items-center gap-2 font-mono text-[10px] text-ink-faint">
                    <span>{formatClock(log.created_at)}</span>
                    <span className="uppercase">{log.channel}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <div className="mt-4 rounded-2xl border border-line bg-bg/50 px-4 py-6 text-center text-xs text-ink-muted">
            暂无近期运行动态记录。
          </div>
        )}
      </Card>
      )}
    </div>
  )
}
