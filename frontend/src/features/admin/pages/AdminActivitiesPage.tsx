import { useState } from 'react'
import type { AdminActivityItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Edit3, Plus, Star, Trash2 } from 'lucide-react'
import {
  adminCreateActivity,
  adminDeleteActivity,
  adminListActivities,
  adminListEndpoints,
  adminUpdateActivity,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  ADMIN_SELECT_CLASS,
  ADMIN_TEXTAREA_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  FieldLabel,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'
import { datetimeLocalToIso, isoToDatetimeLocal } from '@/features/admin/components/UnitHelpers'

type ChannelType = 'yyb' | 'qinglong' | 'custom' | 'xiaocan'
type BindType = 'yyb_qr' | 'env' | 'direct'

export function AdminActivitiesPage() {
  return (
    <AdminLayout
      title="活动管理"
      description="配置参与通道（QingLong / YYB）、绑定类型、关联服务节点、积分与插队消耗及报名截止时间。"
    >
      <AdminActivitiesContent />
    </AdminLayout>
  )
}

function AdminActivitiesContent() {
  const qc = useQueryClient()
  const { push } = useToast()

  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<AdminActivityItem | null>(null)

  const [projectKey, setProjectKey] = useState('')
  const [name, setName] = useState('')
  const [channel, setChannel] = useState<ChannelType>('qinglong')
  const [category, setCategory] = useState('daily')
  const [bindType, setBindType] = useState<BindType>('direct')
  const [envName, setEnvName] = useState('')
  const [endpointId, setEndpointId] = useState('')
  const [qlEndpointId, setQlEndpointId] = useState('')
  const [pointsCost, setPointsCost] = useState('0')
  const [priorityCost, setPriorityCost] = useState('0')
  const [minVipLevel, setMinVipLevel] = useState('0')
  const [deadlineLocal, setDeadlineLocal] = useState('')
  const [clearDeadline, setClearDeadline] = useState(false)
  const [rewardHint, setRewardHint] = useState('')
  const [scheduleHint, setScheduleHint] = useState('DAILY')
  const [status, setStatus] = useState<'enabled' | 'disabled'>('enabled')
  const [featured, setFeatured] = useState(false)
  const [sortOrder, setSortOrder] = useState('0')
  const [description, setDescription] = useState('')

  const activitiesQuery = useQuery({
    queryKey: ['admin-activities'],
    queryFn: async () => unwrapOrThrow(await adminListActivities()),
  })

  const endpointsQuery = useQuery({
    queryKey: ['admin-endpoints'],
    queryFn: async () => unwrapOrThrow(await adminListEndpoints()),
  })

  const endpoints = endpointsQuery.data?.items ?? []

  const openCreate = () => {
    setEditing(null)
    setProjectKey('')
    setName('')
    setChannel('qinglong')
    setCategory('daily')
    setBindType('direct')
    setEnvName('')
    setEndpointId('')
    setQlEndpointId('')
    setPointsCost('0')
    setPriorityCost('0')
    setMinVipLevel('0')
    setDeadlineLocal('')
    setClearDeadline(false)
    setRewardHint('')
    setScheduleHint('DAILY')
    setStatus('enabled')
    setFeatured(false)
    setSortOrder('0')
    setDescription('')
    setModalOpen(true)
  }

  const openEdit = (item: AdminActivityItem) => {
    setEditing(item)
    setProjectKey(item.project_key)
    setName(item.name)
    const ch = item.channel as ChannelType
    setChannel(
      ch === 'yyb' || ch === 'qinglong' || ch === 'custom' || ch === 'xiaocan'
        ? ch
        : 'custom',
    )
    setCategory(item.category)
    setBindType(item.bind_type)
    setEnvName(item.env_name)
    setEndpointId(item.endpoint_id ? String(item.endpoint_id) : '')
    setQlEndpointId(item.ql_endpoint_id ? String(item.ql_endpoint_id) : '')
    setPointsCost(String(item.points_cost))
    setPriorityCost(String(item.priority_cost))
    setMinVipLevel(String(item.min_vip_level))
    setDeadlineLocal(isoToDatetimeLocal(item.deadline_at))
    setClearDeadline(false)
    setRewardHint(item.reward_hint)
    setScheduleHint(item.schedule_hint)
    setStatus(item.status === 'disabled' ? 'disabled' : 'enabled')
    setFeatured(item.featured)
    setSortOrder(String(item.sort_order))
    setDescription(item.description)
    setModalOpen(true)
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      const trimmedKey = projectKey.trim()
      const trimmedName = name.trim()
      if (!trimmedKey || !trimmedName) {
        throw new Error('请填写活动 Key 与名称')
      }
      const pCost = Number(pointsCost)
      const priCost = Number(priorityCost)
      const vipMin = Number(minVipLevel)
      const sOrder = Number(sortOrder) || 0

      if (!Number.isInteger(pCost) || pCost < 0) {
        throw new Error('报名积分成本须为 >= 0 的整数（分）')
      }
      if (!Number.isInteger(priCost) || priCost < 0) {
        throw new Error('插队积分成本须为 >= 0 的整数（分）')
      }
      if (!Number.isInteger(vipMin) || vipMin < 0 || vipMin > 2) {
        throw new Error('最低 VIP 等级须为 0 ~ 2')
      }

      const parsedEndpointId = endpointId.trim() ? Number(endpointId) : null
      const parsedQlEndpointId = qlEndpointId.trim() ? Number(qlEndpointId) : null
      let parsedDeadline: string | null = null
      if (!clearDeadline && deadlineLocal.trim()) {
        parsedDeadline = datetimeLocalToIso(deadlineLocal)
        if (!parsedDeadline) {
          throw new Error('截止时间格式无效')
        }
      }

      if (editing) {
        return unwrapOrThrow(
          await adminUpdateActivity({
            path: { activity_id: editing.id },
            body: {
              project_key: trimmedKey,
              name: trimmedName,
              channel,
              category: category.trim() || 'daily',
              bind_type: bindType,
              env_name: envName.trim(),
              endpoint_id: parsedEndpointId,
              ql_endpoint_id: parsedQlEndpointId,
              points_cost: pCost,
              priority_cost: priCost,
              min_vip_level: vipMin,
              deadline_at: clearDeadline ? null : parsedDeadline,
              reward_hint: rewardHint.trim(),
              schedule_hint: scheduleHint.trim(),
              status,
              featured,
              sort_order: sOrder,
              description: description.trim(),
            },
          }),
        )
      }

      return unwrapOrThrow(
        await adminCreateActivity({
          body: {
            project_key: trimmedKey,
            name: trimmedName,
            channel,
            category: category.trim() || 'daily',
            bind_type: bindType,
            env_name: envName.trim(),
            endpoint_id: parsedEndpointId,
            ql_endpoint_id: parsedQlEndpointId,
            points_cost: pCost,
            priority_cost: priCost,
            min_vip_level: vipMin,
            deadline_at: parsedDeadline,
            reward_hint: rewardHint.trim(),
            schedule_hint: scheduleHint.trim() || 'DAILY',
            status,
            featured,
            sort_order: sOrder,
            description: description.trim(),
          },
        }),
      )
    },
    onSuccess: (item) => {
      push(`活动 ${item.name} 已保存`, 'sage')
      setModalOpen(false)
      void qc.invalidateQueries({ queryKey: ['admin-activities'] })
      void qc.invalidateQueries({ queryKey: ['admin-overview-activities'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const deleteMutation = useMutation({
    mutationFn: async (activityId: number) =>
      unwrapOrThrow(await adminDeleteActivity({ path: { activity_id: activityId } })),
    onSuccess: () => {
      push('活动已删除', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-activities'] })
      void qc.invalidateQueries({ queryKey: ['admin-overview-activities'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const endpointMap = new Map(endpoints.map((ep) => [ep.id, ep]))

  return (
    <>
      <AdminHeaderActions>
        <PillButton size="sm" onClick={openCreate}>
          <Plus className="size-3.5" />
          新建活动
        </PillButton>
      </AdminHeaderActions>
      <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between">
          <MonoLabel>ACTIVITIES ({activitiesQuery.data?.total ?? 0})</MonoLabel>
        </div>

        {activitiesQuery.isLoading ? (
          <AdminListSkeleton rows={4} />
        ) : activitiesQuery.isError ? (
          <AdminErrorCard
            title="无法加载活动列表"
            message={extractApiError(activitiesQuery.error)}
            onRetry={() => activitiesQuery.refetch()}
          />
        ) : (activitiesQuery.data?.items.length ?? 0) === 0 ? (
          <EmptyState
            icon={<Activity className="size-5" />}
            code="EMPTY ACTIVITIES"
            title="暂无活动配置"
            description="点击「新建活动」配置活动 Key、绑定模式与关联节点。"
            action={
              <PillButton size="sm" onClick={openCreate}>
                新建活动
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
                      <th className="px-4 py-3 font-medium">活动名称 / Key</th>
                      <th className="px-4 py-3 font-medium">通道与绑定</th>
                      <th className="px-4 py-3 font-medium">费用 (报名 / 插队)</th>
                      <th className="px-4 py-3 font-medium">截止 / 报名数</th>
                      <th className="px-4 py-3 font-medium">状态</th>
                      <th className="px-4 py-3 text-right font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {activitiesQuery.data?.items.map((item) => {
                      const ep = item.endpoint_id ? endpointMap.get(item.endpoint_id) : undefined
                      return (
                        <tr key={item.id}>
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-1.5">
                              {item.featured && <Star className="size-3.5 text-amber fill-amber" />}
                              <span className="font-medium text-ink">{item.name}</span>
                              {item.min_vip_level > 0 && (
                                <Badge tone="amber">VIP{item.min_vip_level}+</Badge>
                              )}
                            </div>
                            <div className="mt-0.5 font-mono text-xs text-ink-faint">
                              {item.project_key}
                            </div>
                          </td>
                          <td className="px-4 py-3 text-xs">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Badge tone="violet">{item.channel}</Badge>
                              <Badge tone="neutral">{item.bind_type}</Badge>
                            </div>
                            <div className="mt-1 font-mono text-[11px] text-ink-muted">
                              {ep ? ep.name : item.endpoint_id ? `Node#${item.endpoint_id}` : '未绑定节点'}
                              {item.env_name ? ` · env:${item.env_name}` : ''}
                            </div>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs tabular-nums">
                            <div className="text-ink">
                              报名 {formatPoints(item.points_cost)} PTS
                            </div>
                            <div className="text-ink-faint">
                              插队 {formatPoints(item.priority_cost)} PTS
                            </div>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                            <div>已报名 {item.enrolled_count}</div>
                            <div className="text-[11px] text-ink-faint">
                              {item.deadline_at ? formatTimeShort(item.deadline_at) : '长期有效'}
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <StatusBadge status={item.status} />
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex justify-end gap-1.5">
                              <PillButton
                                size="sm"
                                variant="secondary"
                                onClick={() => openEdit(item)}
                              >
                                <Edit3 className="size-3.5" />
                                编辑
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant="danger"
                                disabled={deleteMutation.isPending}
                                onClick={() => {
                                  if (window.confirm(`确定删除活动 ${item.name}？`)) {
                                    deleteMutation.mutate(item.id)
                                  }
                                }}
                              >
                                <Trash2 className="size-3.5" />
                                删除
                              </PillButton>
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </Card>

            <div className="flex flex-col gap-3 md:hidden">
              {activitiesQuery.data?.items.map((item) => (
                <Card key={item.id} className="p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {item.featured && <Star className="size-3.5 text-amber fill-amber" />}
                        <span className="truncate font-semibold text-ink">{item.name}</span>
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] text-ink-faint">
                        {item.project_key}
                      </div>
                    </div>
                    <StatusBadge status={item.status} />
                  </div>
                  <div className="mt-2.5 flex flex-wrap gap-1.5">
                    <Badge tone="violet">{item.channel}</Badge>
                    <Badge tone="neutral">{item.bind_type}</Badge>
                    {item.min_vip_level > 0 && <Badge tone="amber">VIP{item.min_vip_level}+</Badge>}
                  </div>
                  <div className="mt-2.5 flex items-center justify-between font-mono text-xs text-ink-muted">
                    <span>
                      {formatPoints(item.points_cost)} / 插队 {formatPoints(item.priority_cost)} PTS
                    </span>
                    <span>已报名 {item.enrolled_count}</span>
                  </div>
                  <div className="mt-3 flex justify-end gap-2">
                    <PillButton size="sm" variant="secondary" onClick={() => openEdit(item)}>
                      编辑
                    </PillButton>
                    <PillButton
                      size="sm"
                      variant="danger"
                      onClick={() => {
                        if (window.confirm(`确定删除活动 ${item.name}？`)) {
                          deleteMutation.mutate(item.id)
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

      {/* Create / Edit Activity Modal */}
      <AdminModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        eyebrow={editing ? 'EDIT ACTIVITY' : 'NEW ACTIVITY'}
        title={editing ? `编辑活动 · ${editing.name}` : '新建活动'}
        maxWidthClass="max-w-2xl"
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
              {saveMutation.isPending ? '保存中...' : '保存活动'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="活动标识 (project_key)" required />
              <Input
                value={projectKey}
                onChange={(e) => setProjectKey(e.target.value)}
                placeholder="例如 ql_daily_checkin"
              />
            </div>
            <div>
              <FieldLabel label="活动名称" required />
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如 每日自动领豆"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <FieldLabel label="通道 (channel)" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={channel}
                onChange={(e) => setChannel(e.target.value as ChannelType)}
              >
                <option value="qinglong">qinglong</option>
                <option value="yyb">yyb</option>
                <option value="xiaocan">xiaocan</option>
                <option value="custom">custom</option>
              </select>
            </div>
            <div>
              <FieldLabel label="绑定模式 (bind_type)" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={bindType}
                onChange={(e) => setBindType(e.target.value as BindType)}
              >
                <option value="direct">direct (直接报名)</option>
                <option value="env">env (QingLong 环境变量)</option>
                <option value="yyb_qr">yyb_qr (YYB 扫码)</option>
              </select>
            </div>
            <div>
              <FieldLabel label="分类 (category)" />
              <Input value={category} onChange={(e) => setCategory(e.target.value)} />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="关联服务节点 (endpoint_id)" hint="YYB 扫码节点，选空即解除" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={endpointId}
                onChange={(e) => setEndpointId(e.target.value)}
              >
                <option value="">不绑定服务节点 (null)</option>
                {endpoints.map((ep) => (
                  <option key={ep.id} value={String(ep.id)}>
                    #{ep.id} · {ep.name} ({ep.kind} / {ep.status})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <FieldLabel label="青龙同步节点 (ql_endpoint_id)" hint="报名/取消自动写 config.sh" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={qlEndpointId}
                onChange={(e) => setQlEndpointId(e.target.value)}
              >
                <option value="">自动选首个启用青龙节点</option>
                {endpoints
                  .filter((ep) => ep.kind === 'qinglong')
                  .map((ep) => (
                    <option key={ep.id} value={String(ep.id)}>
                      #{ep.id} · {ep.name} ({ep.status})
                    </option>
                  ))}
              </select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel
                label="config.sh 变量名 (env_name)"
                hint={bindType === 'env' ? 'env 模式必填' : '如 antacny_wxid（填写即自动同步）'}
              />
              <Input
                value={envName}
                onChange={(e) => setEnvName(e.target.value)}
                placeholder="例如 antacny_wxid"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <div>
              <FieldLabel label="报名消耗 (points_cost, 分)" />
              <Input
                type="number"
                min={0}
                value={pointsCost}
                onChange={(e) => setPointsCost(e.target.value)}
              />
              <p className="mt-1 font-mono text-[10px] text-ink-faint">
                {formatPoints(Number(pointsCost) || 0)} PTS
              </p>
            </div>
            <div>
              <FieldLabel label="插队消耗 (priority_cost, 分)" />
              <Input
                type="number"
                min={0}
                value={priorityCost}
                onChange={(e) => setPriorityCost(e.target.value)}
              />
              <p className="mt-1 font-mono text-[10px] text-ink-faint">
                {formatPoints(Number(priorityCost) || 0)} PTS
              </p>
            </div>
            <div>
              <FieldLabel label="最低 VIP 等级" hint="0 ~ 2" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={minVipLevel}
                onChange={(e) => setMinVipLevel(e.target.value)}
              >
                <option value="0">0 (不限)</option>
                <option value="1">1 (VIP1+)</option>
                <option value="2">2 (VIP2)</option>
              </select>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="截止时间 (deadline_at)" hint="留空或勾选清空置 null" />
              <Input
                type="datetime-local"
                disabled={clearDeadline}
                value={clearDeadline ? '' : deadlineLocal}
                onChange={(e) => setDeadlineLocal(e.target.value)}
              />
              {editing && (
                <label className="mt-1.5 inline-flex items-center gap-2 text-xs text-ink-muted cursor-pointer">
                  <input
                    type="checkbox"
                    checked={clearDeadline}
                    onChange={(e) => setClearDeadline(e.target.checked)}
                  />
                  清空截止时间 (`deadline_at = null`)
                </label>
              )}
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <FieldLabel label="状态" />
                <select
                  className={ADMIN_SELECT_CLASS}
                  value={status}
                  onChange={(e) => setStatus(e.target.value as 'enabled' | 'disabled')}
                >
                  <option value="enabled">enabled</option>
                  <option value="disabled">disabled</option>
                </select>
              </div>
              <div>
                <FieldLabel label="排序权重" />
                <Input
                  type="number"
                  value={sortOrder}
                  onChange={(e) => setSortOrder(e.target.value)}
                />
              </div>
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="收益提示 (reward_hint)" />
              <Input
                value={rewardHint}
                onChange={(e) => setRewardHint(e.target.value)}
                placeholder="例如 日均 +30 豆"
              />
            </div>
            <div>
              <FieldLabel label="调度周期提示 (schedule_hint)" />
              <Input
                value={scheduleHint}
                onChange={(e) => setScheduleHint(e.target.value)}
                placeholder="例如 DAILY / 08:00"
              />
            </div>
          </div>

          <label className="inline-flex items-center gap-2 text-xs font-medium text-ink cursor-pointer">
            <input
              type="checkbox"
              checked={featured}
              onChange={(e) => setFeatured(e.target.checked)}
            />
            设为首页推荐活动 (featured)
          </label>

          <div>
            <FieldLabel label="活动详情描述" />
            <textarea
              rows={2}
              className={ADMIN_TEXTAREA_CLASS}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="活动说明、注意事项..."
            />
          </div>
        </div>
      </AdminModal>
    </>
  )
}
