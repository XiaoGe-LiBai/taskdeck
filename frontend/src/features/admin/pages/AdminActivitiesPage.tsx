import { useMemo, useState } from 'react'
import type { AdminActivityItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Check, ChevronDown, ChevronRight, Copy, Edit3, Play, Plus, Search, Star, Trash2, Users } from 'lucide-react'
import {
  adminBulkUpdateActivityStatus,
  adminCreateActivity,
  adminDeleteActivity,
  adminListActivities,
  adminListActivityEnrollments,
  adminListEndpoints,
  adminRunActivityTask,
  adminUpdateActivity,
} from '@/lib/api/sdk.gen'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { Step, Stepper } from '@/components/animations/Stepper'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { copyText } from '@/lib/clipboard'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import { maskIdentifier, maskSensitiveText, useAdminPrefs } from '@/features/admin/lib/adminPrefs'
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

type ActivityMode = 'yyb_qr' | 'ql_env' | 'ql_config'
type QlSyncMode = 'config' | 'env' | 'task'

function pickDefaultEndpointId(
  list: ReadonlyArray<{ id: number; enabled: boolean; status: string }>,
): string {
  const active = list.find((ep) => ep.enabled && ep.status === 'active')
  if (active) return String(active.id)
  const enabled = list.find((ep) => ep.enabled)
  if (enabled) return String(enabled.id)
  return ''
}

function modeToChannelBind(mode: ActivityMode): {
  channel: 'yyb' | 'qinglong'
  bind_type: 'yyb_qr' | 'env' | 'config'
} {
  if (mode === 'yyb_qr') return { channel: 'yyb', bind_type: 'yyb_qr' }
  if (mode === 'ql_env') return { channel: 'qinglong', bind_type: 'env' }
  return { channel: 'qinglong', bind_type: 'config' }
}

function channelBindToMode(channel: string, bindType: string): ActivityMode {
  if (channel === 'yyb' || bindType === 'yyb_qr') return 'yyb_qr'
  if (bindType === 'config') return 'ql_config'
  return 'ql_env'
}

function formatTaskShortLabel(rawCmd: string): string {
  const trimmed = rawCmd.trim()
  if (!trimmed) return '未填命令'
  const parts = trimmed.split(/\s+/)
  const last = parts[parts.length - 1] || trimmed
  const segs = last.split(/[\\/]/)
  return segs[segs.length - 1] || last
}

function modeLabel(
  item: Pick<AdminActivityItem, 'channel' | 'bind_type' | 'env_name' | 'ql_endpoint_id' | 'ql_sync_mode'>,
): string {
  const mode = channelBindToMode(item.channel, item.bind_type)
  const env = (item.env_name || '').trim()
  if (mode === 'yyb_qr') {
    if (item.ql_endpoint_id && env) {
      if (item.ql_sync_mode === 'task') {
        return `YYB扫码 → 青龙 task(${formatTaskShortLabel(env)})`
      }
      const sMode = item.ql_sync_mode === 'env' ? 'env' : 'config'
      return `YYB扫码 → 青龙 ${sMode}(${env})`
    }
    return 'YYB扫码'
  }
  if (mode === 'ql_config') {
    return env ? `青龙 config(${env})` : '青龙 config(未填变量名)'
  }
  return env ? `青龙 env(${env})` : '青龙 env(未填变量名)'
}

export function AdminActivitiesPage() {
  return (
    <AdminLayout
      title="活动管理"
      description="仅支持应用宝（YYB 扫码）与青龙面板（环境变量 env / 配置文件 config）活动，统一配置端点过滤、费用与运行时间提示。"
    >
      <AdminActivitiesContent />
    </AdminLayout>
  )
}

function AdminActivitiesContent() {
  const qc = useQueryClient()
  const { push } = useToast()
  const { maskSensitive } = useAdminPrefs()

  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<'enabled' | 'all' | 'disabled'>('enabled')
  const [selectedIds, setSelectedIds] = useState<number[]>([])
  const [modalOpen, setModalOpen] = useState(false)
  const [modalStep, setModalStep] = useState(0)
  const [stepError, setStepError] = useState<string | null>(null)
  const [editing, setEditing] = useState<AdminActivityItem | null>(null)
  const [enrollmentsTarget, setEnrollmentsTarget] = useState<AdminActivityItem | null>(null)

  const [projectKey, setProjectKey] = useState('')
  const [name, setName] = useState('')
  const [mode, setMode] = useState<ActivityMode>('yyb_qr')
  const [category, setCategory] = useState('daily')
  const [envName, setEnvName] = useState('')
  const [envNameUnlocked, setEnvNameUnlocked] = useState(false)
  const [endpointId, setEndpointId] = useState('')
  const [qlEndpointId, setQlEndpointId] = useState('')
  const [qlSyncMode, setQlSyncMode] = useState<QlSyncMode>('config')
  const [injectVarPreset, setInjectVarPreset] = useState<'YYB_SERVER' | 'custom'>('YYB_SERVER')
  const [injectVarName, setInjectVarName] = useState('YYB_SERVER')
  const [injectFormat, setInjectFormat] = useState<'server_lines' | 'at' | 'lines' | 'comma'>('server_lines')
  const [injectServerPrefix, setInjectServerPrefix] = useState('')
  const [taskEnvOverrides, setTaskEnvOverrides] = useState('')
  const [preRunCommand, setPreRunCommand] = useState('')
  const [postRunCommand, setPostRunCommand] = useState('')
  const [preRunFailAbort, setPreRunFailAbort] = useState(true)
  const [hooksOpen, setHooksOpen] = useState(false)
  const [endpointFallbackNotice, setEndpointFallbackNotice] = useState<string | null>(null)
  const [pointsCost, setPointsCost] = useState('0')
  const [priorityCost, setPriorityCost] = useState('0')
  const [minVipLevel, setMinVipLevel] = useState('0')
  const [deadlineLocal, setDeadlineLocal] = useState('')
  const [clearDeadline, setClearDeadline] = useState(false)
  const [rewardHint, setRewardHint] = useState('')
  const [scheduleHint, setScheduleHint] = useState('')
  const [status, setStatus] = useState<'enabled' | 'disabled'>('enabled')
  const [featured, setFeatured] = useState(false)
  const [sortOrder, setSortOrder] = useState('0')
  const [description, setDescription] = useState('')
  const [miniProgramLink, setMiniProgramLink] = useState('')
  const [copiedMiniId, setCopiedMiniId] = useState<number | null>(null)

  const activitiesQuery = useQuery({
    queryKey: ['admin-activities'],
    queryFn: async () => unwrapOrThrow(await adminListActivities()),
  })

  const endpointsQuery = useQuery({
    queryKey: ['admin-endpoints'],
    queryFn: async () => unwrapOrThrow(await adminListEndpoints()),
  })

  const enrollmentsQuery = useQuery({
    queryKey: ['admin-activity-enrollments', enrollmentsTarget?.id],
    enabled: Boolean(enrollmentsTarget),
    queryFn: async () =>
      unwrapOrThrow(
        await adminListActivityEnrollments({
          path: { activity_id: enrollmentsTarget!.id },
        }),
      ),
  })

  const endpoints = endpointsQuery.data?.items ?? []
  const yybEndpoints = endpoints.filter((ep) => ep.kind === 'yyb')
  const syncPanelEndpoints = endpoints.filter(
    (ep) => ep.kind === 'qinglong' || ep.kind === 'daidai',
  )
  const qlEndpoints = endpoints.filter((ep) => ep.kind === 'qinglong')
  const primaryEndpoints = mode === 'yyb_qr' ? yybEndpoints : qlEndpoints

  const allItems = activitiesQuery.data?.items ?? []
  const enabledCount = allItems.filter((i) => i.status === 'enabled').length
  const disabledCount = allItems.length - enabledCount
  const filteredItems = useMemo(() => {
    const kw = search.trim().toLowerCase()
    return allItems.filter((item) => {
      if (statusFilter === 'enabled' && item.status !== 'enabled') return false
      if (statusFilter === 'disabled' && item.status !== 'disabled') return false
      if (!kw) return true
      return `${item.name} ${item.project_key} ${item.description} ${item.reward_hint} ${item.env_name}`
        .toLowerCase()
        .includes(kw)
    })
  }, [allItems, search, statusFilter])

  const allVisibleSelected =
    filteredItems.length > 0 && filteredItems.every((i) => selectedIds.includes(i.id))

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const toggleSelectAllVisible = () => {
    if (allVisibleSelected) {
      const visibleSet = new Set(filteredItems.map((i) => i.id))
      setSelectedIds((prev) => prev.filter((id) => !visibleSet.has(id)))
    } else {
      setSelectedIds(Array.from(new Set([...selectedIds, ...filteredItems.map((i) => i.id)])))
    }
  }

  const invalidateActivityCaches = () => {
    void qc.invalidateQueries({ queryKey: ['admin-activities'] })
    void qc.invalidateQueries({ queryKey: ['admin-overview-activities'] })
    void qc.invalidateQueries({ queryKey: ['activities'] })
    void qc.invalidateQueries({ queryKey: ['dashboard'] })
  }

  const handleModeChange = (nextMode: ActivityMode) => {
    setMode(nextMode)
    setEndpointFallbackNotice(null)
    const allowed = nextMode === 'yyb_qr' ? yybEndpoints : qlEndpoints
    const defaultId = pickDefaultEndpointId(allowed)
    setEndpointId(defaultId)
    if (nextMode !== 'yyb_qr') {
      setQlEndpointId('')
      setQlSyncMode(nextMode === 'ql_env' ? 'env' : 'config')
    }
  }

  const openCreate = () => {
    setEditing(null)
    setModalStep(0)
    setStepError(null)
    setProjectKey('')
    setName('')
    setMode('yyb_qr')
    setCategory('daily')
    setEnvName('')
    setEnvNameUnlocked(true)
    setEndpointId(pickDefaultEndpointId(yybEndpoints))
    setQlEndpointId('')
    setQlSyncMode('config')
    setInjectVarPreset('YYB_SERVER')
    setInjectVarName('YYB_SERVER')
    setInjectFormat('server_lines')
    setInjectServerPrefix('')
    setTaskEnvOverrides('')
    setPreRunCommand('')
    setPostRunCommand('')
    setPreRunFailAbort(true)
    setHooksOpen(false)
    setEndpointFallbackNotice(null)
    setPointsCost('0')
    setPriorityCost('0')
    setMinVipLevel('0')
    setDeadlineLocal('')
    setClearDeadline(false)
    setRewardHint('')
    setScheduleHint('')
    setStatus('enabled')
    setFeatured(false)
    setSortOrder('0')
    setDescription('')
    setMiniProgramLink('')
    setModalOpen(true)
  }

  const openEdit = (item: AdminActivityItem) => {
    setEditing(item)
    setModalStep(0)
    setStepError(null)
    setProjectKey(item.project_key)
    setName(item.name)
    const m = channelBindToMode(item.channel, item.bind_type)
    setMode(m)
    setCategory(item.category)
    setEnvName(item.env_name)
    setEnvNameUnlocked(false)
    const allowed = m === 'yyb_qr' ? yybEndpoints : qlEndpoints
    const origEp = item.endpoint_id ? allowed.find((ep) => ep.id === item.endpoint_id) : undefined
    if (origEp && origEp.enabled) {
      setEndpointId(String(origEp.id))
      setEndpointFallbackNotice(null)
    } else if (item.endpoint_id) {
      const fallbackId = pickDefaultEndpointId(allowed)
      setEndpointId(fallbackId)
      setEndpointFallbackNotice(
        fallbackId
          ? '原关联节点已停用或不存在，已自动回退到当前默认可用节点。'
          : '原关联节点已停用或不存在，且暂无可用节点。',
      )
    } else {
      setEndpointId(pickDefaultEndpointId(allowed))
      setEndpointFallbackNotice(null)
    }
    setQlEndpointId(item.ql_endpoint_id ? String(item.ql_endpoint_id) : '')
    const nextSyncMode: QlSyncMode =
      item.ql_sync_mode === 'env' ? 'env' : item.ql_sync_mode === 'task' ? 'task' : 'config'
    setQlSyncMode(nextSyncMode)
    const initInjectVar = item.inject_var_name || 'YYB_SERVER'
    setInjectVarPreset(initInjectVar === 'YYB_SERVER' ? 'YYB_SERVER' : 'custom')
    setInjectVarName(initInjectVar)
    setInjectFormat(
      item.inject_format === 'server_lines' ||
        item.inject_format === 'lines' ||
        item.inject_format === 'comma' ||
        item.inject_format === 'at'
        ? item.inject_format
        : initInjectVar === 'YYB_SERVER'
          ? 'server_lines'
          : 'at',
    )
    setInjectServerPrefix(item.inject_server_prefix || '')
    setTaskEnvOverrides(nextSyncMode === 'task' ? item.task_env_overrides || '' : '')
    const initPre = nextSyncMode === 'task' ? item.pre_run_command || '' : ''
    const initPost = nextSyncMode === 'task' ? item.post_run_command || '' : ''
    setPreRunCommand(initPre)
    setPostRunCommand(initPost)
    setPreRunFailAbort(item.pre_run_fail_abort ?? true)
    setHooksOpen(false)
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
    setMiniProgramLink(item.mini_program_link || '')
    setModalOpen(true)
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      const trimmedKey = projectKey.trim()
      const trimmedName = name.trim()
      if (!editing && !trimmedKey) {
        throw new Error('请填写活动标识 (project_key)')
      }
      if (!trimmedName) {
        throw new Error('请填写活动名称')
      }
      const pCost = Number(pointsCost)
      const priCost = Number(priorityCost)
      const vipMin = Number(minVipLevel)
      const sOrder = Number(sortOrder) || 0

      if (!Number.isInteger(pCost) || pCost < 0) {
        throw new Error('报名积分成本须为 >= 0 的整数（分）')
      }
      if (!Number.isInteger(priCost) || priCost < 0) {
        throw new Error('优先插队费须为 >= 0 的整数（分）')
      }
      if (!Number.isInteger(vipMin) || vipMin < 0 || vipMin > 2) {
        throw new Error('最低 VIP 等级须为 0 / 1 / 2')
      }

      const { channel, bind_type } = modeToChannelBind(mode)
      const parsedEndpointId = endpointId.trim() ? Number(endpointId) : null
      const parsedQlEndpointId =
        mode === 'yyb_qr' && qlEndpointId.trim() ? Number(qlEndpointId) : null

      const trimmedEnv = envName.trim()
      const trimmedInjectVar = (injectVarPreset === 'YYB_SERVER' ? 'YYB_SERVER' : injectVarName).trim()
      const qlVarRegex = /^[A-Za-z_][A-Za-z0-9_]*$/

      if (mode === 'ql_env' || mode === 'ql_config') {
        if (!parsedEndpointId) {
          throw new Error('请选择青龙节点（如无可用节点请先前往服务节点启用）')
        }
        if (!trimmedEnv) {
          throw new Error(
            mode === 'ql_env' ? '请填写青龙环境变量名' : '请填写 config.sh 变量名',
          )
        }
        if ((!editing || envNameUnlocked) && !qlVarRegex.test(trimmedEnv)) {
          throw new Error('同步变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）')
        }
      }
      if (mode === 'yyb_qr' && parsedQlEndpointId) {
        if (qlSyncMode === 'task') {
          if (!trimmedEnv) {
            throw new Error('任务命令口令不能为空')
          }
          if (!trimmedInjectVar) {
            throw new Error('账号注入变量名不能为空')
          }
          if (!qlVarRegex.test(trimmedInjectVar)) {
            throw new Error('账号注入变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）')
          }
        } else {
          if (!trimmedEnv) {
            throw new Error('已选择同步青龙节点，请填写同步变量名')
          }
          if ((!editing || envNameUnlocked) && !qlVarRegex.test(trimmedEnv)) {
            throw new Error('同步变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）')
          }
        }
      }

      let parsedDeadline: string | null = null
      if (!clearDeadline && deadlineLocal.trim()) {
        parsedDeadline = datetimeLocalToIso(deadlineLocal)
        if (!parsedDeadline) {
          throw new Error('截止时间格式无效')
        }
      }

      const isTaskSync =
        mode === 'yyb_qr' && Boolean(parsedQlEndpointId) && qlSyncMode === 'task'
      const trimmedTaskEnv = isTaskSync ? taskEnvOverrides.trim() : ''
      const trimmedPre = isTaskSync ? preRunCommand.trim() : ''
      const trimmedPost = isTaskSync ? postRunCommand.trim() : ''
      if (trimmedTaskEnv.length > 2000 || trimmedPre.length > 2000 || trimmedPost.length > 2000) {
        throw new Error('变量覆盖 / 前置 / 后置命令长度不能超过 2000 字符')
      }

      if (editing) {
        return unwrapOrThrow(
          await adminUpdateActivity({
            path: { activity_id: editing.id },
            body: {
              name: trimmedName,
              channel,
              category: category.trim() || 'daily',
              bind_type,
              env_name: envNameUnlocked ? trimmedEnv : undefined,
              endpoint_id: parsedEndpointId,
              ql_endpoint_id: parsedQlEndpointId,
              ql_sync_mode: mode === 'yyb_qr' ? qlSyncMode : mode === 'ql_env' ? 'env' : 'config',
              inject_var_name: isTaskSync ? trimmedInjectVar : '',
              inject_format: isTaskSync ? injectFormat : 'at',
              inject_server_prefix: isTaskSync ? injectServerPrefix.trim() : '',
              task_env_overrides: trimmedTaskEnv || null,
              pre_run_command: trimmedPre || null,
              post_run_command: trimmedPost || null,
              pre_run_fail_abort: preRunFailAbort,
              points_cost: pCost,
              priority_cost: priCost,
              min_vip_level: vipMin,
              deadline_at: clearDeadline ? null : parsedDeadline,
              reward_hint: rewardHint.trim(),
              schedule_hint: scheduleHint.trim(),
              mini_program_link: miniProgramLink.trim() || null,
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
            bind_type,
            env_name: envName.trim(),
            endpoint_id: parsedEndpointId,
            ql_endpoint_id: parsedQlEndpointId,
            ql_sync_mode: mode === 'yyb_qr' ? qlSyncMode : mode === 'ql_env' ? 'env' : 'config',
            inject_var_name: isTaskSync ? trimmedInjectVar : '',
            inject_format: isTaskSync ? injectFormat : 'at',
            inject_server_prefix: isTaskSync ? injectServerPrefix.trim() : '',
            task_env_overrides: trimmedTaskEnv || null,
            pre_run_command: trimmedPre || null,
            post_run_command: trimmedPost || null,
            pre_run_fail_abort: preRunFailAbort,
            points_cost: pCost,
            priority_cost: priCost,
            min_vip_level: vipMin,
            deadline_at: parsedDeadline,
            reward_hint: rewardHint.trim(),
            schedule_hint: scheduleHint.trim(),
            mini_program_link: miniProgramLink.trim() || null,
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
      invalidateActivityCaches()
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
      invalidateActivityCaches()
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const bulkStatusMutation = useMutation({
    mutationFn: async (nextStatus: 'enabled' | 'disabled') =>
      unwrapOrThrow(
        await adminBulkUpdateActivityStatus({
          body: { activity_ids: selectedIds, status: nextStatus },
        }),
      ),
    onSuccess: (res) => {
      push(res.message, 'sage')
      setSelectedIds([])
      invalidateActivityCaches()
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const runTaskMutation = useMutation({
    mutationFn: async (activityId: number) =>
      unwrapOrThrow(await adminRunActivityTask({ path: { activity_id: activityId } })),
    onSuccess: (res) => {
      push(res.message, res.ok ? 'sage' : 'rose')
      void qc.invalidateQueries({ queryKey: ['admin-runs'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const endpointMap = new Map(endpoints.map((ep) => [ep.id, ep]))

  const validateStep = (s: number): string | null => {
    if (s === 0) {
      if (!editing && !projectKey.trim()) return '请填写活动标识 (project_key)'
      if (!name.trim()) return '请填写活动名称'
      return null
    }
    if (s === 1) {
      const trimmedEnv = envName.trim()
      const trimmedInjectVar = (injectVarPreset === 'YYB_SERVER' ? 'YYB_SERVER' : injectVarName).trim()
      const qlVarRegex = /^[A-Za-z_][A-Za-z0-9_]*$/
      if (mode === 'ql_env' || mode === 'ql_config') {
        if (!endpointId.trim()) return '请选择青龙节点（如无可用节点请先前往服务节点启用）'
        if (!trimmedEnv) return mode === 'ql_env' ? '请填写青龙环境变量名' : '请填写 config.sh 变量名'
        if ((!editing || envNameUnlocked) && !qlVarRegex.test(trimmedEnv)) {
          return '同步变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）'
        }
        return null
      }
      if (mode === 'yyb_qr' && qlEndpointId.trim()) {
        if (qlSyncMode === 'task') {
          if (!trimmedEnv) return '任务命令口令不能为空'
          if (!trimmedInjectVar) return '账号注入变量名不能为空'
          if (!qlVarRegex.test(trimmedInjectVar)) {
            return '账号注入变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）'
          }
          return null
        }
        if (!trimmedEnv) return '已选择同步青龙节点，请填写同步变量名'
        if ((!editing || envNameUnlocked) && !qlVarRegex.test(trimmedEnv)) {
          return '同步变量名须为合法标识符（字母/数字/下划线，且不能以数字开头，区分大小写）'
        }
      }
      return null
    }
    if (s === 2) {
      const pCost = Number(pointsCost)
      const priCost = Number(priorityCost)
      if (!Number.isInteger(pCost) || pCost < 0) return '报名费用须为 >= 0 的整数（分）'
      if (!Number.isInteger(priCost) || priCost < 0) return '优先插队费须为 >= 0 的整数（分）'
      return null
    }
    return null
  }

  const handleNextStep = () => {
    const err = validateStep(modalStep)
    if (err) {
      setStepError(err)
      return
    }
    setStepError(null)
    setModalStep((prev) => Math.min(3, prev + 1))
  }

  return (
    <>
      <AdminHeaderActions>
        <PillButton size="sm" onClick={openCreate}>
          <Plus className="size-3.5" />
          新建活动
        </PillButton>
      </AdminHeaderActions>

      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <MonoLabel>ACTIVITIES ({filteredItems.length} / {allItems.length})</MonoLabel>
            <SegmentedControl
              value={statusFilter}
              onChange={setStatusFilter}
              options={[
                { value: 'enabled', label: `上架 (${enabledCount})` },
                { value: 'all', label: `全部 (${allItems.length})` },
                { value: 'disabled', label: `已停用 (${disabledCount})` },
              ]}
            />
          </div>
          <div className="relative w-full sm:w-72">
            <Search className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-ink-faint" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索名称、Key、收益提示或变量名…"
              className="h-9 rounded-full pl-9 text-xs"
            />
          </div>
        </div>

        {selectedIds.length > 0 && (
          <Card className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
            <span className="text-xs font-medium text-ink">
              已选择 <span className="font-mono">{selectedIds.length}</span> 个活动
            </span>
            <div className="flex flex-wrap items-center gap-2">
              <PillButton
                size="sm"
                variant="secondary"
                disabled={bulkStatusMutation.isPending}
                onClick={() => bulkStatusMutation.mutate('enabled')}
              >
                批量启用
              </PillButton>
              <PillButton
                size="sm"
                variant="secondary"
                disabled={bulkStatusMutation.isPending}
                onClick={() => bulkStatusMutation.mutate('disabled')}
              >
                批量停用
              </PillButton>
              <PillButton size="sm" variant="ghost" onClick={() => setSelectedIds([])}>
                取消选择
              </PillButton>
            </div>
          </Card>
        )}

        {activitiesQuery.isLoading ? (
          <AdminListSkeleton rows={4} />
        ) : activitiesQuery.isError ? (
          <AdminErrorCard
            title="无法加载活动列表"
            message={extractApiError(activitiesQuery.error)}
            onRetry={() => activitiesQuery.refetch()}
          />
        ) : filteredItems.length === 0 ? (
          <EmptyState
            icon={<Activity className="size-5" />}
            code="EMPTY ACTIVITIES"
            title={search.trim() ? '未匹配到活动' : '暂无活动配置'}
            description={
              search.trim()
                ? '尝试更换搜索关键词。'
                : '点击「新建活动」配置 YYB 扫码或青龙环境变量/脚本活动。'
            }
            action={
              !search.trim() ? (
                <PillButton size="sm" onClick={openCreate}>
                  新建活动
                </PillButton>
              ) : undefined
            }
          />
        ) : (
          <>
            <Card className="hidden overflow-hidden p-0 md:block">
              <div className="overflow-x-auto">
                <table className="w-full min-w-[1040px] table-fixed text-left text-xs">
                  <thead>
                    <tr className="border-b border-line bg-bg/50 text-ink-muted">
                      <th className="w-10 px-3 py-2.5">
                        <input
                          type="checkbox"
                          checked={allVisibleSelected}
                          onChange={toggleSelectAllVisible}
                          aria-label="全选当前列表"
                        />
                      </th>
                      <th className="w-[22%] px-3 py-2.5 font-medium">活动名称 / Key</th>
                      <th className="w-[20%] px-3 py-2.5 font-medium">类型与节点</th>
                      <th className="w-[9%] px-3 py-2.5 font-medium">费用 (PTS)</th>
                      <th className="w-[10%] px-3 py-2.5 font-medium">报名 / 截止</th>
                      <th className="w-[96px] px-3 py-2.5 font-medium">状态</th>
                      <th className="w-[280px] px-3 py-2.5 text-right font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {filteredItems.map((item) => {
                      const ep = item.endpoint_id ? endpointMap.get(item.endpoint_id) : undefined
                      const qlEp = item.ql_endpoint_id ? endpointMap.get(item.ql_endpoint_id) : undefined
                      const panelLabel = qlEp?.kind === 'daidai' ? '呆呆' : '青龙'
                      const envText = (item.env_name || '').trim()
                      const isYyb = item.channel === 'yyb' || item.bind_type === 'yyb_qr'
                      const modeShort = isYyb
                        ? item.ql_endpoint_id && envText
                          ? `YYB扫码 → ${panelLabel} ${item.ql_sync_mode === 'task' ? 'TASK' : item.ql_sync_mode === 'env' ? 'ENV' : 'CONFIG'}`
                          : 'YYB扫码'
                        : item.bind_type === 'config'
                          ? '青龙 CONFIG'
                          : '青龙 ENV'
                      return (
                        <tr key={item.id} className="hover:bg-black/[0.012]">
                          <td className="px-3 py-2.5">
                            <input
                              type="checkbox"
                              checked={selectedIds.includes(item.id)}
                              onChange={() => toggleSelect(item.id)}
                              aria-label={`选择 ${item.name}`}
                            />
                          </td>
                          <td className="min-w-0 overflow-hidden px-3 py-2.5">
                            <div className="flex min-w-0 items-center gap-1.5">
                              {item.featured && <Star className="size-3 shrink-0 text-amber fill-amber" />}
                              <span
                                className="min-w-0 truncate text-sm font-medium text-ink"
                                title={item.name}
                              >
                                {item.name}
                              </span>
                              {item.min_vip_level > 0 && (
                                <Badge tone="amber" className="shrink-0 px-1.5 py-0 text-[9px]">
                                  VIP{item.min_vip_level}+
                                </Badge>
                              )}
                            </div>
                            <div className="mt-0.5 flex min-w-0 items-center gap-1.5">
                              <span
                                className="min-w-0 truncate font-mono text-[11px] text-ink-faint"
                                title={item.project_key}
                              >
                                {item.project_key}
                              </span>
                              {item.reward_hint && (
                                <Badge
                                  tone="amber"
                                  className="max-w-[140px] shrink-0 truncate px-1.5 py-0 text-[9px]"
                                  title={`收益：${item.reward_hint}`}
                                >
                                  收益 {item.reward_hint}
                                </Badge>
                              )}
                              {item.mini_program_link && (
                                <button
                                  type="button"
                                  title={item.mini_program_link}
                                  onClick={async () => {
                                    const res = await copyText(item.mini_program_link || '')
                                    if (res.ok) {
                                      setCopiedMiniId(item.id)
                                      window.setTimeout(() => setCopiedMiniId(null), 1600)
                                      push('已复制小程序链接', 'sage')
                                    } else {
                                      push('复制失败，请手动复制', 'amber')
                                    }
                                  }}
                                  className="inline-flex shrink-0 items-center gap-1 rounded-full border border-line bg-bg/70 px-1.5 py-0.5 font-mono text-[9px] text-ink-muted hover:text-ink cursor-pointer"
                                >
                                  {copiedMiniId === item.id ? (
                                    <Check className="size-2.5 text-sage" />
                                  ) : (
                                    <Copy className="size-2.5" />
                                  )}
                                  小程序
                                </button>
                              )}
                            </div>
                          </td>
                          <td className="min-w-0 overflow-hidden px-3 py-2.5">
                            <div className="flex min-w-0 items-center gap-1.5">
                              <Badge
                                tone="violet"
                                className="max-w-full shrink-0 truncate px-2 py-0 text-[10px]"
                                title={modeLabel(item)}
                              >
                                {modeShort}
                              </Badge>
                            </div>
                            <div
                              className="mt-0.5 truncate font-mono text-[10px] text-ink-muted"
                              title={`${ep ? ep.name : item.endpoint_id ? `Node#${item.endpoint_id}` : '未绑定主端点'}${envText ? ` · ${envText}` : ''}`}
                            >
                              {ep ? ep.name : item.endpoint_id ? `Node#${item.endpoint_id}` : '未绑定主端点'}
                              {envText ? ` · ${envText}` : ''}
                            </div>
                          </td>
                          <td className="min-w-0 overflow-hidden px-3 py-2.5 font-mono tabular-nums">
                            <div className="truncate text-ink">{formatPoints(item.points_cost)}</div>
                            <div className="truncate text-[10px] text-ink-faint">
                              插队 {formatPoints(item.priority_cost)}
                            </div>
                          </td>
                          <td className="min-w-0 overflow-hidden px-3 py-2.5 font-mono text-ink-muted">
                            <div className="truncate">已报名 {item.enrolled_count}</div>
                            <div className="truncate text-[10px] text-ink-faint">
                              {item.deadline_at ? formatTimeShort(item.deadline_at) : '长期'}
                            </div>
                          </td>
                          <td className="w-[96px] px-3 py-2.5 whitespace-nowrap">
                            <StatusBadge status={item.status} />
                          </td>
                          <td className="w-[280px] px-3 py-2.5 whitespace-nowrap">
                            <div className="flex flex-nowrap items-center justify-end gap-1.5 whitespace-nowrap">
                              {item.ql_sync_mode === 'task' && item.ql_endpoint_id && (
                                <PillButton
                                  size="sm"
                                  variant="secondary"
                                  className="shrink-0 whitespace-nowrap px-2 text-[11px]"
                                  disabled={runTaskMutation.isPending}
                                  onClick={() => runTaskMutation.mutate(item.id)}
                                  title="同步最新已选账号到面板前置脚本并立即触发运行一次"
                                >
                                  <Play className="size-3" />
                                  运行
                                </PillButton>
                              )}
                              <PillButton
                                size="sm"
                                variant="secondary"
                                className="shrink-0 whitespace-nowrap px-2 text-[11px]"
                                onClick={() => setEnrollmentsTarget(item)}
                              >
                                <Users className="size-3" />
                                名单
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant="secondary"
                                className="shrink-0 whitespace-nowrap px-2 text-[11px]"
                                onClick={() => openEdit(item)}
                              >
                                <Edit3 className="size-3" />
                                编辑
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant="danger"
                                className="shrink-0 whitespace-nowrap px-2 text-[11px]"
                                disabled={deleteMutation.isPending}
                                onClick={() => {
                                  if (item.enrolled_count > 0) {
                                    push(
                                      `当前有 ${item.enrolled_count} 人报名中，禁止物理删除，请改为「停用」`,
                                      'amber',
                                    )
                                    return
                                  }
                                  if (window.confirm(`确定删除活动「${item.name}」？此操作不可撤销。`)) {
                                    deleteMutation.mutate(item.id)
                                  }
                                }}
                              >
                                <Trash2 className="size-3" />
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
              {filteredItems.map((item) => (
                <Card key={item.id} className="p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <input
                          type="checkbox"
                          checked={selectedIds.includes(item.id)}
                          onChange={() => toggleSelect(item.id)}
                          aria-label={`选择 ${item.name}`}
                        />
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
                    <Badge tone="violet">{modeLabel(item)}</Badge>
                    {item.min_vip_level > 0 && <Badge tone="amber">VIP{item.min_vip_level}+</Badge>}
                    {item.reward_hint && <Badge tone="amber">收益提示：{item.reward_hint}</Badge>}
                    {item.mini_program_link && (
                      <button
                        type="button"
                        title={item.mini_program_link}
                        onClick={async () => {
                          const res = await copyText(item.mini_program_link || '')
                          if (res.ok) {
                            setCopiedMiniId(item.id)
                            window.setTimeout(() => setCopiedMiniId(null), 1600)
                            push('已复制小程序链接', 'sage')
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded-full border border-line bg-bg/70 px-2 py-0.5 font-mono text-[10px] text-ink-muted hover:text-ink cursor-pointer"
                      >
                        {copiedMiniId === item.id ? (
                          <Check className="size-3 text-sage" />
                        ) : (
                          <Copy className="size-3" />
                        )}
                        复制小程序链接
                      </button>
                    )}
                  </div>
                  <div className="mt-2.5 flex items-center justify-between font-mono text-xs text-ink-muted">
                    <span>
                      {formatPoints(item.points_cost)} / 插队 {formatPoints(item.priority_cost)} PTS
                    </span>
                    <span>已报名 {item.enrolled_count}</span>
                  </div>
                  <div className="mt-3 flex justify-end gap-2">
                    <PillButton
                      size="sm"
                      variant="secondary"
                      onClick={() => setEnrollmentsTarget(item)}
                    >
                      名单
                    </PillButton>
                    <PillButton size="sm" variant="secondary" onClick={() => openEdit(item)}>
                      编辑
                    </PillButton>
                    <PillButton
                      size="sm"
                      variant="danger"
                      onClick={() => {
                        if (item.enrolled_count > 0) {
                          push(
                            `当前有 ${item.enrolled_count} 人报名中，禁止物理删除，请改为「停用」`,
                            'amber',
                          )
                          return
                        }
                        if (window.confirm(`确定删除活动「${item.name}」？`)) {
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

      {/* Create / Edit Activity Modal (4-step Stepper) */}
      <AdminModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        eyebrow={editing ? 'EDIT ACTIVITY' : 'NEW ACTIVITY'}
        title={editing ? `编辑活动 · ${editing.name}` : '新建活动'}
        maxWidthClass="max-w-[760px]"
        footer={
          <div className="flex w-full items-center justify-between gap-2">
            <div>
              {modalStep > 0 && (
                <PillButton
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setStepError(null)
                    setModalStep((prev) => Math.max(0, prev - 1))
                  }}
                >
                  上一步
                </PillButton>
              )}
            </div>
            <div className="flex items-center gap-2">
              <PillButton variant="secondary" size="sm" onClick={() => setModalOpen(false)}>
                取消
              </PillButton>
              {modalStep < 3 ? (
                <PillButton size="sm" onClick={handleNextStep}>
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
        <div className="flex flex-col gap-3.5">
          {stepError && (
            <div className="rounded-xl border border-rose/25 bg-rose-soft px-3 py-2 text-xs text-rose">
              {stepError}
            </div>
          )}

          <Stepper
            step={modalStep}
            onStepChange={(next) => {
              setStepError(null)
              setModalStep(next)
            }}
          >
            <Step title="基础信息" description="标识与描述">
              <div className="flex flex-col gap-3.5">
                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <FieldLabel
                      label="活动标识 (project_key)"
                      hint={editing ? '保存后不可修改' : '系统内部关联用，小写英文/数字/下划线'}
                      required={!editing}
                    />
                    <Input
                      value={projectKey}
                      disabled={Boolean(editing)}
                      onChange={(e) => setProjectKey(e.target.value)}
                      placeholder="请输入唯一英文标识（如 qinglong_daily），保存后不可修改"
                      className={editing ? 'bg-bg/80 text-ink-muted cursor-not-allowed font-mono' : 'font-mono'}
                    />
                  </div>
                  <div>
                    <FieldLabel label="活动名称" required />
                    <Input
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="请输入活动名称"
                    />
                  </div>
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <FieldLabel label="分类 (category)" />
                    <Input
                      value={category}
                      onChange={(e) => setCategory(e.target.value)}
                      placeholder="例如：daily"
                    />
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

                <div>
                  <FieldLabel
                    label="小程序链接（可选）"
                    hint="微信内难搜的小程序可填此处供朋友复制打开（支持多行，每行一个，≤1000字）"
                  />
                  <textarea
                    rows={2}
                    maxLength={1000}
                    className={`${ADMIN_TEXTAREA_CLASS} font-mono text-xs`}
                    value={miniProgramLink}
                    onChange={(e) => setMiniProgramLink(e.target.value)}
                    placeholder="#小程序://ioiMALL/73YBI8s51wg6BNw"
                  />
                </div>
              </div>
            </Step>

            <Step title="执行与节点" description="通道与变量">
              <div className="flex flex-col gap-3.5">
                <div>
                  <FieldLabel label="活动类型 / 执行方式" required />
                  <select
                    className={ADMIN_SELECT_CLASS}
                    value={mode}
                    onChange={(e) => handleModeChange(e.target.value as ActivityMode)}
                  >
                    <option value="yyb_qr">YYB扫码（应用宝 · yyb_qr）</option>
                    <option value="ql_env">青龙环境变量（env · /open/envs）</option>
                    <option value="ql_config">青龙配置文件（config · config.sh）</option>
                  </select>
                </div>

                {endpointFallbackNotice && (
                  <div className="rounded-xl border border-amber/25 bg-amber-soft px-3 py-2 text-[11px] text-amber">
                    {endpointFallbackNotice}
                  </div>
                )}

                {primaryEndpoints.filter((ep) => ep.enabled).length === 0 && (
                  <div className="rounded-xl border border-amber/25 bg-amber-soft px-3 py-2 text-[11px] text-amber">
                    暂无可用{mode === 'yyb_qr' ? ' YYB ' : '青龙'}节点，请先到服务节点配置/启用。
                  </div>
                )}

                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <FieldLabel
                      label={mode === 'yyb_qr' ? '主 YYB 端点' : '青龙节点'}
                      hint="默认选中首个在线节点"
                      required={mode !== 'yyb_qr'}
                    />
                    <select
                      className={ADMIN_SELECT_CLASS}
                      value={endpointId}
                      onChange={(e) => setEndpointId(e.target.value)}
                    >
                      <option value="">
                        {primaryEndpoints.length === 0
                          ? '暂无可用节点'
                          : mode === 'yyb_qr'
                            ? '请选择 YYB 节点'
                            : '请选择青龙节点'}
                      </option>
                      {primaryEndpoints.map((ep) => (
                        <option key={ep.id} value={String(ep.id)}>
                          #{ep.id} · {ep.name} ({ep.status})
                        </option>
                      ))}
                    </select>
                  </div>

                  {mode === 'yyb_qr' ? (
                    <div>
                      <FieldLabel
                        label="同步青龙节点（可选）"
                        hint="选择后报名/取消自动同步账号"
                      />
                      <select
                        className={ADMIN_SELECT_CLASS}
                        value={qlEndpointId}
                        onChange={(e) => setQlEndpointId(e.target.value)}
                      >
                        <option value="">不同步</option>
                        {syncPanelEndpoints.map((ep) => (
                          <option key={ep.id} value={String(ep.id)}>
                            #{ep.id} · {ep.name} [{ep.kind === 'daidai' ? '呆呆' : '青龙'}] ({ep.status})
                          </option>
                        ))}
                      </select>
                    </div>
                  ) : (
                    <div>
                      <div className="mb-1 flex items-center justify-between gap-2">
                        <FieldLabel
                          label={mode === 'ql_env' ? '环境变量名 (env_name)' : 'config.sh 变量名 (env_name)'}
                          hint={editing && !envNameUnlocked ? '已锁定，防止误改' : undefined}
                          required={!editing || envNameUnlocked}
                        />
                        {editing && !envNameUnlocked && (
                          <button
                            type="button"
                            className="text-[11px] font-medium text-amber hover:underline cursor-pointer"
                            onClick={() => {
                              if (window.confirm('修改变量名可能影响已有青龙配置映射，确认解锁编辑？')) {
                                setEnvNameUnlocked(true)
                              }
                            }}
                          >
                            解锁修改
                          </button>
                        )}
                      </div>
                      <Input
                        value={envName}
                        disabled={Boolean(editing) && !envNameUnlocked}
                        onChange={(e) => setEnvName(e.target.value)}
                        placeholder="输入与脚本完全一致的变量名（如 ANTACNY_WXID）"
                        className={
                          editing && !envNameUnlocked
                            ? 'bg-bg/80 text-ink-muted cursor-not-allowed font-mono'
                            : 'font-mono'
                        }
                      />
                      <p className="mt-1 text-[10px] leading-relaxed text-ink-faint">
                        必须与青龙脚本/config.sh 中读取的变量名完全一致（区分大小写），不要自行添加前缀或改大小写。
                      </p>
                    </div>
                  )}
                </div>

                {mode === 'yyb_qr' && qlEndpointId && (
                  <div className="flex flex-col gap-3">
                    {syncPanelEndpoints.find((ep) => String(ep.id) === qlEndpointId)?.status === 'standby' && (
                      <div className="rounded-xl border border-amber/25 bg-amber-soft px-3 py-2 text-[11px] text-amber">
                        当前所选同步青龙节点处于 STANDBY 状态，建议先前往「服务节点」测连激活。
                      </div>
                    )}

                    <div className="grid gap-3 sm:grid-cols-2">
                      <div>
                        <FieldLabel label="同步写入方式" required />
                        <select
                          className={ADMIN_SELECT_CLASS}
                          value={qlSyncMode}
                          onChange={(e) => {
                            const next = e.target.value as QlSyncMode
                            setQlSyncMode(next)
                            if (next !== 'task') {
                              setHooksOpen(false)
                            }
                          }}
                        >
                          <option value="config">配置文件（config.sh / config）</option>
                          <option value="env">环境变量（env）</option>
                          <option value="task">执行前任务命令（task）</option>
                        </select>
                      </div>

                      {qlSyncMode === 'task' ? (
                        <div>
                          <div className="mb-1 flex items-center justify-between gap-2">
                            <FieldLabel
                              label="任务命令口令"
                              hint={editing && !envNameUnlocked ? '已锁定，防止误改' : undefined}
                              required={!editing || envNameUnlocked}
                            />
                            {editing && !envNameUnlocked && (
                              <button
                                type="button"
                                className="text-[11px] font-medium text-amber hover:underline cursor-pointer"
                                onClick={() => {
                                  if (window.confirm('修改任务命令口令可能影响已有任务绑定，确认解锁编辑？')) {
                                    setEnvNameUnlocked(true)
                                  }
                                }}
                              >
                                解锁修改
                              </button>
                            )}
                          </div>
                          <Input
                            value={envName}
                            disabled={Boolean(editing) && !envNameUnlocked}
                            onChange={(e) => setEnvName(e.target.value)}
                            placeholder="task lcmovie_YYB-GO-Script-i_main/wx-script/lxxf.py"
                            className={
                              editing && !envNameUnlocked
                                ? 'bg-bg/80 text-ink-muted cursor-not-allowed font-mono'
                                : 'font-mono'
                            }
                          />
                          <p className="mt-1 text-[10px] leading-relaxed text-ink-faint">
                            用于执行前绑定具体青龙任务命令；支持按活动占位符替换。可用{' '}
                            <code className="font-mono">{'{project_key}'}</code>、
                            <code className="font-mono">{'{env_name}'}</code>、
                            <code className="font-mono">{'{yyb_account_ref}'}</code>。
                          </p>
                        </div>
                      ) : (
                        <div>
                          <div className="mb-1 flex items-center justify-between gap-2">
                            <FieldLabel
                              label="同步变量名 (env_name)"
                              hint={editing && !envNameUnlocked ? '已锁定，防止误改' : undefined}
                              required={!editing || envNameUnlocked}
                            />
                            {editing && !envNameUnlocked && (
                              <button
                                type="button"
                                className="text-[11px] font-medium text-amber hover:underline cursor-pointer"
                                onClick={() => {
                                  if (window.confirm('修改变量名可能影响已有青龙配置映射，确认解锁编辑？')) {
                                    setEnvNameUnlocked(true)
                                  }
                                }}
                              >
                                解锁修改
                              </button>
                            )}
                          </div>
                          <Input
                            value={envName}
                            disabled={Boolean(editing) && !envNameUnlocked}
                            onChange={(e) => setEnvName(e.target.value)}
                            placeholder="输入与脚本完全一致的变量名（如 ANTACNY_WXID）"
                            className={
                              editing && !envNameUnlocked
                                ? 'bg-bg/80 text-ink-muted cursor-not-allowed font-mono'
                                : 'font-mono'
                            }
                          />
                          <p className="mt-1 text-[10px] leading-relaxed text-ink-faint">
                            {qlSyncMode === 'config'
                              ? '直接写入青龙 config.sh，变量名需与脚本读取完全一致（区分大小写）。'
                              : '直接创建/更新青龙环境变量，变量名需与脚本读取完全一致（区分大小写）。'}
                          </p>
                        </div>
                      )}
                    </div>

                    {qlSyncMode === 'task' && (
                      <div className="flex flex-col gap-3">
                        <div className="rounded-2xl border border-line bg-bg/55 p-3">
                          <div className="grid gap-3 sm:grid-cols-2">
                            <div>
                              <FieldLabel label="账号注入变量名" required />
                              <div className="flex gap-2">
                                <select
                                  className={`${ADMIN_SELECT_CLASS} w-[132px] shrink-0`}
                                  value={injectVarPreset}
                                  onChange={(e) => {
                                    const p = e.target.value as 'YYB_SERVER' | 'custom'
                                    setInjectVarPreset(p)
                                    if (p === 'YYB_SERVER') {
                                      setInjectVarName('YYB_SERVER')
                                      setInjectFormat('server_lines')
                                    } else {
                                      if (injectVarName === 'YYB_SERVER') setInjectVarName('')
                                      setInjectFormat('at')
                                    }
                                  }}
                                >
                                  <option value="YYB_SERVER">YYB_SERVER</option>
                                  <option value="custom">自定义</option>
                                </select>
                                {injectVarPreset === 'custom' ? (
                                  <Input
                                    value={injectVarName}
                                    onChange={(e) => setInjectVarName(e.target.value)}
                                    placeholder="如 antacny_wxid"
                                    className="font-mono"
                                  />
                                ) : (
                                  <Input
                                    value="YYB_SERVER"
                                    disabled
                                    className="bg-bg/80 font-mono text-ink-muted"
                                  />
                                )}
                              </div>
                            </div>

                            <div>
                              <FieldLabel label="值格式" />
                              <select
                                className={ADMIN_SELECT_CLASS}
                                value={injectFormat}
                                onChange={(e) =>
                                  setInjectFormat(
                                    e.target.value as 'server_lines' | 'at' | 'lines' | 'comma',
                                  )
                                }
                              >
                                <option value="server_lines">每行一个 server@账号标识</option>
                                <option value="at">@ 拼接账号标识</option>
                                <option value="lines">每行一个账号标识</option>
                                <option value="comma">逗号拼接账号标识</option>
                              </select>
                            </div>
                          </div>

                          {injectFormat === 'server_lines' && (
                            <div className="mt-3">
                              <FieldLabel
                                label="Server 前缀（可选）"
                                hint="留空自动读取节点地址"
                              />
                              <Input
                                value={injectServerPrefix}
                                onChange={(e) => setInjectServerPrefix(e.target.value)}
                                placeholder="默认自动取节点地址（如 yyb-go:8000）"
                                className="font-mono"
                              />
                            </div>
                          )}

                          <p className="mt-2 text-[10px] leading-relaxed text-ink-faint">
                            后端自动聚合报名勾选的有效账号并同 shell 注入，退出即失效、不污染全局 config.sh；
                            全局 <code className="font-mono">YYB_API_KEY</code> / <code className="font-mono">TTOCR_APPKEY</code> / 通知参数请在青龙环境变量统一配置。
                          </p>
                        </div>

                        <div className="rounded-2xl border border-line bg-bg/55 p-3">
                          <button
                            type="button"
                            onClick={() => setHooksOpen((prev) => !prev)}
                            className="flex w-full items-center justify-between gap-2 text-left text-xs font-medium text-ink cursor-pointer"
                          >
                            <span className="inline-flex items-center gap-1.5">
                              {hooksOpen ? (
                                <ChevronDown className="size-3.5 text-ink-muted" />
                              ) : (
                                <ChevronRight className="size-3.5 text-ink-muted" />
                              )}
                              高级：附加前置 / 后置命令（可选）
                            </span>
                            <span className="font-mono text-[10px] text-ink-faint">
                              {preRunCommand.trim() || postRunCommand.trim() ? '已配置' : '默认留空'}
                            </span>
                          </button>

                          {hooksOpen && (
                            <div className="mt-3 flex flex-col gap-3 border-t border-line pt-3">
                              <div>
                                <FieldLabel
                                  label="附加前置命令（同 shell 执行）"
                                  hint={`${preRunCommand.length}/2000`}
                                />
                                <textarea
                                  rows={2}
                                  maxLength={2000}
                                  className={`${ADMIN_TEXTAREA_CLASS} font-mono text-xs`}
                                  value={preRunCommand}
                                  onChange={(e) => setPreRunCommand(e.target.value)}
                                  placeholder="普通活动留空即可；仅改文件等特殊场景使用"
                                />
                              </div>

                              <div>
                                <FieldLabel
                                  label="附加后置恢复命令"
                                  hint={`${postRunCommand.length}/2000`}
                                />
                                <textarea
                                  rows={2}
                                  maxLength={2000}
                                  className={`${ADMIN_TEXTAREA_CLASS} font-mono text-xs`}
                                  value={postRunCommand}
                                  onChange={(e) => setPostRunCommand(e.target.value)}
                                  placeholder="仅在前置命令修改文件时用于恢复"
                                />
                              </div>

                              <label className="inline-flex items-center gap-2 text-xs text-ink cursor-pointer">
                                <input
                                  type="checkbox"
                                  checked={preRunFailAbort}
                                  onChange={(e) => setPreRunFailAbort(e.target.checked)}
                                />
                                前置命令失败时中止主任务
                              </label>
                            </div>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </Step>

            <Step title="费用门槛" description="积分与等级">
              <div className="grid gap-3 sm:grid-cols-3">
                <div>
                  <FieldLabel label="报名费用（分）" />
                  <Input
                    type="number"
                    min={0}
                    value={pointsCost}
                    onChange={(e) => setPointsCost(e.target.value)}
                  />
                  <p className="mt-1 font-mono text-[10px] text-ink-faint">
                    {formatPoints(Number(pointsCost) || 0)} PTS（会员享折扣）
                  </p>
                </div>
                <div>
                  <FieldLabel label="优先插队费（分）" hint="原价不打折" />
                  <Input
                    type="number"
                    min={0}
                    value={priorityCost}
                    onChange={(e) => setPriorityCost(e.target.value)}
                  />
                  <p className="mt-1 font-mono text-[10px] text-ink-faint">
                    {formatPoints(Number(priorityCost) || 0)} PTS · 提升调度优先级
                  </p>
                </div>
                <div>
                  <FieldLabel label="最低 VIP 等级" />
                  <select
                    className={ADMIN_SELECT_CLASS}
                    value={minVipLevel}
                    onChange={(e) => setMinVipLevel(e.target.value)}
                  >
                    <option value="0">0 · 普通会员 (MEMBER)</option>
                    <option value="1">1 · 黄金会员 (PRO)</option>
                    <option value="2">2 · 至尊会员 (SUPREME)</option>
                  </select>
                </div>
              </div>
            </Step>

            <Step title="规则摘要" description="时间与确认">
              <div className="flex flex-col gap-3.5">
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
                        清空截止时间
                      </label>
                    )}
                  </div>
                  <div>
                    <FieldLabel label="状态" />
                    <select
                      className={ADMIN_SELECT_CLASS}
                      value={status}
                      onChange={(e) => setStatus(e.target.value as 'enabled' | 'disabled')}
                    >
                      <option value="enabled">enabled (上架)</option>
                      <option value="disabled">disabled (停用)</option>
                    </select>
                  </div>
                </div>

                <div className="grid gap-3 sm:grid-cols-2">
                  <div>
                    <FieldLabel label="收益提示 (reward_hint)" hint="展示于活动卡片琥珀徽章" />
                    <Input
                      value={rewardHint}
                      onChange={(e) => setRewardHint(e.target.value)}
                      placeholder="例如 999足金小金羊"
                    />
                  </div>
                  <div>
                    <FieldLabel
                      label="运行时间提示 (schedule_hint)"
                      hint="仅作展示文本，不解析为 cron"
                    />
                    <Input
                      value={scheduleHint}
                      onChange={(e) => setScheduleHint(e.target.value)}
                      placeholder="DAILY 08:30 / 08:57,18:57"
                    />
                  </div>
                </div>

                <div className="rounded-2xl border border-line bg-bg/65 p-3.5 text-xs">
                  <div className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                    配置摘要
                  </div>
                  <div className="grid gap-1.5 sm:grid-cols-2 text-ink-muted">
                    <div>名称：<span className="font-medium text-ink">{name || '—'}</span></div>
                    <div>标识：<span className="font-mono text-ink">{projectKey || '—'}</span></div>
                    <div>
                      类型：
                      <span className="font-medium text-ink">
                        {mode === 'yyb_qr'
                          ? qlEndpointId
                            ? `YYB扫码 → 青龙 ${qlSyncMode}`
                            : 'YYB扫码'
                          : mode === 'ql_env'
                            ? '青龙环境变量 (env)'
                            : '青龙配置文件 (config)'}
                      </span>
                    </div>
                    <div>
                      {mode === 'yyb_qr' && qlEndpointId && qlSyncMode === 'task' ? '任务命令口令：' : '变量名：'}
                      <span className="font-mono text-ink">{envName || '—'}</span>
                    </div>
                    <div>
                      费用：
                      <span className="font-mono text-ink">
                        {formatPoints(Number(pointsCost) || 0)} / 插队 {formatPoints(Number(priorityCost) || 0)} PTS
                      </span>
                    </div>
                    <div>状态：<span className="font-medium text-ink">{status === 'enabled' ? '上架' : '停用'}</span></div>
                    {mode === 'yyb_qr' && qlEndpointId && qlSyncMode === 'task' && (
                      <div className="sm:col-span-2">
                        附加命令：
                        <span className="font-mono text-ink">
                          {preRunCommand.trim() || postRunCommand.trim()
                            ? `前置 ${preRunCommand.trim() ? '已配置' : '无'} / 后置 ${postRunCommand.trim() ? '已配置' : '无'}${preRunFailAbort ? '（失败中止）' : ''}`
                            : '未配置'}
                        </span>
                      </div>
                    )}
                  </div>
                </div>
              </div>
            </Step>
          </Stepper>
        </div>
      </AdminModal>

      {/* Enrollments List Modal */}
      <AdminModal
        open={Boolean(enrollmentsTarget)}
        onClose={() => setEnrollmentsTarget(null)}
        eyebrow="ENROLLMENTS"
        title={
          enrollmentsTarget
            ? `报名名单 · ${enrollmentsTarget.name}`
            : '报名名单'
        }
        maxWidthClass="max-w-3xl"
        footer={
          <PillButton variant="secondary" size="sm" onClick={() => setEnrollmentsTarget(null)}>
            关闭
          </PillButton>
        }
      >
        {enrollmentsQuery.isLoading ? (
          <AdminListSkeleton rows={3} />
        ) : enrollmentsQuery.isError ? (
          <AdminErrorCard
            title="加载名单失败"
            message={extractApiError(enrollmentsQuery.error)}
            onRetry={() => enrollmentsQuery.refetch()}
          />
        ) : (enrollmentsQuery.data?.items.length ?? 0) === 0 ? (
          <div className="py-8 text-center text-xs text-ink-muted">暂无报名记录</div>
        ) : (
          <div className="flex flex-col gap-3">
            <div className="font-mono text-xs text-ink-muted">
              当前报名中：{enrollmentsQuery.data?.enrolled_count ?? 0} 人（按 priority_weight 降序）
            </div>
            <div className="overflow-x-auto rounded-2xl border border-line">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-line bg-bg/60 text-ink-muted">
                    <th className="px-3 py-2 font-medium">用户</th>
                    <th className="px-3 py-2 font-medium">绑定账号</th>
                    <th className="px-3 py-2 font-medium">状态</th>
                    <th className="px-3 py-2 font-medium">优先级</th>
                    <th className="px-3 py-2 font-medium">实付 / 插队</th>
                    <th className="px-3 py-2 font-medium">更新时间</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {enrollmentsQuery.data?.items.map((row) => (
                    <tr key={row.id}>
                      <td className="px-3 py-2">
                        <div className="font-medium text-ink">
                          {row.user_nickname || row.user_email}
                        </div>
                        <div className="font-mono text-[11px] text-ink-faint">
                          {maskSensitive ? maskIdentifier(row.user_email, true) : row.user_email}
                        </div>
                      </td>
                      <td className="px-3 py-2 font-mono text-[11px] text-ink-muted">
                        {(() => {
                          const labels =
                            row.bound_account_labels && row.bound_account_labels.length > 0
                              ? row.bound_account_labels
                              : row.bound_account_label
                                ? [row.bound_account_label]
                                : []
                          if (labels.length === 0) return '—'
                          return (
                            <div className="flex flex-col gap-0.5">
                              {labels.map((lbl, i) => (
                                <span key={i}>{maskSensitiveText(lbl, maskSensitive)}</span>
                              ))}
                            </div>
                          )
                        })()}
                      </td>
                      <td className="px-3 py-2">
                        <Badge tone={row.status === 'enrolled' ? 'sage' : 'neutral'}>
                          {row.status}
                        </Badge>
                      </td>
                      <td className="px-3 py-2 font-mono">
                        {row.priority_weight > 0 ? (
                          <Badge tone="amber">P{row.priority_weight}</Badge>
                        ) : (
                          '0'
                        )}
                      </td>
                      <td className="px-3 py-2 font-mono tabular-nums">
                        {formatPoints(row.points_cost)} / {formatPoints(row.priority_cost)} PTS
                      </td>
                      <td className="px-3 py-2 font-mono text-[11px] text-ink-faint">
                        {formatTimeShort(row.updated_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </AdminModal>
    </>
  )
}
