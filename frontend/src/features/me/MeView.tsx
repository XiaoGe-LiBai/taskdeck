import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  AlertTriangle,
  Check,
  Copy,
  KeyRound,
  LogOut,
  Plus,
  RefreshCw,
  Shield,
  Smartphone,
  Trash2,
  UserCheck,
} from 'lucide-react'
import { useState } from 'react'
import type { UserProfile } from '@/lib/api/types.gen'
import { authLogoutAll, authMe, listMyAccounts, unbindMyAccount } from '@/lib/api/sdk.gen'
import { MembershipPassCard } from '@/components/bento/MembershipPassCard'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { unwrapOrThrow } from '@/lib/apiClient'
import { setStoredToken } from '@/lib/auth'
import { cn, formatTimeShort } from '@/lib/utils'

export function MeView() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { push } = useToast()
  const [copiedInvite, setCopiedInvite] = useState(false)

  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: async () => unwrapOrThrow(await authMe()),
  })

  const accountsQuery = useQuery({
    queryKey: ['my-accounts'],
    queryFn: async () => unwrapOrThrow(await listMyAccounts()),
  })

  const unbindMutation = useMutation({
    mutationFn: async (accountId: number) =>
      unwrapOrThrow(await unbindMyAccount({ path: { account_id: accountId } })),
    onSuccess: (res) => {
      push(res.message, 'sage')
      qc.invalidateQueries({ queryKey: ['my-accounts'] })
      qc.invalidateQueries({ queryKey: ['me'] })
      qc.invalidateQueries({ queryKey: ['dashboard'], refetchType: 'inactive' })
      qc.invalidateQueries({ queryKey: ['activities'], refetchType: 'inactive' })
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const logoutAllMutation = useMutation({
    mutationFn: async () => unwrapOrThrow(await authLogoutAll()),
    onSuccess: async (res) => {
      setStoredToken(null)
      await qc.cancelQueries()
      qc.setQueryData<UserProfile | null>(['me'], null)
      qc.removeQueries({ predicate: (query) => query.queryKey[0] !== 'me' })
      push(res.message, 'neutral')
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const handleCopyInvite = async (code: string) => {
    try {
      await navigator.clipboard.writeText(code)
      setCopiedInvite(true)
      push('已复制个人邀请码', 'sage')
      window.setTimeout(() => setCopiedInvite(false), 1800)
    } catch {
      push('复制失败，请手动选中复制', 'amber')
    }
  }

  if (meQuery.isLoading || accountsQuery.isLoading) {
    return (
      <div className="flex flex-col gap-5">
        <div className="grid gap-5 lg:grid-cols-12">
          <div className="skeleton-block h-64 lg:col-span-6" />
          <div className="skeleton-block h-64 lg:col-span-6" />
        </div>
        <div className="skeleton-block h-56" />
      </div>
    )
  }

  if (meQuery.isError || !meQuery.data) {
    return (
      <Card className="p-8 text-center">
        <MonoLabel className="text-rose">ERROR</MonoLabel>
        <div className="mt-2 text-base font-semibold text-ink">无法加载个人资料</div>
        <p className="mt-1 text-sm text-ink-muted">{(meQuery.error as Error)?.message}</p>
        <PillButton className="mt-5" variant="secondary" onClick={() => meQuery.refetch()}>
          <RefreshCw className="size-3.5" />
          重试
        </PillButton>
      </Card>
    )
  }

  const user = meQuery.data
  const accData = accountsQuery.data
  const slotUsed = accData?.slot_used ?? user.slot_used
  const slotTotal = accData?.slot_total ?? user.slot_total
  const slotEffective = accData?.slot_effective ?? user.slot_effective
  const vipBonus = Math.max(0, slotEffective - slotTotal)
  const overLimit = accData?.over_limit ?? user.over_limit
  const slotRatio =
    slotEffective > 0
      ? Math.min(100, (slotUsed / slotEffective) * 100)
      : slotUsed > 0
        ? 100
        : 0

  return (
    <div className="flex flex-col gap-5">
      {overLimit && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-[22px] border border-rose/30 bg-rose-soft px-5 py-4 text-xs text-rose">
          <div className="flex items-start gap-3">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" />
            <div>
              <div className="font-semibold">车位超限提示（仅保留现有绑定，暂停新增）</div>
              <p className="mt-0.5 leading-relaxed text-ink-muted">
                您当前已绑定 {slotUsed} 个外部账号，超过可用车位上限 {slotEffective}（永久车位{' '}
                {slotTotal} + VIP 赠送 {vipBonus}）。系统已保留您的既有绑定，升级 VIP、扩容永久车位或解绑部分账号后即可恢复新增绑定。
              </p>
            </div>
          </div>
          <PillButton size="sm" onClick={() => navigate({ to: '/points' })}>
            扩容 / 续费 VIP
          </PillButton>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-12">
        <div className="flex flex-col gap-5 lg:col-span-6">
          <MembershipPassCard user={user} onAction={() => navigate({ to: '/points' })} />

          <Card>
            <CardHeaderMeta
              eyebrow="ACCOUNT & SECURITY"
              title="账号安全与会话管理"
              right={<KeyRound className="size-4 text-ink-muted" />}
            />

            <div className="mt-4 rounded-2xl border border-line bg-bg/65 px-4 py-3 text-xs leading-relaxed text-ink-muted">
              <div className="font-medium text-ink">密码管理说明</div>
              <p className="mt-1">
                当前版本不开放自助修改密码；如遗忘密码或需要重置，请联系管理员在运营后台生成一次性随机临时密码，重置后旧会话将自动失效。
              </p>
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
              <div className="text-xs text-ink-muted">
                注销全部终端上的 Access / Refresh 会话并重新登录
              </div>
              <PillButton
                variant="danger"
                size="sm"
                disabled={logoutAllMutation.isPending}
                onClick={() => logoutAllMutation.mutate()}
              >
                <LogOut className="size-3.5" />
                {logoutAllMutation.isPending ? '注销中…' : '退出所有设备'}
              </PillButton>
            </div>
          </Card>
        </div>

        <Card className="flex flex-col justify-between lg:col-span-6">
          <div>
            <CardHeaderMeta
              eyebrow="IDENTITY PROFILE"
              title="个人资料与准入凭证"
              right={
                <Badge tone={user.role === 'admin' ? 'violet' : 'sage'} dot>
                  {user.role === 'admin' ? 'ADMIN' : 'MEMBER'}
                </Badge>
              }
            />

            <div className="mt-5 grid gap-3 sm:grid-cols-2">
              <div className="min-w-0 rounded-2xl border border-line bg-bg/65 px-4 py-3">
                <MonoLabel className="text-[10px]">EMAIL</MonoLabel>
                <div className="mt-1 truncate text-sm font-medium text-ink">{user.email}</div>
              </div>
              <div className="min-w-0 rounded-2xl border border-line bg-bg/65 px-4 py-3">
                <MonoLabel className="text-[10px]">NICKNAME</MonoLabel>
                <div className="mt-1 truncate text-sm font-medium text-ink">
                  {user.nickname || '未设置昵称'}
                </div>
              </div>
              <div className="min-w-0 rounded-2xl border border-line bg-bg/65 px-4 py-3">
                <MonoLabel className="text-[10px]">MEMBER NO</MonoLabel>
                <div className="mt-1 font-mono text-sm font-medium text-ink">{user.member_no}</div>
              </div>
              <div className="min-w-0 rounded-2xl border border-line bg-bg/65 px-4 py-3">
                <MonoLabel className="text-[10px]">CREATED / LAST LOGIN</MonoLabel>
                <div className="mt-1 font-mono text-[11px] text-ink-muted">
                  注册 {formatTimeShort(user.created_at)}
                </div>
                <div className="font-mono text-[11px] text-ink-faint">
                  最近 {formatTimeShort(user.last_login_at)}
                </div>
              </div>
            </div>

            <div className="mt-4 rounded-2xl border border-line bg-white/80 p-4">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <MonoLabel className="text-[10px]">PERSONAL INVITE CODE</MonoLabel>
                  <div className="mt-1 font-mono text-base font-semibold tracking-wider text-ink">
                    {user.invite_code || '暂未分配专属邀请码'}
                  </div>
                </div>
                {user.invite_code && (
                  <PillButton
                    size="sm"
                    variant="secondary"
                    onClick={() => handleCopyInvite(user.invite_code!)}
                  >
                    {copiedInvite ? <Check className="size-3.5 text-sage" /> : <Copy className="size-3.5" />}
                    {copiedInvite ? '已复制' : '复制'}
                  </PillButton>
                )}
              </div>
            </div>
          </div>

          {user.role === 'admin' && (
            <div className="mt-5 flex items-center justify-between rounded-2xl border border-violet/20 bg-violet-soft/60 px-4 py-3">
              <div className="flex items-center gap-2 text-xs font-medium text-violet">
                <Shield className="size-4" />
                <span>您拥有管理员权限，可进入运营后台管理用户、端点与调度。</span>
              </div>
              <PillButton size="sm" onClick={() => navigate({ to: '/admin' })}>
                运营后台
              </PillButton>
            </div>
          )}
        </Card>
      </div>

      {/* Bound Accounts & Slot Counter */}
      <Card>
        <CardHeaderMeta
          eyebrow={`BOUND ACCOUNTS · ${slotUsed}/${slotEffective} SLOTS`}
          title="已绑定外部账号与车位占用"
          right={
            <div className="flex items-center gap-2">
              {overLimit ? (
                <Badge tone="rose" dot>
                  OVER LIMIT
                </Badge>
              ) : (
                <Badge tone={accData?.can_bind_more ? 'sage' : 'amber'} dot>
                  {accData?.can_bind_more ? '可新增绑定' : '车位已满'}
                </Badge>
              )}
              <PillButton
                size="sm"
                variant="secondary"
                disabled={!accData?.can_bind_more}
                onClick={() => navigate({ to: '/activities' })}
              >
                <Plus className="size-3.5" />
                前往绑号
              </PillButton>
            </div>
          }
        />

        <div className="mt-4 rounded-2xl border border-line bg-bg/65 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-medium text-ink">
              车位使用率：<span className="font-mono">{slotUsed}</span> /{' '}
              <span className="font-mono">{slotEffective}</span>
            </span>
            <span className="font-mono text-[11px] text-ink-muted">
              永久车位 {slotTotal} · VIP 赠送 {vipBonus}
            </span>
          </div>
          <div className="mt-2.5 h-2 w-full overflow-hidden rounded-full bg-black/[0.06]">
            <div
              className={cn(
                'h-full rounded-full transition-all duration-300',
                overLimit ? 'bg-rose' : 'bg-pill',
              )}
              style={{ width: `${slotUsed > 0 ? Math.max(6, slotRatio) : 0}%` }}
            />
          </div>
        </div>

        {accountsQuery.isError ? (
          <div className="mt-4 rounded-2xl border border-rose/20 bg-rose-soft p-5 text-center text-xs text-rose">
            无法加载绑定账号列表：{(accountsQuery.error as Error)?.message}
            <div className="mt-3">
              <PillButton size="sm" variant="secondary" onClick={() => accountsQuery.refetch()}>
                重试
              </PillButton>
            </div>
          </div>
        ) : accData?.items.length ? (
          <div className="mt-4 grid gap-3 sm:grid-cols-2">
            {accData.items.map((acc) => {
              const membershipExpire =
                typeof acc.meta?.membership_expire === 'string'
                  ? acc.meta.membership_expire
                  : null
              return (
                <div
                  key={acc.id}
                  className="flex min-w-0 flex-col justify-between gap-3 rounded-[20px] border border-line bg-white/80 p-4"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <span className="flex size-10 shrink-0 items-center justify-center rounded-2xl bg-bg text-ink">
                        <Smartphone className="size-4" />
                      </span>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="truncate text-sm font-semibold text-ink">
                            {acc.nickname || acc.external_ref}
                          </span>
                          <Badge tone={acc.status === 'active' ? 'sage' : 'amber'} dot>
                            {acc.status.toUpperCase()}
                          </Badge>
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-ink-muted">
                          {acc.channel.toUpperCase()} · {acc.external_ref}
                          {acc.endpoint_name ? ` · ${acc.endpoint_name}` : ''}
                        </div>
                      </div>
                    </div>

                    <PillButton
                      size="sm"
                      variant="danger"
                      disabled={unbindMutation.isPending}
                      onClick={() => unbindMutation.mutate(acc.id)}
                    >
                      <Trash2 className="size-3.5" />
                      解绑
                    </PillButton>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2.5 font-mono text-[10px] text-ink-faint">
                    <span>绑定于 {formatTimeShort(acc.created_at)}</span>
                    {membershipExpire && (
                      <span className="text-violet">成员权益至 {membershipExpire.slice(0, 10)}</span>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <div className="mt-4">
            <EmptyState
              icon={<UserCheck className="size-5" />}
              code="NO BOUND ACCOUNTS"
              title="暂未绑定外部账号"
              description="1 个外部账号占用 1 个车位。前往活动中心使用应用宝扫码绑号，即可开始托管。"
              action={
                <PillButton size="sm" onClick={() => navigate({ to: '/activities' })}>
                  前往活动中心绑号
                </PillButton>
              }
            />
          </div>
        )}
      </Card>
    </div>
  )
}
