import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  ArrowRightLeft,
  Check,
  Link2,
  RefreshCw,
  Search,
  Smartphone,
  Trash2,
  UserPlus,
} from 'lucide-react'
import type { AdminUserItem, AdminYybAccountItem } from '@/lib/api/types.gen'
import {
  adminAssignYybAccount,
  adminCreateYybRebindLink,
  adminListUsers,
  adminListYybAccounts,
  adminTransferYybAccount,
  adminUnbindYybAccount,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { copyText } from '@/lib/clipboard'
import { cn } from '@/lib/utils'
import {
  ADMIN_SELECT_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  FieldLabel,
} from '@/features/admin/components/AdminPrimitives'

type StateFilter = 'all' | 'unbound' | 'bound' | 'missing'

function AccountAvatar({ src, label }: { src?: string; label: string }) {
  const [failed, setFailed] = useState(false)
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

function stateBadge(state: AdminYybAccountItem['state']) {
  if (state === 'unbound') return { label: '未绑定', tone: 'amber' as const }
  if (state === 'missing') return { label: '容器缺失', tone: 'rose' as const }
  return { label: '已绑定', tone: 'sage' as const }
}

interface TargetModalState {
  mode: 'assign' | 'transfer'
  item: AdminYybAccountItem
}

export function AdminYybAccountsTab() {
  const qc = useQueryClient()
  const { push } = useToast()
  const [stateFilter, setStateFilter] = useState<StateFilter>('all')
  const [searchInput, setSearchInput] = useState('')
  const [copiedId, setCopiedId] = useState<number | null>(null)
  const [targetModal, setTargetModal] = useState<TargetModalState | null>(null)
  const [selectedUserId, setSelectedUserId] = useState<string>('')
  const [forceSlot, setForceSlot] = useState(false)
  const [userSearch, setUserSearch] = useState('')

  const accountsQuery = useQuery({
    queryKey: ['admin-yyb-accounts', stateFilter, searchInput.trim()],
    queryFn: async () =>
      unwrapOrThrow(
        await adminListYybAccounts({
          query: {
            state: stateFilter,
            q: searchInput.trim() || undefined,
          },
        }),
      ),
  })

  const usersForPickQuery = useQuery({
    queryKey: ['admin-users-pick'],
    enabled: Boolean(targetModal),
    staleTime: 30_000,
    queryFn: async () =>
      unwrapOrThrow(
        await adminListUsers({
          query: { page: 1, size: 100 },
        }),
      ),
  })

  const pickableUsers = useMemo(() => {
    const all = usersForPickQuery.data?.items ?? []
    const kw = userSearch.trim().toLowerCase()
    return all.filter((u) => {
      if (targetModal?.mode === 'transfer' && u.id === targetModal.item.owner_user_id) {
        return false
      }
      if (!kw) return true
      return (
        u.email.toLowerCase().includes(kw) ||
        (u.nickname || '').toLowerCase().includes(kw) ||
        String(u.id) === kw
      )
    })
  }, [usersForPickQuery.data?.items, userSearch, targetModal])

  const invalidateAll = () => {
    void qc.invalidateQueries({ queryKey: ['admin-yyb-accounts'] })
    void qc.invalidateQueries({ queryKey: ['admin-users'] })
    void qc.invalidateQueries({ queryKey: ['admin-users-pick'] })
    void qc.invalidateQueries({ queryKey: ['my-accounts'] })
  }

  const assignMutation = useMutation({
    mutationFn: async () => {
      if (!targetModal || targetModal.mode !== 'assign') throw new Error('参数错误')
      const uid = Number(selectedUserId)
      if (!uid) throw new Error('请选择目标用户')
      const it = targetModal.item
      return unwrapOrThrow(
        await adminAssignYybAccount({
          body: {
            endpoint_id: it.endpoint_id,
            external_ref: it.external_ref,
            target_user_id: uid,
            nickname: it.nickname || '',
            remark: it.remark || '',
            login_channel: it.login_channel || 'pcmgr',
            yyb_id: it.yyb_id ?? undefined,
            avatar: it.avatar || '',
            force_slot: forceSlot,
          },
        }),
      )
    },
    onSuccess: (res) => {
      push(res.message, 'sage')
      setTargetModal(null)
      setSelectedUserId('')
      setForceSlot(false)
      invalidateAll()
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const transferMutation = useMutation({
    mutationFn: async () => {
      if (!targetModal || targetModal.mode !== 'transfer' || !targetModal.item.account_id) {
        throw new Error('参数错误')
      }
      const uid = Number(selectedUserId)
      if (!uid) throw new Error('请选择目标用户')
      return unwrapOrThrow(
        await adminTransferYybAccount({
          path: { account_id: targetModal.item.account_id },
          body: { target_user_id: uid, force_slot: forceSlot },
        }),
      )
    },
    onSuccess: (res) => {
      push(res.message, 'sage')
      setTargetModal(null)
      setSelectedUserId('')
      setForceSlot(false)
      invalidateAll()
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const unbindMutation = useMutation({
    mutationFn: async (accountId: number) =>
      unwrapOrThrow(await adminUnbindYybAccount({ path: { account_id: accountId } })),
    onSuccess: (res) => {
      push(res.message, 'sage')
      invalidateAll()
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const rebindLinkMutation = useMutation({
    mutationFn: async (accountId: number) => ({
      accountId,
      res: unwrapOrThrow(await adminCreateYybRebindLink({ path: { account_id: accountId } })),
    }),
    onSuccess: async ({ accountId, res }) => {
      const fullUrl = `${window.location.origin}${res.path}`
      const copyRes = await copyText(fullUrl)
      if (copyRes.ok) {
        setCopiedId(accountId)
        push('已复制免登录更新链接（30 分钟有效，单次使用）', 'sage')
        window.setTimeout(() => {
          setCopiedId((prev) => (prev === accountId ? null : prev))
        }, 2500)
      } else {
        window.prompt('复制失败，请手动复制此更新链接：', fullUrl)
      }
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const handleUnbind = (it: AdminYybAccountItem) => {
    if (!it.account_id) return
    const ownerLabel = it.owner_nickname || it.owner_email || `UID#${it.owner_user_id}`
    const extra =
      (it.enrolled_projects_count ?? 0) > 0
        ? `并将级联取消其关联的 ${it.enrolled_projects_count ?? 0} 个活动（截止前自动退分）`
        : ''
    if (
      window.confirm(
        `确认代为解绑「${ownerLabel}」的账号「${it.nickname || it.external_ref}」？将释放 1 个车位${extra}。`,
      )
    ) {
      unbindMutation.mutate(it.account_id)
    }
  }

  const openModal = (mode: 'assign' | 'transfer', item: AdminYybAccountItem) => {
    setTargetModal({ mode, item })
    setSelectedUserId('')
    setForceSlot(false)
    setUserSearch('')
  }

  const counts = accountsQuery.data?.counts ?? {}
  const items = accountsQuery.data?.items ?? []

  return (
    <div className="flex flex-col gap-4">
      <Card className="p-4">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="overflow-x-auto">
            <SegmentedControl<StateFilter>
              value={stateFilter}
              onChange={setStateFilter}
              options={[
                { value: 'all', label: `全部 (${counts.all ?? 0})` },
                { value: 'unbound', label: `未绑定 (${counts.unbound ?? 0})` },
                { value: 'bound', label: `已绑定 (${counts.bound ?? 0})` },
                { value: 'missing', label: `容器缺失 (${counts.missing ?? 0})` },
              ]}
            />
          </div>
          <div className="flex items-center gap-2">
            <div className="relative min-w-0 flex-1 lg:w-64">
              <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
              <Input
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="搜昵称 / 备注 / OpenID / 邮箱"
                className="pl-9"
              />
            </div>
            <PillButton
              size="sm"
              variant="secondary"
              disabled={accountsQuery.isFetching}
              onClick={() => void accountsQuery.refetch()}
            >
              <RefreshCw className={cn('size-3.5', accountsQuery.isFetching && 'animate-spin')} />
              刷新
            </PillButton>
          </div>
        </div>
      </Card>

      {(accountsQuery.data?.upstream_errors?.length ?? 0) > 0 && (
        <div className="flex items-start gap-2 rounded-2xl border border-amber/30 bg-amber-soft px-4 py-3 text-xs text-amber">
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <div className="min-w-0">
            <div className="font-semibold">部分应用宝容器暂不可达，已展示本地已绑定记录</div>
            <div className="mt-0.5 break-all opacity-90">
              {accountsQuery.data?.upstream_errors?.join('；')}
            </div>
          </div>
        </div>
      )}

      {accountsQuery.isLoading ? (
        <AdminListSkeleton rows={4} />
      ) : accountsQuery.isError ? (
        <AdminErrorCard
          title="无法加载容器托管账号"
          message={extractApiError(accountsQuery.error)}
          onRetry={() => void accountsQuery.refetch()}
        />
      ) : items.length === 0 ? (
        <EmptyState
          icon={<Smartphone className="size-5" />}
          code="NO YYB ACCOUNTS"
          title="暂无匹配的托管账号"
          description="切换筛选状态或等待朋友在应用宝容器/托管鸭扫码绑定后再刷新查看。"
        />
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {items.map((it) => {
            const badge = stateBadge(it.state)
            const key = `${it.endpoint_id}:${it.external_ref}:${it.account_id ?? 'u'}`
            return (
              <Card key={key} className="flex flex-col justify-between gap-3 p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-3">
                    <AccountAvatar src={it.avatar} label={it.nickname || it.external_ref} />
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="truncate text-sm font-semibold text-ink">
                          {it.nickname || it.external_ref}
                        </span>
                        <Badge tone={badge.tone} dot>
                          {badge.label}
                        </Badge>
                      </div>
                      <div className="mt-0.5 truncate font-mono text-[11px] text-ink-muted">
                        {it.external_ref}
                        {it.remark ? ` · 备注: ${it.remark}` : ''}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-ink-faint">
                        <span>容器：{it.endpoint_name || `#${it.endpoint_id}`}</span>
                        <span>· 渠道：{it.login_channel || 'pcmgr'}</span>
                      </div>
                    </div>
                  </div>
                </div>

                <div className="rounded-xl border border-line bg-bg/65 px-3 py-2 text-xs">
                  {it.state === 'unbound' ? (
                    <span className="text-amber">
                      容器内已登录，尚未归属给任何托管鸭用户（不会再被「容器同步」误吸）
                    </span>
                  ) : (
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="truncate text-ink">
                        归属：
                        <span className="font-semibold">
                          {it.owner_nickname || it.owner_email || `UID#${it.owner_user_id}`}
                        </span>
                        {it.owner_email && (
                          <span className="ml-1 font-mono text-[11px] text-ink-faint">
                            ({it.owner_email})
                          </span>
                        )}
                      </span>
                      <span className="font-mono text-[11px] text-ink-muted">
                        {it.enrolled_projects_count} 个活动
                      </span>
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap items-center justify-end gap-1.5">
                  {it.state === 'unbound' ? (
                    <PillButton size="sm" onClick={() => openModal('assign', it)}>
                      <UserPlus className="size-3.5" />
                      分配给用户
                    </PillButton>
                  ) : (
                    <>
                      {it.account_id && (
                        <>
                          <PillButton
                            size="sm"
                            variant="secondary"
                            disabled={rebindLinkMutation.isPending}
                            onClick={() => rebindLinkMutation.mutate(it.account_id!)}
                            title="生成 30 分钟单次有效免登录更新链接发给朋友"
                          >
                            {copiedId === it.account_id ? (
                              <Check className="size-3.5 text-sage" />
                            ) : (
                              <Link2 className="size-3.5" />
                            )}
                            {copiedId === it.account_id ? '已复制' : '更新链接'}
                          </PillButton>
                          <PillButton
                            size="sm"
                            variant="secondary"
                            onClick={() => openModal('transfer', it)}
                          >
                            <ArrowRightLeft className="size-3.5" />
                            转移
                          </PillButton>
                          <PillButton
                            size="sm"
                            variant="danger"
                            disabled={unbindMutation.isPending}
                            onClick={() => handleUnbind(it)}
                          >
                            <Trash2 className="size-3.5" />
                            解绑
                          </PillButton>
                        </>
                      )}
                    </>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}

      <AdminModal
        open={Boolean(targetModal)}
        onClose={() => setTargetModal(null)}
        title={targetModal?.mode === 'transfer' ? '转移账号归属' : '分配账号给用户'}
        description={
          targetModal?.mode === 'transfer'
            ? `将「${targetModal.item.nickname || targetModal.item.external_ref}」移至新用户（原用户关联活动将自动取消并在截止前退分）`
            : `将容器内未绑定账号「${targetModal?.item.nickname || targetModal?.item.external_ref}」分配给指定用户`
        }
      >
        <div className="space-y-4">
          <div>
            <FieldLabel label="筛选目标用户" />
            <Input
              value={userSearch}
              onChange={(e) => setUserSearch(e.target.value)}
              placeholder="输入邮箱 / 昵称 / UID 快速筛选"
            />
          </div>

          <div>
            <FieldLabel label="选择目标用户" required />
            <select
              className={ADMIN_SELECT_CLASS}
              value={selectedUserId}
              onChange={(e) => setSelectedUserId(e.target.value)}
            >
              <option value="">请选择用户…</option>
              {pickableUsers.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.nickname || u.email} ({u.email}) · 车位 {u.slot_used}/{u.slot_effective}
                </option>
              ))}
            </select>
          </div>

          <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-line bg-bg/70 px-3 py-2.5 text-xs text-ink">
            <input
              type="checkbox"
              checked={forceSlot}
              onChange={(e) => setForceSlot(e.target.checked)}
              className="size-4 accent-pill"
            />
            <span>忽略车位上限强制{targetModal?.mode === 'transfer' ? '转移' : '分配'}（写入审计日志）</span>
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <PillButton variant="secondary" onClick={() => setTargetModal(null)}>
              取消
            </PillButton>
            <PillButton
              disabled={
                !selectedUserId || assignMutation.isPending || transferMutation.isPending
              }
              onClick={() => {
                if (targetModal?.mode === 'transfer') {
                  transferMutation.mutate()
                } else {
                  assignMutation.mutate()
                }
              }}
            >
              {targetModal?.mode === 'transfer' ? '确认转移' : '确认分配'}
            </PillButton>
          </div>
        </div>
      </AdminModal>
    </div>
  )
}

export function AdminUserAccountsModal({
  open,
  user,
  onClose,
}: {
  open: boolean
  user: AdminUserItem | null
  onClose: () => void
}) {
  const qc = useQueryClient()
  const { push } = useToast()
  const [copiedId, setCopiedId] = useState<number | null>(null)

  const listQuery = useQuery({
    queryKey: ['admin-yyb-accounts', 'user-modal', user?.email],
    enabled: open && Boolean(user),
    queryFn: async () =>
      unwrapOrThrow(
        await adminListYybAccounts({
          query: { state: 'bound', q: user?.email || undefined },
        }),
      ),
  })

  const userItems = (listQuery.data?.items ?? []).filter(
    (it) => it.owner_user_id === user?.id,
  )

  const unbindMutation = useMutation({
    mutationFn: async (accountId: number) =>
      unwrapOrThrow(await adminUnbindYybAccount({ path: { account_id: accountId } })),
    onSuccess: (res) => {
      push(res.message, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-yyb-accounts'] })
      void qc.invalidateQueries({ queryKey: ['admin-users'] })
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const rebindLinkMutation = useMutation({
    mutationFn: async (accountId: number) => ({
      accountId,
      res: unwrapOrThrow(await adminCreateYybRebindLink({ path: { account_id: accountId } })),
    }),
    onSuccess: async ({ accountId, res }) => {
      const fullUrl = `${window.location.origin}${res.path}`
      const copyRes = await copyText(fullUrl)
      if (copyRes.ok) {
        setCopiedId(accountId)
        push('已复制免登录更新链接（30 分钟有效，单次使用）', 'sage')
        window.setTimeout(() => {
          setCopiedId((prev) => (prev === accountId ? null : prev))
        }, 2500)
      } else {
        window.prompt('复制失败，请手动复制此更新链接：', fullUrl)
      }
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  return (
    <AdminModal
      open={open && Boolean(user)}
      onClose={onClose}
      title={`托管账号 · ${user?.nickname || user?.email || ''}`}
      description={`当前车位占用 ${user?.slot_used ?? 0}/${user?.slot_effective ?? 0}，可直接生成免登录更新链接或代为解绑。`}
    >
      {listQuery.isLoading ? (
        <AdminListSkeleton rows={2} />
      ) : userItems.length === 0 ? (
        <div className="py-8 text-center text-xs text-ink-muted">
          该用户暂未绑定应用宝账号（可在「托管账号」Tab 分配未绑定账号）。
        </div>
      ) : (
        <div className="space-y-2.5">
          {userItems.map((it) => (
            <div
              key={it.account_id ?? it.external_ref}
              className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/65 p-3"
            >
              <div className="flex min-w-0 items-center gap-2.5">
                <AccountAvatar src={it.avatar} label={it.nickname || it.external_ref} />
                <div className="min-w-0">
                  <div className="truncate text-sm font-medium text-ink">
                    {it.nickname || it.external_ref}
                  </div>
                  <div className="truncate font-mono text-[11px] text-ink-muted">
                    {it.external_ref} · {it.enrolled_projects_count} 个活动
                  </div>
                </div>
              </div>
              {it.account_id && (
                <div className="flex items-center gap-1.5">
                  <PillButton
                    size="sm"
                    variant="secondary"
                    disabled={rebindLinkMutation.isPending}
                    onClick={() => rebindLinkMutation.mutate(it.account_id!)}
                  >
                    {copiedId === it.account_id ? (
                      <Check className="size-3.5 text-sage" />
                    ) : (
                      <Link2 className="size-3.5" />
                    )}
                    {copiedId === it.account_id ? '已复制' : '更新链接'}
                  </PillButton>
                  <PillButton
                    size="sm"
                    variant="danger"
                    disabled={unbindMutation.isPending}
                    onClick={() => {
                      if (
                        window.confirm(
                          `确认解绑「${it.nickname || it.external_ref}」并释放 1 个车位？`,
                        )
                      ) {
                        unbindMutation.mutate(it.account_id!)
                      }
                    }}
                  >
                    <Trash2 className="size-3.5" />
                    解绑
                  </PillButton>
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </AdminModal>
  )
}
