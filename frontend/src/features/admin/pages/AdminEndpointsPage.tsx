import { useState } from 'react'
import type { EndpointOut } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  AlertTriangle,
  Edit3,
  Link2,
  Plus,
  ShieldAlert,
  Trash2,
} from 'lucide-react'
import {
  adminCheckEndpoint,
  adminCreateEndpoint,
  adminDeleteEndpoint,
  adminListEndpoints,
  adminPatchEndpoint,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl, type SegmentedOption } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  ADMIN_SELECT_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  AdminNoticeBanner,
  FieldLabel,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'

type KindFilter = 'all' | 'qinglong' | 'yyb'
type SecretFieldKey =
  | 'client_id'
  | 'client_secret'
  | 'username'
  | 'password'
  | 'integration_token'

const KIND_FILTER_OPTIONS: ReadonlyArray<SegmentedOption<KindFilter>> = [
  { value: 'all', label: '全部节点' },
  { value: 'qinglong', label: 'QingLong' },
  { value: 'yyb', label: 'YYB' },
]

const SECRET_FIELDS: ReadonlyArray<{
  key: SecretFieldKey
  label: string
  hasKey: keyof EndpointOut
  maskKey: keyof EndpointOut
  forKinds: ReadonlyArray<'qinglong' | 'yyb'>
  type?: string
}> = [
  {
    key: 'client_id',
    label: 'Client ID',
    hasKey: 'has_client_id',
    maskKey: 'client_id_mask',
    forKinds: ['qinglong'],
  },
  {
    key: 'client_secret',
    label: 'Client Secret',
    hasKey: 'has_client_secret',
    maskKey: 'client_secret_mask',
    forKinds: ['qinglong'],
    type: 'password',
  },
  {
    key: 'username',
    label: 'Username (Web 登录回退)',
    hasKey: 'has_username',
    maskKey: 'username_mask',
    forKinds: ['qinglong', 'yyb'],
  },
  {
    key: 'password',
    label: 'Password (Web 登录回退)',
    hasKey: 'has_password',
    maskKey: 'password_mask',
    forKinds: ['qinglong', 'yyb'],
    type: 'password',
  },
  {
    key: 'integration_token',
    label: 'Integration Token',
    hasKey: 'has_integration_token',
    maskKey: 'integration_token_mask',
    forKinds: ['yyb'],
    type: 'password',
  },
]

function hasKeyMismatch(ep: EndpointOut): boolean {
  return (
    ep.status === 'degraded' ||
    ep.client_id_mask === '[KEY_MISMATCH]' ||
    ep.client_secret_mask === '[KEY_MISMATCH]' ||
    ep.username_mask === '[KEY_MISMATCH]' ||
    ep.password_mask === '[KEY_MISMATCH]' ||
    ep.integration_token_mask === '[KEY_MISMATCH]'
  )
}

export function AdminEndpointsPage() {
  return (
    <AdminLayout
      title="服务节点"
      description="配置 QingLong 与 YYB 上游节点、掩码凭据与显式 clear_fields 清空、SSRF 安全校验及实时测连。"
    >
      <AdminEndpointsContent />
    </AdminLayout>
  )
}

function AdminEndpointsContent() {
  const qc = useQueryClient()
  const { push } = useToast()
  const [kindFilter, setKindFilter] = useState<KindFilter>('all')
  const [checkingId, setCheckingId] = useState<number | null>(null)

  // Modal state
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<EndpointOut | null>(null)
  const [kind, setKind] = useState<'qinglong' | 'yyb'>('qinglong')
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [secretInputs, setSecretInputs] = useState<Record<SecretFieldKey, string>>({
    client_id: '',
    client_secret: '',
    username: '',
    password: '',
    integration_token: '',
  })
  const [clearFields, setClearFields] = useState<Record<SecretFieldKey, boolean>>({
    client_id: false,
    client_secret: false,
    username: false,
    password: false,
    integration_token: false,
  })
  const [modalError, setModalError] = useState<string | null>(null)

  const endpointsQuery = useQuery({
    queryKey: ['admin-endpoints', kindFilter],
    queryFn: async () =>
      unwrapOrThrow(
        await adminListEndpoints({
          query: kindFilter === 'all' ? undefined : { kind: kindFilter },
        }),
      ),
  })

  const openCreate = () => {
    setEditing(null)
    setKind('qinglong')
    setName('')
    setBaseUrl('')
    setEnabled(true)
    setSecretInputs({
      client_id: '',
      client_secret: '',
      username: '',
      password: '',
      integration_token: '',
    })
    setClearFields({
      client_id: false,
      client_secret: false,
      username: false,
      password: false,
      integration_token: false,
    })
    setModalError(null)
    setModalOpen(true)
  }

  const openEdit = (ep: EndpointOut) => {
    setEditing(ep)
    setKind(ep.kind)
    setName(ep.name)
    setBaseUrl(ep.base_url)
    setEnabled(ep.enabled)
    setSecretInputs({
      client_id: '',
      client_secret: '',
      username: '',
      password: '',
      integration_token: '',
    })
    setClearFields({
      client_id: false,
      client_secret: false,
      username: false,
      password: false,
      integration_token: false,
    })
    setModalError(null)
    setModalOpen(true)
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      setModalError(null)
      const trimmedName = name.trim()
      const trimmedUrl = baseUrl.trim()
      if (!trimmedName || !trimmedUrl) {
        throw new Error('请填写节点名称与 Base URL')
      }

      if (editing) {
        const selectedClearFields = (Object.keys(clearFields) as SecretFieldKey[]).filter(
          (k) => clearFields[k],
        )
        const patchBody: {
          name?: string | null
          base_url?: string | null
          enabled?: boolean | null
          client_id?: string | null
          client_secret?: string | null
          username?: string | null
          password?: string | null
          integration_token?: string | null
          clear_fields?: Array<string>
        } = {
          name: trimmedName,
          base_url: trimmedUrl,
          enabled,
        }

        for (const f of SECRET_FIELDS) {
          if (clearFields[f.key]) continue
          const val = secretInputs[f.key].trim()
          if (val !== '') {
            patchBody[f.key] = val
          }
        }
        if (selectedClearFields.length > 0) {
          patchBody.clear_fields = selectedClearFields
        }

        return unwrapOrThrow(
          await adminPatchEndpoint({
            path: { endpoint_id: editing.id },
            body: patchBody,
          }),
        )
      }

      return unwrapOrThrow(
        await adminCreateEndpoint({
          body: {
            kind,
            name: trimmedName,
            base_url: trimmedUrl,
            enabled,
            client_id: secretInputs.client_id.trim() || undefined,
            client_secret: secretInputs.client_secret.trim() || undefined,
            username: secretInputs.username.trim() || undefined,
            password: secretInputs.password.trim() || undefined,
            integration_token: secretInputs.integration_token.trim() || undefined,
          },
        }),
      )
    },
    onSuccess: (ep) => {
      push(`节点 ${ep.name} 已保存`, 'sage')
      setModalOpen(false)
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
    onError: (err: unknown) => {
      const msg = extractApiError(err)
      setModalError(msg)
      push(msg, 'rose')
    },
  })

  const checkMutation = useMutation({
    mutationFn: async (epId: number) => {
      setCheckingId(epId)
      return unwrapOrThrow(await adminCheckEndpoint({ path: { endpoint_id: epId } }))
    },
    onSuccess: (res) => {
      setCheckingId(null)
      const latencyText =
        res.latency_ms !== null && res.latency_ms !== undefined ? ` (${res.latency_ms} ms)` : ''
      push(`${res.message}${latencyText}`, res.ok ? 'sage' : 'amber')
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
    onError: (err: unknown) => {
      setCheckingId(null)
      push(extractApiError(err), 'rose')
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
  })

  const toggleEnabledMutation = useMutation({
    mutationFn: async (ep: EndpointOut) =>
      unwrapOrThrow(
        await adminPatchEndpoint({
          path: { endpoint_id: ep.id },
          body: { enabled: !ep.enabled },
        }),
      ),
    onSuccess: (ep) => {
      push(`节点 ${ep.name} 已${ep.enabled ? '启用' : '停用'}`, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const deleteMutation = useMutation({
    mutationFn: async (epId: number) =>
      unwrapOrThrow(await adminDeleteEndpoint({ path: { endpoint_id: epId } })),
    onSuccess: () => {
      push('服务节点已删除', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const endpoints = endpointsQuery.data?.items ?? []
  const degradedCount = endpoints.filter(hasKeyMismatch).length
  const enabledCount = endpoints.filter((e) => e.enabled).length
  const allStandby =
    kindFilter === 'all' &&
    (endpoints.length === 0 ||
      (enabledCount > 0 && endpoints.filter((e) => e.enabled).every((e) => e.status === 'standby')))

  return (
    <>
      <AdminHeaderActions>
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl
            options={KIND_FILTER_OPTIONS}
            value={kindFilter}
            onChange={setKindFilter}
          />
          <PillButton size="sm" onClick={openCreate}>
            <Plus className="size-3.5" />
            添加节点
          </PillButton>
        </div>
      </AdminHeaderActions>
      {endpointsQuery.isLoading ? (
        <AdminListSkeleton rows={3} />
      ) : endpointsQuery.isError ? (
        <AdminErrorCard
          title="无法加载服务节点"
          message={extractApiError(endpointsQuery.error)}
          onRetry={() => endpointsQuery.refetch()}
        />
      ) : (
        <div className="flex flex-col gap-4">
          {degradedCount > 0 && (
            <AdminNoticeBanner
              tone="rose"
              code="DEGRADED · [KEY_MISMATCH]"
              title={`${degradedCount} 个节点处于 DEGRADED 状态`}
              description="若凭据掩码显示 [KEY_MISMATCH]，说明运行密钥变化导致无法解密原有 Fernet 密文。请点击「编辑」重新录入凭据，保存后状态将自动重置为 STANDBY 并可测连。"
            />
          )}

          {allStandby && (
            <AdminNoticeBanner
              tone="amber"
              code="STANDBY"
              title="外部节点处于 STANDBY 待命模式"
              description="节点尚未激活前，不阻塞任何本地签到、积分、卡密与兑换流程；配置凭据并点击「测连」即可激活为 ACTIVE。"
            />
          )}

          {endpoints.length === 0 ? (
            <EmptyState
              icon={<Link2 className="size-5" />}
              code="EMPTY ENDPOINTS"
              title="暂无服务节点"
              description="添加 QingLong 或 YYB 节点 URL 与凭据；系统支持内网地址（标记 LAN）并自动拦截云元数据 SSRF。"
              action={
                <PillButton size="sm" onClick={openCreate}>
                  添加节点
                </PillButton>
              }
            />
          ) : (
            <div className="grid gap-4 xl:grid-cols-2">
              {endpoints.map((ep) => {
                const mismatched = hasKeyMismatch(ep)
                const relevantSecrets = SECRET_FIELDS.filter((f) => f.forKinds.includes(ep.kind))
                return (
                  <Card key={ep.id} className="flex flex-col justify-between gap-4">
                    <div>
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono text-xs text-ink-faint">#{ep.id}</span>
                            <h3 className="text-base font-semibold text-ink">{ep.name}</h3>
                            <Badge tone="violet">{ep.kind}</Badge>
                            {ep.lan_warning && <Badge tone="amber">LAN</Badge>}
                          </div>
                          <div className="mt-1 break-all font-mono text-xs text-ink-muted">
                            {ep.base_url}
                          </div>
                        </div>
                        <StatusBadge status={ep.status} />
                      </div>

                      {mismatched && (
                        <div className="mt-3 flex items-start gap-2 rounded-2xl border border-rose/25 bg-rose-soft/70 px-3.5 py-2.5 text-xs text-ink">
                          <ShieldAlert className="mt-0.5 size-4 shrink-0 text-rose" />
                          <div>
                            <span className="font-mono font-semibold text-rose">
                              [KEY_MISMATCH] / DEGRADED
                            </span>
                            <div className="mt-0.5 text-ink-muted">
                              {ep.last_message || '密钥变更或连通性异常，请重新录入凭据后测连。'}
                            </div>
                          </div>
                        </div>
                      )}

                      <div className="mt-3 grid gap-2 rounded-2xl bg-bg/75 p-3 sm:grid-cols-2">
                        {relevantSecrets.map((f) => {
                          const hasVal = Boolean(ep[f.hasKey])
                          const maskVal = String(ep[f.maskKey] ?? '')
                          const isMismatchMask = maskVal === '[KEY_MISMATCH]'
                          return (
                            <div key={f.key} className="min-w-0">
                              <MonoLabel className="text-[10px] text-ink-faint">
                                {f.key}
                              </MonoLabel>
                              <div
                                className={`mt-0.5 truncate font-mono text-xs ${
                                  isMismatchMask
                                    ? 'font-semibold text-rose'
                                    : hasVal
                                      ? 'text-ink'
                                      : 'text-ink-faint'
                                }`}
                              >
                                {hasVal ? maskVal : '未配置'}
                              </div>
                            </div>
                          )
                        })}
                      </div>

                      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-ink-faint">
                        <span>最近测连：{ep.last_check ? formatTimeShort(ep.last_check) : '尚未测连'}</span>
                        <span className="truncate">{ep.last_message || '—'}</span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line pt-3">
                      <PillButton
                        size="sm"
                        variant="sage"
                        disabled={checkingId === ep.id}
                        onClick={() => checkMutation.mutate(ep.id)}
                      >
                        <Activity className="size-3.5" />
                        {checkingId === ep.id ? '测连中...' : '测连'}
                      </PillButton>
                      <PillButton size="sm" variant="secondary" onClick={() => openEdit(ep)}>
                        <Edit3 className="size-3.5" />
                        编辑
                      </PillButton>
                      <PillButton
                        size="sm"
                        variant="secondary"
                        disabled={toggleEnabledMutation.isPending}
                        onClick={() => toggleEnabledMutation.mutate(ep)}
                      >
                        {ep.enabled ? '停用' : '启用'}
                      </PillButton>
                      <PillButton
                        size="sm"
                        variant="danger"
                        disabled={deleteMutation.isPending}
                        onClick={() => {
                          if (
                            window.confirm(
                              `确定删除节点 ${ep.name}？关联的绑定账号也会被安全清理。`,
                            )
                          ) {
                            deleteMutation.mutate(ep.id)
                          }
                        }}
                      >
                        <Trash2 className="size-3.5" />
                        删除
                      </PillButton>
                    </div>
                  </Card>
                )
              })}
            </div>
          )}
        </div>
      )}

      {/* Create / Edit Endpoint Modal */}
      <AdminModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        eyebrow={editing ? 'EDIT ENDPOINT' : 'NEW ENDPOINT'}
        title={editing ? `编辑节点 · ${editing.name}` : '添加服务节点'}
        description={
          editing
            ? '凭据输入框留空将保留原加密值；仅勾选「清空」的字段会被加入 clear_fields 并擦除。'
            : '系统会自动校验 URL 并拦截云元数据 / 链路本地 SSRF 地址；RFC1918 内网地址将标记 LAN。'
        }
        maxWidthClass="max-w-xl"
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setModalOpen(false)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={saveMutation.isPending}
              onClick={() => saveMutation.mutate()}
            >
              {saveMutation.isPending ? '保存中...' : '保存节点'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          {modalError && (
            <div className="flex items-start gap-2 rounded-2xl border border-rose/25 bg-rose-soft p-3 text-xs text-rose">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 break-words font-medium">{modalError}</div>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="节点类型 (kind)" required />
              <select
                className={ADMIN_SELECT_CLASS}
                value={kind}
                disabled={editing !== null}
                onChange={(e) => setKind(e.target.value as 'qinglong' | 'yyb')}
              >
                <option value="qinglong">qinglong</option>
                <option value="yyb">yyb</option>
              </select>
            </div>
            <div>
              <FieldLabel label="节点名称" required />
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如 主力青龙面板"
              />
            </div>
          </div>

          <div>
            <FieldLabel label="服务地址 (base_url)" hint="http:// 或 https://" required />
            <Input
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="例如 http://192.168.1.10:5700 或 https://ql.example.com"
            />
          </div>

          <label className="inline-flex items-center gap-2 text-xs font-medium text-ink cursor-pointer">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
            />
            启用该节点 (enabled)
          </label>

          <div className="border-t border-line pt-3">
            <MonoLabel className="mb-2.5 block text-ink-muted">
              CREDENTIALS ({kind.toUpperCase()})
            </MonoLabel>
            <div className="flex flex-col gap-3">
              {SECRET_FIELDS.filter((f) => f.forKinds.includes(kind)).map((f) => {
                const isClearing = clearFields[f.key]
                const existingHas = editing ? Boolean(editing[f.hasKey]) : false
                const existingMask = editing ? String(editing[f.maskKey] ?? '') : ''
                return (
                  <div key={f.key} className="rounded-2xl border border-line bg-bg/50 p-3">
                    <div className="mb-1.5 flex items-center justify-between gap-2">
                      <span className="text-xs font-medium text-ink">{f.label}</span>
                      {editing && (
                        <label className="inline-flex items-center gap-1.5 text-[11px] text-rose cursor-pointer">
                          <input
                            type="checkbox"
                            checked={isClearing}
                            onChange={(e) => {
                              const checked = e.target.checked
                              setClearFields((prev) => ({ ...prev, [f.key]: checked }))
                              if (checked) {
                                setSecretInputs((prev) => ({ ...prev, [f.key]: '' }))
                              }
                            }}
                          />
                          清空 ({f.key})
                        </label>
                      )}
                    </div>
                    <Input
                      type={f.type ?? 'text'}
                      disabled={isClearing}
                      value={isClearing ? '' : secretInputs[f.key]}
                      onChange={(e) => {
                        const nextVal = e.target.value
                        setSecretInputs((prev) => ({ ...prev, [f.key]: nextVal }))
                      }}
                      placeholder={
                        isClearing
                          ? '保存后将清空该凭据'
                          : editing
                            ? existingHas
                              ? `已配置 (${existingMask}) — 留空保持不变`
                              : '留空不配置'
                            : '可选录入...'
                      }
                    />
                  </div>
                )
              })}
            </div>
          </div>
        </div>
      </AdminModal>
    </>
  )
}
