import { useState } from 'react'
import type { AdminUserItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Coins, KeyRound, Mail, Plus, Search, Shield, Smartphone, Ticket, Trash2, UserCog } from 'lucide-react'
import {
  adminAdjustUserPoints,
  adminCreateInvite,
  adminCreateWhitelist,
  adminDeleteInvite,
  adminDeleteWhitelist,
  adminListInvites,
  adminListUsers,
  adminListWhitelist,
  adminResetUserPassword,
  adminUpdateUser,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MembershipBadge } from '@/components/ui/MembershipBadge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl, type SegmentedOption } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout, useAdminMe } from '@/features/admin/components/AdminLayout'
import {
  ADMIN_SELECT_CLASS,
  ADMIN_TEXTAREA_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  CopyableSecretModal,
  FieldLabel,
  PaginationBar,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'
import { datetimeLocalToIso, isoToDatetimeLocal } from '@/features/admin/components/UnitHelpers'
import {
  AdminUserAccountsModal,
  AdminYybAccountsTab,
} from '@/features/admin/components/AdminYybAccountsTab'

type UsersTab = 'users' | 'accounts' | 'invites' | 'whitelist'

const TAB_OPTIONS: ReadonlyArray<SegmentedOption<UsersTab>> = [
  { value: 'users', label: '用户管理', icon: <Shield className="size-3.5" /> },
  { value: 'accounts', label: '托管账号', icon: <Smartphone className="size-3.5" /> },
  { value: 'invites', label: '邀请码', icon: <Ticket className="size-3.5" /> },
  { value: 'whitelist', label: '邮箱白名单', icon: <Mail className="size-3.5" /> },
]

export function AdminUsersPage() {
  return (
    <AdminLayout
      title="用户与准入"
      description="管理用户角色、VIP 等级、车位额度、积分调账、临时重置密码以及邀请码/邮箱白名单。"
    >
      <AdminUsersContent />
    </AdminLayout>
  )
}

function AdminUsersContent() {
  const me = useAdminMe()
  const qc = useQueryClient()
  const { push } = useToast()
  const [tab, setTab] = useState<UsersTab>('users')

  // Users filters & pagination
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [roleFilter, setRoleFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [page, setPage] = useState(1)
  const size = 20

  // Modals state
  const [editingUser, setEditingUser] = useState<AdminUserItem | null>(null)
  const [editNickname, setEditNickname] = useState('')
  const [editRole, setEditRole] = useState<'user' | 'admin'>('user')
  const [editStatus, setEditStatus] = useState<'normal' | 'banned'>('normal')
  const [editVipLevel, setEditVipLevel] = useState(0)
  const [editVipExpireLocal, setEditVipExpireLocal] = useState('')
  const [editClearVipExpire, setEditClearVipExpire] = useState(false)
  const [editSlotTotal, setEditSlotTotal] = useState(1)
  const [editRemark, setEditRemark] = useState('')

  const [pointsTarget, setPointsTarget] = useState<AdminUserItem | null>(null)
  const [pointsDelta, setPointsDelta] = useState('')
  const [pointsNote, setPointsNote] = useState('')

  const [resetTarget, setResetTarget] = useState<AdminUserItem | null>(null)
  const [accountsTarget, setAccountsTarget] = useState<AdminUserItem | null>(null)
  const [oneTimePwdModal, setOneTimePwdModal] = useState<{
    open: boolean
    email: string
    password: string
  }>({ open: false, email: '', password: '' })

  // Invite create modal
  const [inviteModalOpen, setInviteModalOpen] = useState(false)
  const [inviteCode, setInviteCode] = useState('')
  const [inviteKind, setInviteKind] = useState<'single' | 'limited' | 'permanent'>('single')
  const [inviteMaxUses, setInviteMaxUses] = useState('5')
  const [inviteExpiresLocal, setInviteExpiresLocal] = useState('')
  const [inviteNote, setInviteNote] = useState('')

  // Whitelist create modal
  const [whitelistModalOpen, setWhitelistModalOpen] = useState(false)
  const [whitelistEmail, setWhitelistEmail] = useState('')
  const [whitelistNote, setWhitelistNote] = useState('')

  const usersQuery = useQuery({
    queryKey: ['admin-users', page, size, q, roleFilter, statusFilter],
    enabled: tab === 'users',
    queryFn: async () =>
      unwrapOrThrow(
        await adminListUsers({
          query: {
            page,
            size,
            q: q || undefined,
            role: roleFilter || undefined,
            status: statusFilter || undefined,
          },
        }),
      ),
  })

  const invitesQuery = useQuery({
    queryKey: ['admin-invites'],
    enabled: tab === 'invites',
    queryFn: async () => unwrapOrThrow(await adminListInvites()),
  })

  const whitelistQuery = useQuery({
    queryKey: ['admin-whitelist'],
    enabled: tab === 'whitelist',
    queryFn: async () => unwrapOrThrow(await adminListWhitelist()),
  })

  const openEditModal = (u: AdminUserItem) => {
    setEditingUser(u)
    setEditNickname(u.nickname)
    setEditRole(u.role)
    setEditStatus(u.status)
    setEditVipLevel(u.vip_level)
    setEditVipExpireLocal(isoToDatetimeLocal(u.vip_expire))
    setEditClearVipExpire(false)
    setEditSlotTotal(u.slot_total)
    setEditRemark(u.remark ?? '')
  }

  const updateUserMutation = useMutation({
    mutationFn: async () => {
      if (!editingUser) throw new Error('未选择用户')
      const trimmedNickname = editNickname.trim()
      if (!trimmedNickname) {
        throw new Error('昵称不能为空')
      }
      const body: {
        nickname?: string | null
        role?: 'user' | 'admin' | null
        status?: 'normal' | 'banned' | null
        vip_level?: number | null
        vip_expire?: string | null
        slot_total?: number | null
        remark?: string | null
      } = {
        nickname: trimmedNickname,
        role: editRole,
        status: editStatus,
        vip_level: editVipLevel,
        slot_total: editSlotTotal,
        remark: editRemark.trim(),
      }
      if (editClearVipExpire) {
        body.vip_expire = null
      } else if (editVipExpireLocal.trim()) {
        const iso = datetimeLocalToIso(editVipExpireLocal)
        if (!iso) throw new Error('VIP 过期时间格式无效')
        body.vip_expire = iso
      } else if (editingUser.vip_expire) {
        body.vip_expire = null
      }
      return unwrapOrThrow(
        await adminUpdateUser({
          path: { user_id: editingUser.id },
          body,
        }),
      )
    },
    onSuccess: (updated) => {
      push(`已更新用户 ${updated.email}`, 'sage')
      setEditingUser(null)
      void qc.invalidateQueries({ queryKey: ['admin-users'] })
      void qc.invalidateQueries({ queryKey: ['admin-overview-users'] })
      void qc.invalidateQueries({ queryKey: ['me'] })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const adjustPointsMutation = useMutation({
    mutationFn: async () => {
      if (!pointsTarget) throw new Error('未选择用户')
      const deltaNum = Number(pointsDelta)
      if (!Number.isInteger(deltaNum) || deltaNum === 0) {
        throw new Error('调整分值必须为非零整数（单位：分，100 分 = 1.00 PTS）')
      }
      const trimmedNote = pointsNote.trim()
      if (!trimmedNote) {
        throw new Error('请填写调账备注')
      }
      if (Math.abs(deltaNum) >= 10_000) {
        if (trimmedNote.length < 2) {
          throw new Error('大额调账（>= 100 PTS）必须填写至少 2 个字的明确备注')
        }
        const ok = window.confirm(
          `确认对用户 ${pointsTarget.email} 执行大额积分调整 ${deltaNum > 0 ? '+' : ''}${formatPoints(deltaNum)} PTS？\n备注：${trimmedNote}`,
        )
        if (!ok) {
          throw new Error('已取消大额调账')
        }
      }
      return unwrapOrThrow(
        await adminAdjustUserPoints({
          path: { user_id: pointsTarget.id },
          body: { delta: deltaNum, note: trimmedNote },
        }),
      )
    },
    onSuccess: (res) => {
      push(
        `调账成功，当前余额 ${formatPoints(res.balance_after)} PTS`,
        'sage',
      )
      setPointsTarget(null)
      setPointsDelta('')
      setPointsNote('')
      void qc.invalidateQueries({ queryKey: ['admin-users'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const resetPwdMutation = useMutation({
    mutationFn: async (user: AdminUserItem) => {
      const res = unwrapOrThrow(await adminResetUserPassword({ path: { user_id: user.id } }))
      return { res, email: user.email }
    },
    onSuccess: ({ res, email }) => {
      setResetTarget(null)
      setOneTimePwdModal({
        open: true,
        email,
        password: res.temporary_password,
      })
      push('临时密码已生成，用户旧会话已吊销', 'sage')
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const createInviteMutation = useMutation({
    mutationFn: async () => {
      const maxUsesNum =
        inviteKind === 'single' ? 1 : inviteKind === 'permanent' ? 0 : Math.max(1, Number(inviteMaxUses) || 1)
      const expiresIso = inviteExpiresLocal.trim() ? datetimeLocalToIso(inviteExpiresLocal) : null
      if (inviteExpiresLocal.trim() && !expiresIso) {
        throw new Error('过期时间格式无效')
      }
      return unwrapOrThrow(
        await adminCreateInvite({
          body: {
            code: inviteCode.trim() || null,
            kind: inviteKind,
            max_uses: maxUsesNum,
            expires_at: expiresIso,
            note: inviteNote.trim(),
          },
        }),
      )
    },
    onSuccess: (item) => {
      push(`邀请码 ${item.code} 已创建`, 'sage')
      setInviteModalOpen(false)
      setInviteCode('')
      setInviteKind('single')
      setInviteMaxUses('5')
      setInviteExpiresLocal('')
      setInviteNote('')
      void qc.invalidateQueries({ queryKey: ['admin-invites'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const deleteInviteMutation = useMutation({
    mutationFn: async (inviteId: number) =>
      unwrapOrThrow(await adminDeleteInvite({ path: { invite_id: inviteId } })),
    onSuccess: () => {
      push('邀请码已删除', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-invites'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const createWhitelistMutation = useMutation({
    mutationFn: async () => {
      const email = whitelistEmail.trim()
      if (!email || !email.includes('@')) {
        throw new Error('请输入有效邮箱地址')
      }
      return unwrapOrThrow(
        await adminCreateWhitelist({
          body: { email, note: whitelistNote.trim() },
        }),
      )
    },
    onSuccess: (item) => {
      push(`白名单 ${item.email} 已添加`, 'sage')
      setWhitelistModalOpen(false)
      setWhitelistEmail('')
      setWhitelistNote('')
      void qc.invalidateQueries({ queryKey: ['admin-whitelist'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const deleteWhitelistMutation = useMutation({
    mutationFn: async (entryId: number) =>
      unwrapOrThrow(await adminDeleteWhitelist({ path: { entry_id: entryId } })),
    onSuccess: () => {
      push('白名单记录已删除', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-whitelist'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const isSelfEditing = editingUser !== null && me !== null && editingUser.id === me.id
  const deltaNum = Number(pointsDelta)
  const deltaValid = pointsDelta.trim() !== '' && Number.isInteger(deltaNum) && deltaNum !== 0

  return (
    <>
      <AdminHeaderActions>
        <SegmentedControl
          options={TAB_OPTIONS}
          value={tab}
          onChange={setTab}
        />
      </AdminHeaderActions>
      {tab === 'users' && (
        <div className="flex flex-col gap-4">
          <Card className="p-4">
            <form
              className="grid gap-3 sm:grid-cols-12"
              onSubmit={(ev) => {
                ev.preventDefault()
                setPage(1)
                setQ(qInput.trim())
              }}
            >
              <div className="relative sm:col-span-5">
                <Search className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
                <Input
                  value={qInput}
                  onChange={(e) => setQInput(e.target.value)}
                  placeholder="搜索邮箱或昵称..."
                  className="pl-10"
                />
              </div>
              <div className="sm:col-span-3">
                <select
                  aria-label="按角色筛选"
                  className={ADMIN_SELECT_CLASS}
                  value={roleFilter}
                  onChange={(e) => {
                    setRoleFilter(e.target.value)
                    setPage(1)
                  }}
                >
                  <option value="">全部角色</option>
                  <option value="user">user (普通用户)</option>
                  <option value="admin">admin (管理员)</option>
                </select>
              </div>
              <div className="sm:col-span-2">
                <select
                  aria-label="按状态筛选"
                  className={ADMIN_SELECT_CLASS}
                  value={statusFilter}
                  onChange={(e) => {
                    setStatusFilter(e.target.value)
                    setPage(1)
                  }}
                >
                  <option value="">全部状态</option>
                  <option value="normal">normal (正常)</option>
                  <option value="banned">banned (封禁)</option>
                </select>
              </div>
              <div className="flex gap-2 sm:col-span-2">
                <PillButton type="submit" className="w-full">
                  查询
                </PillButton>
              </div>
            </form>
          </Card>

          {usersQuery.isLoading ? (
            <AdminListSkeleton rows={5} />
          ) : usersQuery.isError ? (
            <AdminErrorCard
              title="无法加载用户列表"
              message={extractApiError(usersQuery.error)}
              onRetry={() => usersQuery.refetch()}
            />
          ) : (usersQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<UsersIconFallback />}
              code="EMPTY USERS"
              title="未找到匹配用户"
              description="尝试清空搜索词或切换角色/状态筛选条件。"
              action={
                <PillButton
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setQInput('')
                    setQ('')
                    setRoleFilter('')
                    setStatusFilter('')
                    setPage(1)
                  }}
                >
                  重置筛选
                </PillButton>
              }
            />
          ) : (
            <>
              <Card className="hidden overflow-hidden p-0 md:block">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                        <th className="px-4 py-3 font-medium">ID / 账号</th>
                        <th className="px-4 py-3 font-medium">角色与状态</th>
                        <th className="px-4 py-3 font-medium">积分余额</th>
                        <th className="px-4 py-3 font-medium">VIP / 车位</th>
                        <th className="px-4 py-3 font-medium">最近登录</th>
                        <th className="px-4 py-3 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {usersQuery.data?.items.map((u) => (
                        <tr key={u.id} className="hover:bg-black/[0.015]">
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-2">
                              <span className="font-mono text-xs text-ink-faint">#{u.id}</span>
                              <span className="font-medium text-ink">{u.nickname || '未命名'}</span>
                              {me?.id === u.id && <Badge tone="violet">当前账号</Badge>}
                            </div>
                            <div className="mt-0.5 font-mono text-xs text-ink-muted">{u.email}</div>
                            {u.remark && (
                              <div className="mt-0.5 text-[11px] text-ink-faint">备注：{u.remark}</div>
                            )}
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex flex-wrap gap-1.5">
                              <StatusBadge status={u.role} />
                              <StatusBadge status={u.status} />
                            </div>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs tabular-nums">
                            <div className="font-semibold text-ink">
                              {formatPoints(u.points_balance)} PTS
                            </div>
                            <div className="text-ink-faint">
                              已消耗 {formatPoints(u.points_spent)}
                            </div>
                          </td>
                          <td className="px-4 py-3 text-xs">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <MembershipBadge level={u.vip_level} compact />
                              <span className="font-mono tabular-nums text-ink-muted">
                                车位 {u.slot_used}/{u.slot_effective}
                              </span>
                            </div>
                            <div className="mt-0.5 font-mono text-[10px] text-ink-faint">
                              基础+永久 {u.slot_total} · VIP +{Math.max(0, u.slot_effective - u.slot_total)}
                            </div>
                            {u.over_limit && (
                              <div className="mt-0.5 font-mono text-[10px] text-rose">
                                超限 · 禁止新增绑定
                              </div>
                            )}
                            {u.vip_expire && (
                              <div className="mt-0.5 font-mono text-[10px] text-ink-faint">
                                到期 {formatTimeShort(u.vip_expire)}
                              </div>
                            )}
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                            <div>{formatTimeShort(u.last_login_at)}</div>
                            {u.last_login_ip && (
                              <div className="text-[11px] text-ink-faint">{u.last_login_ip}</div>
                            )}
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex justify-end gap-1.5">
                              <PillButton
                                size="sm"
                                variant="secondary"
                                onClick={() => openEditModal(u)}
                              >
                                <UserCog className="size-3.5" />
                                编辑
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant="secondary"
                                onClick={() => {
                                  setPointsTarget(u)
                                  setPointsDelta('')
                                  setPointsNote('')
                                }}
                              >
                                <Coins className="size-3.5" />
                                调账
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant="amber"
                                onClick={() => setResetTarget(u)}
                              >
                                <KeyRound className="size-3.5" />
                                重置密码
                              </PillButton>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {usersQuery.data?.items.map((u) => (
                  <Card key={u.id} className="p-4">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-xs text-ink-faint">#{u.id}</span>
                          <span className="truncate font-semibold text-ink">
                            {u.nickname || '未命名'}
                          </span>
                          {me?.id === u.id && <Badge tone="violet">我</Badge>}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-xs text-ink-muted">
                          {u.email}
                        </div>
                      </div>
                      <div className="flex shrink-0 gap-1">
                        <StatusBadge status={u.role} />
                        <StatusBadge status={u.status} />
                      </div>
                    </div>

                    <div className="mt-3 grid grid-cols-2 gap-2 rounded-2xl bg-bg/70 p-3 font-mono text-xs tabular-nums">
                      <div>
                        <div className="text-[10px] text-ink-faint">BALANCE</div>
                        <div className="font-semibold text-ink">
                          {formatPoints(u.points_balance)} PTS
                        </div>
                      </div>
                      <div>
                        <div className="text-[10px] text-ink-faint">MEMBERSHIP / SLOTS</div>
                        <div className="mt-1 flex flex-wrap items-center gap-1.5 font-semibold text-ink">
                          <MembershipBadge level={u.vip_level} compact />
                          <span>{u.slot_used}/{u.slot_effective}</span>
                        </div>
                        <div className="mt-0.5 text-[10px] font-normal text-ink-faint">
                          基础+永久 {u.slot_total} · VIP +{Math.max(0, u.slot_effective - u.slot_total)}
                        </div>
                      </div>
                    </div>

                    <div className="mt-3 flex flex-wrap gap-2">
                      <PillButton size="sm" variant="secondary" onClick={() => openEditModal(u)}>
                        编辑
                      </PillButton>
                      <PillButton
                        size="sm"
                        variant="secondary"
                        onClick={() => {
                          setPointsTarget(u)
                          setPointsDelta('')
                          setPointsNote('')
                        }}
                      >
                        调账
                      </PillButton>
                      <PillButton size="sm" variant="amber" onClick={() => setResetTarget(u)}>
                        重置密码
                      </PillButton>
                      <PillButton
                        size="sm"
                        variant="secondary"
                        onClick={() => setAccountsTarget(u)}
                      >
                        <Smartphone className="size-3.5" />
                        托管账号{u.slot_used > 0 ? ` (${u.slot_used})` : ''}
                      </PillButton>
                    </div>
                  </Card>
                ))}
              </div>

              <PaginationBar
                page={page}
                size={size}
                total={usersQuery.data?.total ?? 0}
                onPageChange={setPage}
              />
            </>
          )}
        </div>
      )}

      {tab === 'accounts' && <AdminYybAccountsTab />}

      {tab === 'invites' && (
        <div className="flex flex-col gap-4">
          <div className="flex items-center justify-between gap-3">
            <MonoLabel>INVITE CODES ({invitesQuery.data?.total ?? 0})</MonoLabel>
            <PillButton size="sm" onClick={() => setInviteModalOpen(true)}>
              <Plus className="size-3.5" />
              新建邀请码
            </PillButton>
          </div>

          {invitesQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : invitesQuery.isError ? (
            <AdminErrorCard
              title="无法加载邀请码"
              message={extractApiError(invitesQuery.error)}
              onRetry={() => invitesQuery.refetch()}
            />
          ) : (invitesQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<Ticket className="size-5" />}
              code="EMPTY INVITES"
              title="暂无邀请码"
              description="创建单次、限次或永久邀请码以控制新用户注册。"
              action={
                <PillButton size="sm" onClick={() => setInviteModalOpen(true)}>
                  新建邀请码
                </PillButton>
              }
            />
          ) : (
            <>
              <Card className="hidden overflow-hidden p-0 md:block">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                        <th className="px-4 py-3 font-medium">邀请码</th>
                        <th className="px-4 py-3 font-medium">类型 / 状态</th>
                        <th className="px-4 py-3 font-medium">使用次数</th>
                        <th className="px-4 py-3 font-medium">过期时间</th>
                        <th className="px-4 py-3 font-medium">备注</th>
                        <th className="px-4 py-3 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {invitesQuery.data?.items.map((item) => (
                        <tr key={item.id}>
                          <td className="px-4 py-3 font-mono text-xs font-semibold text-ink">
                            {item.code}
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex gap-1.5">
                              <StatusBadge status={item.kind} />
                              <StatusBadge status={item.status} />
                            </div>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs tabular-nums text-ink-muted">
                            {item.used_count} / {item.max_uses === 0 ? '∞' : item.max_uses}
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                            {item.expires_at ? formatTimeShort(item.expires_at) : '永不过期'}
                          </td>
                          <td className="px-4 py-3 text-xs text-ink-muted">{item.note || '—'}</td>
                          <td className="px-4 py-3 text-right">
                            <PillButton
                              size="sm"
                              variant="danger"
                              disabled={deleteInviteMutation.isPending}
                              onClick={() => {
                                if (window.confirm(`确定删除邀请码 ${item.code}？`)) {
                                  deleteInviteMutation.mutate(item.id)
                                }
                              }}
                            >
                              <Trash2 className="size-3.5" />
                              删除
                            </PillButton>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {invitesQuery.data?.items.map((item) => (
                  <Card key={item.id} className="p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-sm font-semibold text-ink">{item.code}</span>
                      <div className="flex gap-1">
                        <StatusBadge status={item.kind} />
                        <StatusBadge status={item.status} />
                      </div>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-3 font-mono text-xs text-ink-muted">
                      <span>
                        已用 {item.used_count} / {item.max_uses === 0 ? '∞' : item.max_uses}
                      </span>
                      <span>
                        过期 {item.expires_at ? formatTimeShort(item.expires_at) : '永不'}
                      </span>
                    </div>
                    {item.note && <p className="mt-1.5 text-xs text-ink-muted">{item.note}</p>}
                    <div className="mt-3 flex justify-end">
                      <PillButton
                        size="sm"
                        variant="danger"
                        disabled={deleteInviteMutation.isPending}
                        onClick={() => {
                          if (window.confirm(`确定删除邀请码 ${item.code}？`)) {
                            deleteInviteMutation.mutate(item.id)
                          }
                        }}
                      >
                        删除
                      </PillButton>
                    </div>
                  </Card>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {tab === 'whitelist' && (
        <div className="flex flex-col gap-4">
          <div className="flex items-center justify-between gap-3">
            <MonoLabel>EMAIL WHITELIST ({whitelistQuery.data?.total ?? 0})</MonoLabel>
            <PillButton size="sm" onClick={() => setWhitelistModalOpen(true)}>
              <Plus className="size-3.5" />
              添加邮箱白名单
            </PillButton>
          </div>

          {whitelistQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : whitelistQuery.isError ? (
            <AdminErrorCard
              title="无法加载白名单"
              message={extractApiError(whitelistQuery.error)}
              onRetry={() => whitelistQuery.refetch()}
            />
          ) : (whitelistQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<Mail className="size-5" />}
              code="EMPTY WHITELIST"
              title="暂无邮箱白名单"
              description="白名单中的邮箱无需邀请码即可完成注册。"
              action={
                <PillButton size="sm" onClick={() => setWhitelistModalOpen(true)}>
                  添加邮箱白名单
                </PillButton>
              }
            />
          ) : (
            <>
              <Card className="hidden overflow-hidden p-0 md:block">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                        <th className="px-4 py-3 font-medium">邮箱</th>
                        <th className="px-4 py-3 font-medium">状态</th>
                        <th className="px-4 py-3 font-medium">使用时间</th>
                        <th className="px-4 py-3 font-medium">备注</th>
                        <th className="px-4 py-3 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {whitelistQuery.data?.items.map((item) => (
                        <tr key={item.id}>
                          <td className="px-4 py-3 font-mono text-xs font-medium text-ink">
                            {item.email}
                          </td>
                          <td className="px-4 py-3">
                            <StatusBadge
                              status={item.used ? 'used' : 'unused'}
                              label={item.used ? '已使用' : '未使用'}
                            />
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                            {item.used_at ? formatTimeShort(item.used_at) : '—'}
                          </td>
                          <td className="px-4 py-3 text-xs text-ink-muted">{item.note || '—'}</td>
                          <td className="px-4 py-3 text-right">
                            <PillButton
                              size="sm"
                              variant="danger"
                              disabled={deleteWhitelistMutation.isPending}
                              onClick={() => {
                                if (window.confirm(`确定删除白名单 ${item.email}？`)) {
                                  deleteWhitelistMutation.mutate(item.id)
                                }
                              }}
                            >
                              <Trash2 className="size-3.5" />
                              删除
                            </PillButton>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {whitelistQuery.data?.items.map((item) => (
                  <Card key={item.id} className="p-4">
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-mono text-xs font-semibold text-ink">
                        {item.email}
                      </span>
                      <StatusBadge
                        status={item.used ? 'used' : 'unused'}
                        label={item.used ? '已使用' : '未使用'}
                      />
                    </div>
                    {item.note && <p className="mt-1.5 text-xs text-ink-muted">{item.note}</p>}
                    <div className="mt-3 flex items-center justify-between">
                      <span className="font-mono text-[11px] text-ink-faint">
                        {item.used_at ? `使用于 ${formatTimeShort(item.used_at)}` : '待注册'}
                      </span>
                      <PillButton
                        size="sm"
                        variant="danger"
                        disabled={deleteWhitelistMutation.isPending}
                        onClick={() => {
                          if (window.confirm(`确定删除白名单 ${item.email}？`)) {
                            deleteWhitelistMutation.mutate(item.id)
                          }
                        }}
                      >
                        删除
                      </PillButton>
                    </div>
                  </Card>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {/* Edit User Modal */}
      <AdminModal
        open={editingUser !== null}
        onClose={() => setEditingUser(null)}
        eyebrow="EDIT USER"
        title={editingUser ? `编辑用户 · ${editingUser.email}` : '编辑用户'}
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setEditingUser(null)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={updateUserMutation.isPending}
              onClick={() => updateUserMutation.mutate()}
            >
              {updateUserMutation.isPending ? '保存中...' : '保存修改'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div>
            <FieldLabel label="昵称" required />
            <Input value={editNickname} onChange={(e) => setEditNickname(e.target.value)} />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel
                label="角色"
                hint={isSelfEditing ? '不可降级自身' : undefined}
              />
              <select
                className={ADMIN_SELECT_CLASS}
                value={editRole}
                disabled={isSelfEditing}
                onChange={(e) => setEditRole(e.target.value as 'user' | 'admin')}
              >
                <option value="user">普通用户</option>
                <option value="admin">管理员</option>
              </select>
            </div>
            <div>
              <FieldLabel
                label="状态"
                hint={isSelfEditing ? '不可封禁自身' : undefined}
              />
              <select
                className={ADMIN_SELECT_CLASS}
                value={editStatus}
                disabled={isSelfEditing}
                onChange={(e) => setEditStatus(e.target.value as 'normal' | 'banned')}
              >
                <option value="normal">正常</option>
                <option value="banned">已封禁</option>
              </select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="会员等级" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={editVipLevel}
                onChange={(e) => setEditVipLevel(Number(e.target.value))}
              >
                <option value={0}>MEMBER · 普通会员</option>
                <option value={1}>PRO · 黄金会员</option>
                <option value={2}>SUPREME · 至尊会员</option>
              </select>
            </div>
            <div>
              <FieldLabel label="基础+永久车位" hint="0 ~ 1000（不含 VIP 赠送）" />
              <Input
                type="number"
                min={0}
                max={1000}
                value={editSlotTotal}
                onChange={(e) => setEditSlotTotal(Math.max(0, Number(e.target.value) || 0))}
              />
            </div>
          </div>

          <div>
            <FieldLabel label="VIP 过期时间" hint="留空或勾选清空将置为 null" />
            <Input
              type="datetime-local"
              disabled={editClearVipExpire}
              value={editClearVipExpire ? '' : editVipExpireLocal}
              onChange={(e) => setEditVipExpireLocal(e.target.value)}
            />
            <label className="mt-2 inline-flex items-center gap-2 text-xs text-ink-muted cursor-pointer">
              <input
                type="checkbox"
                checked={editClearVipExpire}
                onChange={(e) => setEditClearVipExpire(e.target.checked)}
              />
              显式清空 VIP 过期时间 (`vip_expire = null`)
            </label>
          </div>

          <div>
            <FieldLabel label="管理员备注" />
            <textarea
              rows={2}
              className={ADMIN_TEXTAREA_CLASS}
              value={editRemark}
              onChange={(e) => setEditRemark(e.target.value)}
              placeholder="可选备注..."
            />
          </div>
        </div>
      </AdminModal>

      {/* Adjust Points Modal */}
      <AdminModal
        open={pointsTarget !== null}
        onClose={() => setPointsTarget(null)}
        eyebrow="ADJUST POINTS"
        title={pointsTarget ? `积分调账 · ${pointsTarget.email}` : '积分调账'}
        description={
          pointsTarget
            ? `当前余额：${formatPoints(pointsTarget.points_balance)} PTS (${pointsTarget.points_balance} 分)`
            : undefined
        }
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setPointsTarget(null)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={adjustPointsMutation.isPending || !deltaValid || !pointsNote.trim()}
              onClick={() => adjustPointsMutation.mutate()}
            >
              {adjustPointsMutation.isPending ? '提交中...' : '确认调账'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div>
            <FieldLabel label="调整分值 (分，100 分 = 1.00 PTS)" hint="正数增加 / 负数扣减" required />
            <Input
              type="number"
              step={1}
              value={pointsDelta}
              onChange={(e) => setPointsDelta(e.target.value)}
              placeholder="例如 500 (= +5.00 PTS) 或 -200 (= -2.00 PTS)"
            />
            {deltaValid && (
              <p className="mt-1 font-mono text-xs text-ink-muted">
                折合：{deltaNum > 0 ? '+' : ''}
                {formatPoints(deltaNum)} PTS
              </p>
            )}
          </div>
          <div>
            <FieldLabel label="调账原因 (必填)" required />
            <Input
              value={pointsNote}
              onChange={(e) => setPointsNote(e.target.value)}
              placeholder="例如：活动补偿 / 人工核销"
            />
          </div>
        </div>
      </AdminModal>

      {/* Reset Password Confirm Modal */}
      <AdminModal
        open={resetTarget !== null}
        onClose={() => setResetTarget(null)}
        eyebrow="RESET PASSWORD"
        title="重置用户密码"
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setResetTarget(null)}>
              取消
            </PillButton>
            <PillButton
              variant="danger"
              size="sm"
              disabled={resetPwdMutation.isPending}
              onClick={() => {
                if (resetTarget) resetPwdMutation.mutate(resetTarget)
              }}
            >
              {resetPwdMutation.isPending ? '重置中...' : '确认重置并吊销会话'}
            </PillButton>
          </>
        }
      >
        <p className="text-sm text-ink-muted">
          即将为用户 <span className="font-mono font-semibold text-ink">{resetTarget?.email}</span>{' '}
          生成一次性随机临时密码，并立即递增其 <span className="font-mono">token_version</span>{' '}
          使所有现有登录会话失效。
        </p>
      </AdminModal>

      {/* One-time temporary password display */}
      <CopyableSecretModal
        open={oneTimePwdModal.open}
        onClose={() => setOneTimePwdModal({ open: false, email: '', password: '' })}
        eyebrow="TEMPORARY PASSWORD"
        title={`临时密码已生成 · ${oneTimePwdModal.email}`}
        warning="此临时密码仅展示这一次，服务端不会保存明文，请立即复制发送给用户。"
        secretText={oneTimePwdModal.password}
      />

      {/* Create Invite Modal */}
      <AdminModal
        open={inviteModalOpen}
        onClose={() => setInviteModalOpen(false)}
        eyebrow="NEW INVITE"
        title="创建邀请码"
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setInviteModalOpen(false)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={createInviteMutation.isPending}
              onClick={() => createInviteMutation.mutate()}
            >
              {createInviteMutation.isPending ? '创建中...' : '生成邀请码'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div>
            <FieldLabel label="自定义邀请码" hint="留空则自动生成" />
            <Input
              value={inviteCode}
              onChange={(e) => setInviteCode(e.target.value)}
              placeholder="例如 TD2026VIP"
            />
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="类型" required />
              <select
                className={ADMIN_SELECT_CLASS}
                value={inviteKind}
                onChange={(e) =>
                  setInviteKind(e.target.value as 'single' | 'limited' | 'permanent')
                }
              >
                <option value="single">single (单次 1 人)</option>
                <option value="limited">limited (限次)</option>
                <option value="permanent">permanent (不限次数)</option>
              </select>
            </div>
            <div>
              <FieldLabel label="最大使用次数" />
              <Input
                type="number"
                min={inviteKind === 'limited' ? 1 : 0}
                disabled={inviteKind !== 'limited'}
                value={
                  inviteKind === 'single' ? '1' : inviteKind === 'permanent' ? '0' : inviteMaxUses
                }
                onChange={(e) => setInviteMaxUses(e.target.value)}
              />
            </div>
          </div>
          <div>
            <FieldLabel label="过期时间 (expires_at)" hint="留空表示永不过期" />
            <Input
              type="datetime-local"
              value={inviteExpiresLocal}
              onChange={(e) => setInviteExpiresLocal(e.target.value)}
            />
          </div>
          <div>
            <FieldLabel label="备注" />
            <Input
              value={inviteNote}
              onChange={(e) => setInviteNote(e.target.value)}
              placeholder="发放对象或用途说明"
            />
          </div>
        </div>
      </AdminModal>

      {/* Create Whitelist Modal */}
      <AdminModal
        open={whitelistModalOpen}
        onClose={() => setWhitelistModalOpen(false)}
        eyebrow="NEW WHITELIST"
        title="添加邮箱白名单"
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setWhitelistModalOpen(false)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={createWhitelistMutation.isPending}
              onClick={() => createWhitelistMutation.mutate()}
            >
              {createWhitelistMutation.isPending ? '添加中...' : '确认添加'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div>
            <FieldLabel label="邮箱地址" required />
            <Input
              type="email"
              value={whitelistEmail}
              onChange={(e) => setWhitelistEmail(e.target.value)}
              placeholder="friend@example.com"
            />
          </div>
          <div>
            <FieldLabel label="备注" />
            <Input
              value={whitelistNote}
              onChange={(e) => setWhitelistNote(e.target.value)}
              placeholder="可选说明"
            />
          </div>
        </div>
      </AdminModal>

      <AdminUserAccountsModal
        open={Boolean(accountsTarget)}
        user={accountsTarget}
        onClose={() => setAccountsTarget(null)}
      />
    </>
  )
}

function UsersIconFallback() {
  return <Shield className="size-5" />
}
