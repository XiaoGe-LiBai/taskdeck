import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  AlertTriangle,
  Bell,
  CalendarClock,
  Check,
  Copy,
  KeyRound,
  Link2,
  LogOut,
  Pencil,
  Plus,
  RefreshCw,
  Shield,
  Smartphone,
  Trash2,
  UserCheck,
  X,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import type { BoundAccountOut, UserProfile } from '@/lib/api/types.gen'
import {
  authLogoutAll,
  authMe,
  createMyAccountRebindLink,
  listMyAccounts,
  refreshMyAccount,
  syncMyYybAccounts,
  unbindMyAccount,
} from '@/lib/api/sdk.gen'
import { MembershipPassCard } from '@/components/bento/MembershipPassCard'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { YybAccountJobsModal } from '@/components/yyb/YybAccountJobsModal'
import { YybAccountPushModal } from '@/components/yyb/YybAccountPushModal'
import {
  formatScanChannelLabel,
  YybQrBindModal,
  type YybScanChannel,
} from '@/components/yyb/YybQrBindModal'
import { unwrapOrThrow } from '@/lib/apiClient'
import { getStoredToken, setStoredToken } from '@/lib/auth'
import { copyText } from '@/lib/clipboard'
import { cn, formatTimeShort } from '@/lib/utils'

function accountStatusMeta(status: BoundAccountOut['status'], endpointStatus?: string) {
  if (endpointStatus === 'standby') return { label: 'STANDBY', tone: 'neutral' as const }
  if (status === 'active') return { label: '在线', tone: 'sage' as const }
  if (status === 'expired') return { label: '掉线 / 待刷新', tone: 'amber' as const }
  return { label: '已停用', tone: 'rose' as const }
}

function normalizeScanChannel(ch?: string | null): YybScanChannel {
  const k = (ch || '').trim().toLowerCase()
  if (k === 'yyb' || k === 'appstore') return 'yyb'
  if (k === 'gameassist') return 'gameassist'
  return 'pcmgr'
}

function BoundAccountAvatar({ src, label }: { src?: string | null; label: string }) {
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    setFailed(false)
  }, [src])

  if (src && !failed) {
    return (
      <img
        src={src}
        alt=""
        loading="lazy"
        decoding="async"
        referrerPolicy="no-referrer"
        onError={() => setFailed(true)}
        className="size-10 shrink-0 rounded-2xl border border-line bg-bg object-cover"
      />
    )
  }

  return (
    <span className="flex size-10 shrink-0 items-center justify-center rounded-2xl border border-line bg-bg font-mono text-sm font-semibold text-ink">
      {label.slice(0, 1) || <Smartphone className="size-4" />}
    </span>
  )
}

export function MeView() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const { push } = useToast()
  const [copiedInvite, setCopiedInvite] = useState(false)
  const [qrModalOpen, setQrModalOpen] = useState(false)
  const [rebindTarget, setRebindTarget] = useState<BoundAccountOut | null>(null)
  const [pushModalTarget, setPushModalTarget] = useState<BoundAccountOut | null>(null)
  const [jobsModalTarget, setJobsModalTarget] = useState<BoundAccountOut | null>(null)
  const [refreshingId, setRefreshingId] = useState<number | null>(null)
  const [rebindLinkPendingId, setRebindLinkPendingId] = useState<number | null>(null)
  const [copiedRebindLinkId, setCopiedRebindLinkId] = useState<number | null>(null)

  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: async () => unwrapOrThrow(await authMe()),
  })

  const accountsQuery = useQuery({
    queryKey: ['my-accounts'],
    queryFn: async () => unwrapOrThrow(await listMyAccounts()),
  })

  const syncMutation = useMutation({
    mutationFn: async () => unwrapOrThrow(await syncMyYybAccounts()),
    onSuccess: (res) => {
      push(res.message, 'sage')
      qc.invalidateQueries({ queryKey: ['my-accounts'] })
      qc.invalidateQueries({ queryKey: ['me'] })
      qc.invalidateQueries({ queryKey: ['dashboard'], refetchType: 'inactive' })
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const refreshMutation = useMutation({
    mutationFn: async (accountId: number) => {
      setRefreshingId(accountId)
      return unwrapOrThrow(await refreshMyAccount({ path: { account_id: accountId } }))
    },
    onSuccess: (res) => {
      push(res.message, 'sage')
      qc.invalidateQueries({ queryKey: ['my-accounts'] })
    },
    onError: (err: Error) => {
      push(err.message, 'rose')
      qc.invalidateQueries({ queryKey: ['my-accounts'] })
    },
    onSettled: () => setRefreshingId(null),
  })

  const rebindLinkMutation = useMutation({
    mutationFn: async (accountId: number) => {
      setRebindLinkPendingId(accountId)
      return {
        accountId,
        res: unwrapOrThrow(await createMyAccountRebindLink({ path: { account_id: accountId } })),
      }
    },
    onSuccess: async ({ accountId, res }) => {
      const fullUrl = `${window.location.origin}${res.path}`
      const copyRes = await copyText(fullUrl)
      if (copyRes.ok) {
        setCopiedRebindLinkId(accountId)
        push('已复制更新链接（30 分钟有效，单次使用）', 'sage')
        window.setTimeout(() => {
          setCopiedRebindLinkId((prev) => (prev === accountId ? null : prev))
        }, 2500)
      } else {
        window.prompt('复制失败，请手动复制此更新链接（30 分钟有效，单次使用）：', fullUrl)
      }
    },
    onError: (err: Error) => push(err.message, 'rose'),
    onSettled: () => setRebindLinkPendingId(null),
  })

  const unbindMutation = useMutation({
    mutationFn: async (accountId: number) =>
      unwrapOrThrow(await unbindMyAccount({ path: { account_id: accountId } })),
    onSuccess: (res) => {
      push(res.message, 'sage')
      qc.invalidateQueries({ queryKey: ['my-accounts'] })
      qc.invalidateQueries({ queryKey: ['me'] })
      qc.invalidateQueries({ queryKey: ['activities'] })
      qc.invalidateQueries({ queryKey: ['dashboard'], refetchType: 'inactive' })
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const openBindNew = () => {
    setRebindTarget(null)
    setQrModalOpen(true)
  }

  const openRebind = (acc: BoundAccountOut) => {
    setRebindTarget(acc)
    setQrModalOpen(true)
  }

  const handleUnbind = (acc: BoundAccountOut) => {
    const enrolled = acc.enrolled_projects_count ?? 0
    const hint =
      enrolled > 0
        ? `确认解绑「${acc.nickname || acc.external_ref}」？将释放 1 个车位，并同步取消关联的 ${enrolled} 个活动及青龙 config.sh 记录。`
        : `确认解绑「${acc.nickname || acc.external_ref}」并释放 1 个车位？`
    if (window.confirm(hint)) {
      unbindMutation.mutate(acc.id)
    }
  }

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

  const inviteCodeRef = useRef<HTMLDivElement | null>(null)
  const [editingRemarkId, setEditingRemarkId] = useState<number | null>(null)
  const [remarkDraft, setRemarkDraft] = useState('')

  const remarkMutation = useMutation({
    mutationFn: async ({ accountId, remark }: { accountId: number; remark: string }) => {
      const token = getStoredToken()
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      if (token) headers.Authorization = `Bearer ${token}`
      const resp = await fetch(`/api/me/bound-accounts/${accountId}/remark`, {
        method: 'PATCH',
        credentials: 'include',
        headers,
        body: JSON.stringify({ remark }),
      })
      const data = (await resp.json().catch(() => null)) as
        | { ok?: boolean; synced_to_upstream?: boolean; message?: string; account?: BoundAccountOut }
        | null
      if (!resp.ok) {
        throw new Error(data?.message || `保存备注失败 (${resp.status})`)
      }
      return data
    },
    onSuccess: (res) => {
      setEditingRemarkId(null)
      setRemarkDraft('')
      const tone =
        res?.synced_to_upstream === false && res?.message?.includes('失败') ? 'amber' : 'sage'
      push(res?.message || '备注已保存并同步至应用宝容器', tone)
      void qc.invalidateQueries({ queryKey: ['my-accounts'] })
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const [pwdOpen, setPwdOpen] = useState(false)
  const [curPwd, setCurPwd] = useState('')
  const [newPwd, setNewPwd] = useState('')
  const [confirmPwd, setConfirmPwd] = useState('')

  const changePwdMutation = useMutation({
    mutationFn: async () => {
      if (!curPwd) throw new Error('请输入当前密码')
      if (newPwd.length < 8) throw new Error('新密码至少 8 位')
      if (newPwd !== confirmPwd) throw new Error('两次输入的新密码不一致')
      const token = getStoredToken()
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      if (token) headers.Authorization = `Bearer ${token}`
      const resp = await fetch('/api/auth/change-password', {
        method: 'POST',
        credentials: 'include',
        headers,
        body: JSON.stringify({ current_password: curPwd, new_password: newPwd }),
      })
      const data = (await resp.json().catch(() => null)) as { message?: string } | null
      if (!resp.ok) throw new Error(data?.message || `修改失败 (${resp.status})`)
      return data
    },
    onSuccess: (res) => {
      setCurPwd('')
      setNewPwd('')
      setConfirmPwd('')
      setPwdOpen(false)
      push(res?.message || '密码已更新', 'sage')
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const handleCopyInvite = async (code: string) => {
    if (!code) return
    const res = await copyText(code, inviteCodeRef.current)
    if (res.ok) {
      setCopiedInvite(true)
      push('已复制个人邀请码', 'sage')
      window.setTimeout(() => setCopiedInvite(false), 1800)
    } else if (res.method === 'selected') {
      push('已选中，请按 Ctrl+C', 'amber')
    } else {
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
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-ink">密码管理</span>
                <button
                  type="button"
                  onClick={() => setPwdOpen((v) => !v)}
                  className="text-[11px] font-medium text-ink underline-offset-2 hover:underline cursor-pointer"
                >
                  {pwdOpen ? '收起' : '修改密码'}
                </button>
              </div>
              {pwdOpen ? (
                <div className="mt-3 space-y-2.5">
                  <input
                    type="password"
                    value={curPwd}
                    onChange={(e) => setCurPwd(e.target.value)}
                    placeholder="当前密码"
                    className="h-9 w-full rounded-xl border border-line-strong bg-surface px-3 text-xs text-ink outline-none focus:border-pill/40"
                  />
                  <input
                    type="password"
                    value={newPwd}
                    onChange={(e) => setNewPwd(e.target.value)}
                    placeholder="新密码（至少 8 位）"
                    className="h-9 w-full rounded-xl border border-line-strong bg-surface px-3 text-xs text-ink outline-none focus:border-pill/40"
                  />
                  <input
                    type="password"
                    value={confirmPwd}
                    onChange={(e) => setConfirmPwd(e.target.value)}
                    placeholder="确认新密码"
                    className="h-9 w-full rounded-xl border border-line-strong bg-surface px-3 text-xs text-ink outline-none focus:border-pill/40"
                  />
                  <div className="flex justify-end">
                    <PillButton
                      size="sm"
                      disabled={changePwdMutation.isPending}
                      onClick={() => changePwdMutation.mutate()}
                    >
                      {changePwdMutation.isPending ? '保存中…' : '保存新密码'}
                    </PillButton>
                  </div>
                </div>
              ) : (
                <p className="mt-1">
                  支持自助修改登录密码（修改后其他设备自动下线）；如遗忘密码请联系管理员重置临时密码。
                </p>
              )}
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

            <div className="mt-4 rounded-2xl border border-line bg-surface-soft p-4">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <MonoLabel className="text-[10px]">PERSONAL INVITE CODE</MonoLabel>
                  <div
                    ref={inviteCodeRef}
                    className="mt-1 select-text truncate font-mono text-base font-semibold tracking-wider text-ink"
                  >
                    {user.invite_code || '暂未分配专属邀请码'}
                  </div>
                </div>
                <PillButton
                  size="sm"
                  variant="secondary"
                  disabled={!user.invite_code}
                  onClick={() => user.invite_code && handleCopyInvite(user.invite_code)}
                >
                  {copiedInvite ? <Check className="size-3.5 text-sage" /> : <Copy className="size-3.5" />}
                  {copiedInvite ? '已复制' : '复制'}
                </PillButton>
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

      {/* YYB Account & Container Hosting Card */}
      <Card>
        <CardHeaderMeta
          eyebrow={`YYB ACCOUNTS · ${slotUsed}/${slotEffective} SLOTS`}
          title="应用宝账号与容器托管"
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
              {user.role === 'admin' && (
                <PillButton
                  size="sm"
                  variant="secondary"
                  disabled={syncMutation.isPending}
                  onClick={() => syncMutation.mutate()}
                >
                  <RefreshCw className={cn('size-3.5', syncMutation.isPending && 'animate-spin')} />
                  容器同步
                </PillButton>
              )}
              <PillButton
                size="sm"
                disabled={!accData?.can_bind_more}
                onClick={openBindNew}
              >
                <Plus className="size-3.5" />
                扫码绑号
              </PillButton>
            </div>
          }
        />

        <div className="mt-4 rounded-2xl border border-line bg-bg/65 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-medium text-ink">
              车位占用：<span className="font-mono">{slotUsed}</span> /{' '}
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
              const st = accountStatusMeta(acc.status, acc.endpoint_status)
              const channelLabel = formatScanChannelLabel(acc.login_channel || acc.channel)
              const isRefreshing = refreshingId === acc.id && refreshMutation.isPending
              const epTone =
                acc.endpoint_status === 'active'
                  ? 'sage'
                  : acc.endpoint_status === 'degraded'
                    ? 'rose'
                    : 'neutral'
              const proxyText =
                acc.proxy_mode === 'direct'
                  ? '直连'
                  : acc.proxy_label || (acc.proxy_mode ? `代理 (${acc.proxy_mode})` : '')
              const nextRenewalIso = acc.next_refresh_at || acc.credential_expires_at
              const needsRescan = Boolean(acc.rescan_recommended || acc.renewal_health === 'failing')
              return (
                <div
                  key={acc.id}
                  className="flex min-w-0 flex-col justify-between gap-3 rounded-[20px] border border-line bg-surface p-4"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3">
                      <BoundAccountAvatar
                        src={acc.avatar}
                        label={acc.nickname || acc.external_ref}
                      />
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate text-sm font-semibold text-ink">
                            {acc.nickname || acc.external_ref}
                          </span>
                          <Badge tone={st.tone} dot>
                            {st.label}
                          </Badge>
                          {needsRescan && (
                            <Badge tone="amber" className="px-1.5 py-0 text-[10px]">
                              建议重扫
                            </Badge>
                          )}
                        </div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 font-mono text-[11px] text-ink-muted">
                          <span className="truncate">
                            {/^\d+$/.test(acc.external_ref) ? 'ID' : 'OpenID'}: {acc.external_ref}
                          </span>
                          {acc.yyb_id != null && (
                            <span className="text-[10px] text-ink-faint">ID {acc.yyb_id}</span>
                          )}
                          {proxyText && (
                            <span className="text-[10px] text-ink-faint">· {proxyText}</span>
                          )}
                        </div>
                      </div>
                    </div>

                    <Badge tone="violet" className="shrink-0">
                      {channelLabel}
                    </Badge>
                  </div>

                  <div className="grid gap-1.5 rounded-xl border border-line bg-bg/60 px-3 py-2 text-[11px]">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-ink-muted">所属容器</span>
                      <span className="flex items-center gap-1.5 font-mono text-ink">
                        <span className="truncate">{acc.endpoint_name || `Endpoint #${acc.endpoint_id}`}</span>
                        <Badge tone={epTone} className="px-1.5 py-0 text-[9px]">
                          {(acc.endpoint_status || 'standby').toUpperCase()}
                        </Badge>
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-ink-muted">最后刷新</span>
                      <span className="font-mono text-ink-faint">
                        {acc.last_refresh_at ? formatTimeShort(acc.last_refresh_at) : formatTimeShort(acc.updated_at)}
                      </span>
                    </div>
                    {nextRenewalIso && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-ink-muted">下次续期</span>
                        <span className="font-mono text-ink-faint">
                          {formatTimeShort(nextRenewalIso)}
                        </span>
                      </div>
                    )}
                    {acc.last_keepalive_message && (
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-ink-muted">保活结果</span>
                        <span
                          className={cn(
                            'truncate',
                            acc.last_keepalive_ok === false ? 'text-rose' : 'text-sage',
                          )}
                        >
                          {acc.last_keepalive_message}
                        </span>
                      </div>
                    )}
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-ink-muted">关联活动</span>
                      <span className="font-mono text-ink">{acc.enrolled_projects_count ?? 0} 个</span>
                    </div>
                    <div className="border-t border-line pt-1.5">
                      {editingRemarkId === acc.id ? (
                        <div className="flex items-center gap-1.5">
                          <input
                            type="text"
                            maxLength={100}
                            value={remarkDraft}
                            onChange={(e) => setRemarkDraft(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                remarkMutation.mutate({ accountId: acc.id, remark: remarkDraft })
                              } else if (e.key === 'Escape') {
                                setEditingRemarkId(null)
                                setRemarkDraft('')
                              }
                            }}
                            placeholder="输入账号备注（保存后同步至应用宝容器）"
                            autoFocus
                            className="h-7 min-w-0 flex-1 rounded-lg border border-line-strong bg-surface px-2 text-xs text-ink outline-none focus:border-pill/40"
                          />
                          <button
                            type="button"
                            disabled={remarkMutation.isPending}
                            onClick={() =>
                              remarkMutation.mutate({ accountId: acc.id, remark: remarkDraft })
                            }
                            className="flex size-7 shrink-0 items-center justify-center rounded-lg bg-pill text-white dark:text-[#141416] hover:opacity-90 disabled:opacity-50 cursor-pointer"
                            title="保存备注"
                            aria-label="保存备注"
                          >
                            <Check className="size-3.5" />
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingRemarkId(null)
                              setRemarkDraft('')
                            }}
                            className="flex size-7 shrink-0 items-center justify-center rounded-lg border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
                            title="取消"
                            aria-label="取消"
                          >
                            <X className="size-3.5" />
                          </button>
                        </div>
                      ) : (
                        <div className="flex items-center justify-between gap-2">
                          <span className="shrink-0 text-ink-muted">账号备注</span>
                          <button
                            type="button"
                            onClick={() => {
                              setEditingRemarkId(acc.id)
                              setRemarkDraft(acc.remark || '')
                            }}
                            className="inline-flex min-w-0 items-center gap-1 text-right text-ink hover:text-ink-muted cursor-pointer"
                            title="点击编辑备注（保存后自动同步至应用宝容器）"
                          >
                            <span
                              className={cn(
                                'truncate',
                                acc.remark ? 'text-ink' : 'text-ink-faint',
                              )}
                            >
                              {acc.remark || '添加备注'}
                            </span>
                            <Pencil className="size-3 shrink-0 text-ink-faint" />
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-end gap-1.5 border-t border-line pt-2.5">
                    {acc.channel === 'yyb' && (
                      <>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          onClick={() => setJobsModalTarget(acc)}
                        >
                          <CalendarClock className="size-3.5" />
                          调度
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          onClick={() => setPushModalTarget(acc)}
                        >
                          <Bell className="size-3.5" />
                          推送
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          disabled={isRefreshing}
                          onClick={() => refreshMutation.mutate(acc.id)}
                        >
                          <RefreshCw className={cn('size-3.5', isRefreshing && 'animate-spin')} />
                          刷新
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          disabled={rebindLinkPendingId === acc.id && rebindLinkMutation.isPending}
                          onClick={() => rebindLinkMutation.mutate(acc.id)}
                          title="生成 30 分钟单次有效的免登录扫码更新链接"
                        >
                          {copiedRebindLinkId === acc.id ? (
                            <Check className="size-3.5 text-sage" />
                          ) : (
                            <Link2 className="size-3.5" />
                          )}
                          {copiedRebindLinkId === acc.id ? '已复制链接' : '更新链接'}
                        </PillButton>
                        <PillButton
                          size="sm"
                          variant="secondary"
                          onClick={() => openRebind(acc)}
                        >
                          重登
                        </PillButton>
                      </>
                    )}
                    <PillButton
                      size="sm"
                      variant="danger"
                      disabled={unbindMutation.isPending}
                      onClick={() => handleUnbind(acc)}
                    >
                      <Trash2 className="size-3.5" />
                      解绑
                    </PillButton>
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
              title="暂未绑定应用宝账号"
              description="1 个外部账号占用 1 个车位。点击扫码绑号（默认 PCMgr 渠道），绑定后即可在活动中心一键报名。"
              action={
                <PillButton size="sm" disabled={!accData?.can_bind_more} onClick={openBindNew}>
                  <Plus className="size-3.5" />
                  扫码绑号
                </PillButton>
              }
            />
          </div>
        )}
      </Card>

      <YybQrBindModal
        open={qrModalOpen}
        title={rebindTarget ? `重登 · ${rebindTarget.nickname || rebindTarget.external_ref}` : '绑定应用宝账号'}
        subtitle={
          rebindTarget
            ? '同账号重登将原位更新并支持切换渠道，不额外占用车位'
            : '支持 PCMgr / YYB / GameAssist 三渠道扫码绑定'
        }
        endpointId={rebindTarget?.endpoint_id ?? null}
        rebindAccountId={rebindTarget?.id ?? null}
        initialChannel={rebindTarget ? normalizeScanChannel(rebindTarget.login_channel) : 'pcmgr'}
        onClose={() => {
          setQrModalOpen(false)
          setRebindTarget(null)
        }}
      />

      <YybAccountPushModal
        open={Boolean(pushModalTarget)}
        account={pushModalTarget}
        onClose={() => setPushModalTarget(null)}
      />

      <YybAccountJobsModal
        open={Boolean(jobsModalTarget)}
        account={jobsModalTarget}
        onClose={() => setJobsModalTarget(null)}
      />
    </div>
  )
}
