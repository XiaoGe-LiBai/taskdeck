import { useMemo, useState } from 'react'
import type { EndpointCheckResponse, EndpointOut } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Edit3,
  Link2,
  Plus,
  ShieldAlert,
  Star,
  Trash2,
} from 'lucide-react'
import {
  adminCheckAllEndpoints,
  adminCheckEndpoint,
  adminCreateEndpoint,
  adminDeleteEndpoint,
  adminListEndpoints,
  adminPatchEndpoint,
} from '@/lib/api/sdk.gen'
import { Step, Stepper } from '@/components/animations/Stepper'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl, type SegmentedOption } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import { maskIdentifier, useAdminPrefs } from '@/features/admin/lib/adminPrefs'
import {
  ADMIN_SELECT_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  AdminNoticeBanner,
  FieldLabel,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'

type KindFilter = 'all' | 'qinglong' | 'daidai' | 'yyb'
type EndpointKind = 'qinglong' | 'daidai' | 'yyb'
type ScanChannel = 'pcmgr' | 'yyb' | 'gameassist'
type SecretFieldKey =
  | 'client_id'
  | 'client_secret'
  | 'username'
  | 'password'
  | 'integration_token'

const KIND_FILTER_OPTIONS: ReadonlyArray<SegmentedOption<KindFilter>> = [
  { value: 'all', label: '全部节点' },
  { value: 'qinglong', label: '青龙面板' },
  { value: 'daidai', label: '呆呆面板' },
  { value: 'yyb', label: 'YYB 应用宝' },
]

const SCAN_CHANNEL_LABEL: Record<string, string> = {
  pcmgr: 'PCMgr（电脑管家）',
  yyb: 'YYB（应用宝）',
  appstore: 'YYB（应用宝）',
  gameassist: 'GameAssist（游戏助手）',
}

function formatShanghaiTime(iso?: string | null): string {
  if (!iso) return '尚未测连'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const formatted = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(date)
  return `${formatted} (Asia/Shanghai)`
}

function detectUrlWarning(rawUrl: string): { level: 'lan' | 'metadata'; text: string } | null {
  const trimmed = rawUrl.trim()
  if (!trimmed) return null
  try {
    const parsed = new URL(trimmed)
    const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '')
    if (
      host === '169.254.169.254' ||
      host === 'metadata.google.internal' ||
      host === 'metadata' ||
      host.startsWith('169.254.')
    ) {
      return {
        level: 'metadata',
        text: '检测到云元数据 / 链路本地地址，保存时将被安全策略硬拦截。',
      }
    }
    const ipv4 = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/)
    if (ipv4) {
      const a = Number(ipv4[1])
      const b = Number(ipv4[2])
      if (
        a === 10 ||
        a === 127 ||
        (a === 172 && b >= 16 && b <= 31) ||
        (a === 192 && b === 168)
      ) {
        return {
          level: 'lan',
          text: '检测到内网（LAN）地址，保存后将标记为 LAN，请确认服务端可访问该地址。',
        }
      }
    } else if (host === 'localhost' || host.endsWith('.local')) {
      return {
        level: 'lan',
        text: '检测到本地 / 内网主机名，保存后将标记为 LAN，请确认容器网络可达。',
      }
    }
  } catch {
    return null
  }
  return null
}

interface SecretFieldSpec {
  key: SecretFieldKey
  label: string
  hintByKind: Partial<Record<EndpointKind, string>>
  hasKey: keyof EndpointOut
  maskKey: keyof EndpointOut
  forKinds: ReadonlyArray<EndpointKind>
  type?: string
}

const SECRET_FIELDS: ReadonlyArray<SecretFieldSpec> = [
  {
    key: 'client_id',
    label: 'Client ID / App Key（主鉴权）',
    hintByKind: {
      qinglong: '青龙面板 → 系统设置 → 应用设置 中获取',
      daidai: '呆呆面板 → 开放 API → 创建应用 获取 App Key',
    },
    hasKey: 'has_client_id',
    maskKey: 'client_id_mask',
    forKinds: ['qinglong', 'daidai'],
  },
  {
    key: 'client_secret',
    label: 'Client Secret / App Secret（主鉴权）',
    hintByKind: {
      qinglong: '与 Client ID 配对，用于 OpenAPI 通信',
      daidai: '与 App Key 配对，调用 /api/open-api/token 换取 Token',
    },
    hasKey: 'has_client_secret',
    maskKey: 'client_secret_mask',
    forKinds: ['qinglong', 'daidai'],
    type: 'password',
  },
  {
    key: 'integration_token',
    label: 'Integration Token（主鉴权 · 优先）',
    hintByKind: {
      yyb: 'Bearer 鉴权优先使用；不可用或 401/503 时自动回退到下方账号密码登录',
      daidai: '可选静态平台令牌 / Bearer Token；填写后优先直接使用',
    },
    hasKey: 'has_integration_token',
    maskKey: 'integration_token_mask',
    forKinds: ['yyb', 'daidai'],
    type: 'password',
  },
  {
    key: 'username',
    label: 'Username（可选 Web 登录回退）',
    hintByKind: {
      qinglong: '可选 Web 登录回退 · 青龙面板登录用户名',
      daidai: '可选 Web 登录回退 · 呆呆面板管理员用户名（POST /api/auth/login）',
      yyb: '备用鉴权 · Integration Token 不可用时自动 Cookie 登录',
    },
    hasKey: 'has_username',
    maskKey: 'username_mask',
    forKinds: ['qinglong', 'daidai', 'yyb'],
  },
  {
    key: 'password',
    label: 'Password（可选 Web 登录回退）',
    hintByKind: {
      qinglong: '可选 Web 登录回退 · 青龙面板登录密码',
      daidai: '可选 Web 登录回退 · 呆呆面板管理员密码',
      yyb: '备用鉴权 · 与 Username 配对使用',
    },
    hasKey: 'has_password',
    maskKey: 'password_mask',
    forKinds: ['qinglong', 'daidai', 'yyb'],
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
      description="配置青龙与 YYB 上游节点，凭据加密保存，支持测连与启停。"
    >
      <AdminEndpointsContent />
    </AdminLayout>
  )
}

function AdminEndpointsContent() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { push } = useToast()
  const { maskSensitive } = useAdminPrefs()
  const [kindFilter, setKindFilter] = useState<KindFilter>('all')
  const [checkingId, setCheckingId] = useState<number | null>(null)
  const [checkMetaById, setCheckMetaById] = useState<Record<number, EndpointCheckResponse>>({})

  // Modal state
  const [modalOpen, setModalOpen] = useState(false)
  const [modalStep, setModalStep] = useState(0)
  const [editing, setEditing] = useState<EndpointOut | null>(null)
  const [kind, setKind] = useState<EndpointKind>('qinglong')
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [defaultScanChannel, setDefaultScanChannel] = useState<ScanChannel>('pcmgr')
  const [note, setNote] = useState('')
  const [sortOrder, setSortOrder] = useState('0')
  const [isDefault, setIsDefault] = useState(false)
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
  const [modalCheckResult, setModalCheckResult] = useState<EndpointCheckResponse | null>(null)

  const urlWarning = useMemo(() => detectUrlWarning(baseUrl), [baseUrl])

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
    setModalStep(0)
    setKind('qinglong')
    setName('')
    setBaseUrl('')
    setEnabled(true)
    setDefaultScanChannel('pcmgr')
    setNote('')
    setSortOrder('0')
    setIsDefault(false)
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
    setModalCheckResult(null)
    setModalOpen(true)
  }

  const openEdit = (ep: EndpointOut) => {
    setEditing(ep)
    setModalStep(0)
    setKind(ep.kind)
    setName(ep.name)
    setBaseUrl(ep.base_url)
    setEnabled(ep.enabled)
    const ch = ep.default_scan_channel
    setDefaultScanChannel(
      ch === 'yyb' || ch === 'gameassist' || ch === 'pcmgr' ? ch : 'pcmgr',
    )
    setNote(ep.note || '')
    setSortOrder(String(ep.sort_order ?? 0))
    setIsDefault(Boolean(ep.is_default))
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
    setModalCheckResult(null)
    setModalOpen(true)
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      setModalError(null)
      const trimmedName = name.trim()
      const trimmedUrl = baseUrl.trim()
      if (!trimmedName || !trimmedUrl) {
        throw new Error('请填写节点名称与服务地址')
      }
      const parsedOrder = Number(sortOrder) || 0

      if (editing) {
        const selectedClearFields = (Object.keys(clearFields) as SecretFieldKey[]).filter(
          (k) => clearFields[k],
        )
        const patchBody: {
          name?: string | null
          base_url?: string | null
          enabled?: boolean | null
          default_scan_channel?: ScanChannel | null
          note?: string | null
          sort_order?: number | null
          is_default?: boolean | null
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
          default_scan_channel: editing.kind === 'yyb' ? defaultScanChannel : undefined,
          note: note.trim(),
          sort_order: parsedOrder,
          is_default: isDefault,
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
            default_scan_channel: kind === 'yyb' ? defaultScanChannel : 'pcmgr',
            note: note.trim(),
            sort_order: parsedOrder,
            is_default: isDefault,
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
      setCheckMetaById((prev) => ({ ...prev, [res.endpoint.id]: res }))
      if (editing && editing.id === res.endpoint.id) {
        setModalCheckResult(res)
        setEditing(res.endpoint)
      }
      const latencyText =
        res.latency_ms !== null && res.latency_ms !== undefined ? ` (${res.latency_ms} ms)` : ''
      push(`${res.message}${latencyText}`, res.ok ? 'sage' : 'amber')
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
    onError: (err: unknown) => {
      setCheckingId(null)
      const msg = extractApiError(err)
      if (modalOpen) {
        setModalError(msg)
      }
      push(msg, 'rose')
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
  })

  const checkAllMutation = useMutation({
    mutationFn: async () => unwrapOrThrow(await adminCheckAllEndpoints()),
    onSuccess: (res) => {
      const r = res as { checked?: number; ok_count?: number; failed_count?: number }
      const checked = r.checked ?? 0
      const ok = r.ok_count ?? 0
      const failed = r.failed_count ?? 0
      push(
        `批量巡检完成：共 ${checked} 个启用节点，正常 ${ok} 个${failed > 0 ? `，异常 ${failed} 个` : ''}`,
        failed > 0 ? 'amber' : 'sage',
      )
      void qc.invalidateQueries({ queryKey: ['admin-endpoints'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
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

  const handleDeleteClick = (ep: EndpointOut) => {
    const pCount = ep.project_ref_count ?? 0
    const aCount = ep.bound_account_count ?? 0
    if (pCount > 0 || aCount > 0) {
      const parts: string[] = []
      if (pCount > 0) parts.push(`${pCount} 个活动`)
      if (aCount > 0) parts.push(`${aCount} 个绑定账号`)
      push(`节点「${ep.name}」仍被 ${parts.join('、')} 引用，禁止删除，请改为「停用」`, 'amber')
      return
    }
    if (window.confirm(`确定删除节点「${ep.name}」？此操作不可撤销。`)) {
      deleteMutation.mutate(ep.id)
    }
  }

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
          <PillButton
            size="sm"
            variant="secondary"
            disabled={checkAllMutation.isPending || enabledCount === 0}
            onClick={() => checkAllMutation.mutate()}
          >
            <Activity className="size-3.5" />
            {checkAllMutation.isPending ? '巡检中...' : '一键巡检'}
          </PillButton>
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
              code="DEGRADED"
              title={`${degradedCount} 个节点处于 DEGRADED 状态`}
              description="若凭据显示密钥不匹配，请点击「编辑」重新录入凭据，保存后即可重新测连；不会影响本地签到与积分流程。"
            />
          )}

          {allStandby && (
            <AdminNoticeBanner
              tone="amber"
              code="STANDBY"
              title="外部节点处于待命模式"
              description="节点尚未激活前不影响本地签到、积分、卡密与兑换；配置凭据并点击「测连」即可激活。"
            />
          )}

          {endpoints.length === 0 ? (
            <EmptyState
              icon={<Link2 className="size-5" />}
              code="EMPTY ENDPOINTS"
              title="暂无服务节点"
              description="添加青龙或 YYB 节点地址与凭据；支持内网地址并自动拦截危险地址。"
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
                const checkMeta = checkMetaById[ep.id]
                const latencyMs = checkMeta?.latency_ms
                const scanSupported = checkMeta?.scan_settings_supported ?? ep.scan_settings_supported
                const activeScanChannel =
                  checkMeta?.active_scan_channel ?? ep.active_scan_channel
                const pCount = ep.project_ref_count ?? 0
                const aCount = ep.bound_account_count ?? 0
                const jCount = ep.runtime_job_count ?? 0

                return (
                  <Card key={ep.id} className="flex flex-col justify-between gap-4">
                    <div>
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono text-xs text-ink-faint">#{ep.id}</span>
                            <h3 className="text-base font-semibold text-ink">{ep.name}</h3>
                            {ep.is_default && (
                              <Badge tone="sage">
                                <Star className="mr-1 size-3 fill-sage" />
                                默认
                              </Badge>
                            )}
                            <Badge tone="violet">
                              {ep.kind === 'qinglong' ? '青龙' : ep.kind === 'daidai' ? '呆呆' : 'YYB'}
                            </Badge>
                            {ep.lan_warning && <Badge tone="amber">LAN</Badge>}
                            {ep.sort_order !== 0 && (
                              <span className="font-mono text-[10px] text-ink-faint">
                                排序 {ep.sort_order}
                              </span>
                            )}
                          </div>
                          <div className="mt-1 break-all font-mono text-xs text-ink-muted">
                            {maskSensitive ? maskIdentifier(ep.base_url, true) : ep.base_url}
                          </div>
                          {ep.note && (
                            <p className="mt-1 text-xs text-ink-muted">备注：{ep.note}</p>
                          )}
                        </div>
                        <StatusBadge status={ep.status} />
                      </div>

                      {mismatched && (
                        <div className="mt-3 flex items-start gap-2 rounded-2xl border border-rose/25 bg-rose-soft/70 px-3.5 py-2.5 text-xs text-ink">
                          <ShieldAlert className="mt-0.5 size-4 shrink-0 text-rose" />
                          <div>
                            <span className="font-mono font-semibold text-rose">DEGRADED</span>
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

                      {ep.kind === 'yyb' && (
                        <div className="mt-2.5 flex flex-wrap items-center gap-2 text-xs">
                          <Badge tone="neutral">
                            默认渠道：{ep.default_scan_channel || 'pcmgr'}
                          </Badge>
                          {scanSupported === true && activeScanChannel ? (
                            <Badge tone="sage">
                              系统级 /api/scan-settings：{activeScanChannel}
                            </Badge>
                          ) : scanSupported === false ? (
                            <Badge tone="neutral">容器默认渠道（未启用在线切换）</Badge>
                          ) : null}
                        </div>
                      )}

                      <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px]">
                        <button
                          type="button"
                          onClick={() => navigate({ to: '/admin/activities' })}
                          className="rounded-full border border-line bg-bg/70 px-2.5 py-1 font-mono text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
                        >
                          关联活动 {pCount}
                        </button>
                        <button
                          type="button"
                          onClick={() => navigate({ to: '/admin/users' })}
                          className="rounded-full border border-line bg-bg/70 px-2.5 py-1 font-mono text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
                        >
                          绑定账号 {aCount}
                        </button>
                        <button
                          type="button"
                          onClick={() => navigate({ to: '/admin/runtime' })}
                          className="rounded-full border border-line bg-bg/70 px-2.5 py-1 font-mono text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
                        >
                          调度任务 {jCount}
                        </button>
                      </div>

                      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-ink-faint">
                        <span>
                          最近测连：{formatShanghaiTime(ep.last_check)}
                          {latencyMs !== null && latencyMs !== undefined ? ` · ${latencyMs} ms` : ''}
                        </span>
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
                        onClick={() => handleDeleteClick(ep)}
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

      {/* Create / Edit Endpoint Modal (3-step Stepper) */}
      <AdminModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        eyebrow={editing ? 'EDIT ENDPOINT' : 'NEW ENDPOINT'}
        title={editing ? `编辑节点 · ${editing.name}` : '添加服务节点'}
        description={
          modalStep === 0
            ? '配置节点类型、服务地址与基础开关。'
            : modalStep === 1
              ? '输入框留空保留原凭据；勾选右侧「清空」并保存可擦除已存凭据。'
              : '测试连通性并保存节点。'
        }
        maxWidthClass="max-w-[720px]"
        footer={
          <div className="flex w-full flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {modalStep > 0 && (
                <PillButton
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setModalError(null)
                    setModalStep((prev) => Math.max(0, prev - 1))
                  }}
                >
                  上一步
                </PillButton>
              )}
              {editing && modalStep === 2 && (
                <PillButton
                  variant="sage"
                  size="sm"
                  disabled={checkingId === editing.id}
                  onClick={() => checkMutation.mutate(editing.id)}
                >
                  <Activity className="size-3.5" />
                  {checkingId === editing.id ? '测连中...' : '测试连接'}
                </PillButton>
              )}
            </div>
            <div className="flex items-center gap-2">
              <PillButton variant="secondary" size="sm" onClick={() => setModalOpen(false)}>
                取消
              </PillButton>
              {modalStep < 2 ? (
                <PillButton
                  size="sm"
                  onClick={() => {
                    if (modalStep === 0) {
                      if (!name.trim() || !baseUrl.trim()) {
                        setModalError('请填写节点名称与服务地址')
                        return
                      }
                      if (urlWarning?.level === 'metadata') {
                        setModalError(urlWarning.text)
                        return
                      }
                    }
                    setModalError(null)
                    setModalStep((prev) => Math.min(2, prev + 1))
                  }}
                >
                  下一步
                </PillButton>
              ) : (
                <PillButton
                  size="sm"
                  disabled={saveMutation.isPending}
                  onClick={() => saveMutation.mutate()}
                >
                  {saveMutation.isPending ? '保存中...' : '完成保存'}
                </PillButton>
              )}
            </div>
          </div>
        }
      >
        <div className="flex flex-col gap-3">
          {modalError && (
            <div className="flex items-start gap-2 rounded-2xl border border-rose/25 bg-rose-soft p-3 text-xs text-rose">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 break-words font-medium">{modalError}</div>
            </div>
          )}

          <Stepper
            theme="light"
            frame={false}
            width="100%"
            radius={16}
            transition="slide"
            step={modalStep}
            onStepChange={(next) => {
              setModalError(null)
              setModalStep(next)
            }}
          >
            <Step title="类型与地址" description="基础连接信息">
              <div className="flex flex-col gap-3.5">
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <FieldLabel label="节点类型" hint={editing ? '编辑时不可修改' : undefined} required />
                    <select
                      className={ADMIN_SELECT_CLASS}
                      value={kind}
                      disabled={editing !== null}
                      onChange={(e) => setKind(e.target.value as EndpointKind)}
                    >
                      <option value="qinglong">青龙面板 (qinglong)</option>
                      <option value="daidai">呆呆面板 (daidai)</option>
                      <option value="yyb">应用宝节点 (yyb)</option>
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
                  <FieldLabel label="服务地址" hint="http:// 或 https://" required />
                  <Input
                    value={baseUrl}
                    onChange={(e) => setBaseUrl(e.target.value)}
                    placeholder="例如 http://192.168.1.10:5700 或 https://ql.example.com"
                  />
                  {urlWarning && (
                    <div
                      className={`mt-1.5 flex items-start gap-1.5 rounded-xl px-3 py-2 text-[11px] ${
                        urlWarning.level === 'metadata'
                          ? 'border border-rose/25 bg-rose-soft text-rose'
                          : 'border border-amber/25 bg-amber-soft text-amber'
                      }`}
                    >
                      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                      <span>{urlWarning.text}</span>
                    </div>
                  )}
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <FieldLabel label="备注 / 标签" hint="便于区分多实例" />
                    <Input
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                      placeholder="例如 家里 NAS / 备用节点"
                    />
                  </div>
                  <div>
                    <FieldLabel label="排序权重" hint="数字越小越靠前" />
                    <Input
                      type="number"
                      value={sortOrder}
                      onChange={(e) => setSortOrder(e.target.value)}
                    />
                  </div>
                </div>

                {kind === 'yyb' && (
                  <div>
                    <FieldLabel
                      label="默认扫码渠道"
                      hint="支持系统级 /api/scan-settings 时同步展示；否则透传容器默认"
                    />
                    <select
                      className={ADMIN_SELECT_CLASS}
                      value={defaultScanChannel}
                      onChange={(e) => setDefaultScanChannel(e.target.value as ScanChannel)}
                    >
                      <option value="pcmgr">pcmgr · {SCAN_CHANNEL_LABEL.pcmgr}</option>
                      <option value="yyb">yyb · {SCAN_CHANNEL_LABEL.yyb}</option>
                      <option value="gameassist">gameassist · {SCAN_CHANNEL_LABEL.gameassist}</option>
                    </select>
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-5">
                  <label className="inline-flex items-center gap-2 text-xs font-medium text-ink cursor-pointer">
                    <input
                      type="checkbox"
                      checked={enabled}
                      onChange={(e) => setEnabled(e.target.checked)}
                    />
                    启用该节点
                  </label>
                  <label className="inline-flex items-center gap-2 text-xs font-medium text-ink cursor-pointer">
                    <input
                      type="checkbox"
                      checked={isDefault}
                      onChange={(e) => setIsDefault(e.target.checked)}
                    />
                    设为该类型默认节点
                  </label>
                </div>
              </div>
            </Step>

            <Step title="凭据配置" description="加密保存/留空保留">
              <div>
                <MonoLabel className="mb-1 block text-ink-muted">
                  CREDENTIALS ({kind.toUpperCase()})
                </MonoLabel>
                <p className="mb-2.5 text-[11px] text-ink-faint">
                  {kind === 'qinglong'
                    ? '主鉴权使用 Client ID + Client Secret；Username / Password 为可选 Web 登录回退。'
                    : kind === 'daidai'
                      ? '鉴权优先级：Integration Token（平台令牌）→ App Key + App Secret（/api/open-api/token）→ Username / Password（/api/auth/login）。'
                      : '主鉴权优先使用 Integration Token（Bearer）；不可用或返回 401/503 时自动回退到 Username / Password 登录。'}
                </p>
                <div className="flex flex-col gap-3">
                  {SECRET_FIELDS.filter((f) => f.forKinds.includes(kind)).map((f) => {
                    const isClearing = clearFields[f.key]
                    const existingHas = editing ? Boolean(editing[f.hasKey]) : false
                    const existingMask = editing ? String(editing[f.maskKey] ?? '') : ''
                    const hint = f.hintByKind[kind]
                    return (
                      <div key={f.key} className="rounded-2xl border border-line bg-bg/50 p-3">
                        <div className="mb-1 flex items-center justify-between gap-2">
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
                              清空
                            </label>
                          )}
                        </div>
                        {hint && <p className="mb-1.5 text-[11px] text-ink-faint">{hint}</p>}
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
                                  : '未配置 — 留空不配置'
                                : '未配置 — 可选录入...'
                          }
                        />
                      </div>
                    )
                  })}
                </div>
              </div>
            </Step>

            <Step title="测连与保存" description="核验并提交">
              <div className="flex flex-col gap-3">
                <div className="rounded-2xl border border-line bg-bg/65 p-4 text-xs">
                  <div className="mb-2 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                    节点配置摘要
                  </div>
                  <div className="grid gap-1.5 sm:grid-cols-2 text-ink-muted">
                    <div>
                      类型：
                      <span className="font-medium text-ink">
                        {kind === 'qinglong' ? '青龙面板' : kind === 'daidai' ? '呆呆面板' : 'YYB 应用宝'}
                      </span>
                    </div>
                    <div>名称：<span className="font-medium text-ink">{name || '—'}</span></div>
                    <div className="sm:col-span-2 truncate">
                      地址：<span className="font-mono text-ink">{baseUrl || '—'}</span>
                    </div>
                    <div>启用状态：<span className="font-medium text-ink">{enabled ? '启用' : '停用'}</span></div>
                    <div>默认节点：<span className="font-medium text-ink">{isDefault ? '是' : '否'}</span></div>
                    {kind === 'yyb' && (
                      <div className="sm:col-span-2">
                        默认扫码渠道：<span className="font-mono text-ink">{defaultScanChannel}</span>
                      </div>
                    )}
                  </div>
                </div>

                {modalCheckResult ? (
                  <div
                    className={`flex items-start gap-2 rounded-2xl border p-3 text-xs ${
                      modalCheckResult.ok
                        ? 'border-sage/25 bg-sage-soft text-sage'
                        : 'border-amber/25 bg-amber-soft text-amber'
                    }`}
                  >
                    {modalCheckResult.ok ? (
                      <CheckCircle2 className="mt-0.5 size-4 shrink-0" />
                    ) : (
                      <AlertTriangle className="mt-0.5 size-4 shrink-0" />
                    )}
                    <div className="min-w-0">
                      <div className="font-medium">
                        {modalCheckResult.message}
                        {modalCheckResult.latency_ms !== null && modalCheckResult.latency_ms !== undefined
                          ? ` (${modalCheckResult.latency_ms} ms)`
                          : ''}
                      </div>
                      <div className="mt-0.5 font-mono text-[10px] opacity-80">
                        {formatShanghaiTime(modalCheckResult.endpoint.last_check)}
                      </div>
                    </div>
                  </div>
                ) : (
                  <p className="text-[11px] text-ink-faint">
                    {editing
                      ? '可点击左下角「测试连接」验证当前已保存配置，或直接点击「完成保存」提交更改。'
                      : '新建节点保存后，可在节点卡片上点击「测连」验证连通性并激活为 ACTIVE。'}
                  </p>
                )}
              </div>
            </Step>
          </Stepper>
        </div>
      </AdminModal>
    </>
  )
}
