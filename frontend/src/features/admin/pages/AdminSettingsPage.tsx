import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Archive, Coins, Download, HardDrive, Mail, Save, Send, Settings, ShieldCheck, Upload } from 'lucide-react'
import {
  adminCreateAnnouncement,
  adminGetSettings,
  adminGetSmtpConfig,
  adminListAnnouncements,
  adminListBackups,
  adminTestSmtpConfig,
  adminUpdateAnnouncement,
  adminUpdateSettings,
  adminUpdateSmtpConfig,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { getStoredToken, setStoredToken } from '@/lib/auth'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  FieldLabel,
} from '@/features/admin/components/AdminPrimitives'

type SettingKind =
  | 'string'
  | 'int'
  | 'pos_int'
  | 'bps'
  | 'mult'
  | 'int_array'
  | 'signed_int_array'

interface SettingFieldDef {
  key: string
  label: string
  kind: SettingKind
  hint?: string
}

const SETTING_GROUPS: ReadonlyArray<{
  eyebrow: string
  title: string
  fields: ReadonlyArray<SettingFieldDef>
}> = [
  {
    eyebrow: 'SITE IDENTITY',
    title: '站点基础信息',
    fields: [
      { key: 'site_name', label: '站点名称 (site_name)', kind: 'string' },
      { key: 'tagline', label: '站点标语 (tagline)', kind: 'string' },
    ],
  },
  {
    eyebrow: 'CHECKIN ECONOMY',
    title: '签到奖励与惊喜池',
    fields: [
      {
        key: 'checkin_base_reward',
        label: '每日基础签到奖励 (分)',
        kind: 'int',
        hint: '>= 0 整数，100 = 1.00 PTS',
      },
      {
        key: 'checkin_streak_bonuses',
        label: '连续签到阶梯奖励数组 (分)',
        kind: 'int_array',
        hint: '英文逗号分隔非负整数，如 0, 0, 20, 30, 50, 80, 120',
      },
      {
        key: 'checkin_surprise_pool',
        label: '惊喜签到奖励池 (分，允许负数与 0)',
        kind: 'signed_int_array',
        hint: '英文逗号分隔整数，如 -50, -35, 0, 35, 50, 70（扣分按余额兜底不为负）',
      },
      {
        key: 'default_user_slots',
        label: '新用户默认基础车位',
        kind: 'int',
        hint: '>= 0 整数，默认 2',
      },
    ],
  },
  {
    eyebrow: 'LUCKY FLIP',
    title: '幸运翻牌规则',
    fields: [
      { key: 'lucky_flip_daily_limit', label: '普通会员每日翻牌次数', kind: 'int', hint: '>= 0，默认 3' },
      { key: 'vip1_flip_daily_limit', label: 'PRO (VIP1) 每日翻牌次数', kind: 'int', hint: '>= 0，默认 4' },
      { key: 'vip2_flip_daily_limit', label: 'SUPREME (VIP2) 每日翻牌次数', kind: 'int', hint: '>= 0，默认 5' },
      {
        key: 'lucky_flip_cooldown_seconds',
        label: '冷却时间 (秒)',
        kind: 'int',
        hint: '>= 0，默认 30',
      },
      {
        key: 'lucky_flip_max_single_reward',
        label: '单次最大奖励 (分)',
        kind: 'int',
        hint: '>= 0',
      },
      {
        key: 'lucky_flip_daily_cap',
        label: '每日总收益上限 (分)',
        kind: 'int',
        hint: '>= 0，默认 300',
      },
    ],
  },
  {
    eyebrow: 'VIP & SLOTS',
    title: 'VIP1 / VIP2 权益参数（价格与天数以「商品与订单」页为准）',
    fields: [
      { key: 'vip1_slots', label: 'VIP1 赠送车位', kind: 'int', hint: '>= 0，默认 3' },
      { key: 'vip1_pay_bps', label: 'VIP1 报名折扣基点 (9500 = 95折实付95%)', kind: 'bps', hint: '100 ~ 10000' },
      { key: 'vip1_signin_mult', label: 'VIP1 签到倍率', kind: 'mult', hint: '1.0 ~ 10.0，默认 1.3' },
      { key: 'vip2_slots', label: 'VIP2 赠送车位', kind: 'int', hint: '>= 0，默认 10' },
      { key: 'vip2_pay_bps', label: 'VIP2 报名折扣基点 (9000 = 9折实付90%)', kind: 'bps', hint: '100 ~ 10000' },
      { key: 'vip2_signin_mult', label: 'VIP2 签到倍率', kind: 'mult', hint: '1.0 ~ 10.0，默认 1.6' },
    ],
  },
]

const ADMISSION_KEYS = new Set([
  'invite_code_required',
  'email_domain_mode',
  'email_domain_whitelist',
  'email_domain_blacklist',
  'register_bonus_enabled',
  'register_bonus_points',
])

const SMTP_KEYS = new Set([
  'smtp_enabled',
  'smtp_host',
  'smtp_port',
  'smtp_security',
  'smtp_username',
  'smtp_password_enc',
  'smtp_from_email',
  'smtp_from_name',
])

const MANAGED_BY_PRODUCTS_KEYS = new Set([
  'vip1_price',
  'vip1_days',
  'vip2_price',
  'vip2_days',
  'slot_price',
])

const KNOWN_KEYS = new Set([
  ...SETTING_GROUPS.flatMap((g) => g.fields.map((f) => f.key)),
  ...ADMISSION_KEYS,
  ...SMTP_KEYS,
  ...MANAGED_BY_PRODUCTS_KEYS,
])

function formatSettingForInput(key: string, rawValue: string): string {
  if (key === 'checkin_streak_bonuses' || key === 'checkin_surprise_pool') {
    try {
      const parsed = JSON.parse(rawValue)
      if (Array.isArray(parsed)) return parsed.join(', ')
    } catch {
      // Fall back to raw string
    }
  }
  return rawValue
}

function parseIntArrayInput(raw: string, allowNegative = false): number[] | string {
  const cleaned = raw.trim().replace(/^\[|\]$/g, '')
  if (!cleaned) return '数组不能为空，至少包含一个整数'
  const parts = cleaned
    .split(/[\s,，]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (parts.length === 0) return '数组不能为空'
  const pattern = allowNegative ? /^-?\d+$/ : /^\d+$/
  const result: number[] = []
  for (const part of parts) {
    if (!pattern.test(part)) {
      return allowNegative
        ? `非法整数项 "${part}"，仅允许整数（可含负号）`
        : `非法整数项 "${part}"，仅允许非负整数`
    }
    const num = Number(part)
    if (!Number.isSafeInteger(num) || (!allowNegative && num < 0)) {
      return `数值 "${part}" 超出有效整数范围`
    }
    result.push(num)
  }
  return result
}

export function AdminSettingsPage() {
  return (
    <AdminLayout
      title="系统参数"
      description="配置站点名称、签到与惊喜池、幸运翻牌限制以及 VIP1 / VIP2 / 车位经济参数。"
    >
      <AdminSettingsContent />
    </AdminLayout>
  )
}

type SettingsTab = 'basic' | 'admission' | 'economy' | 'email' | 'backup'

const SETTINGS_TABS: ReadonlyArray<{ value: SettingsTab; label: string; icon: React.ReactNode }> = [
  { value: 'basic', label: '基础', icon: <Settings className="size-3.5" /> },
  { value: 'admission', label: '准入', icon: <ShieldCheck className="size-3.5" /> },
  { value: 'economy', label: '经济', icon: <Coins className="size-3.5" /> },
  { value: 'email', label: '邮件', icon: <Mail className="size-3.5" /> },
  { value: 'backup', label: '备份', icon: <HardDrive className="size-3.5" /> },
]

function AdminSettingsContent() {
  const qc = useQueryClient()
  const { push } = useToast()
  const [activeTab, setActiveTab] = useState<SettingsTab>('basic')
  const [formValues, setFormValues] = useState<Record<string, string>>({})
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})

  const settingsQuery = useQuery({
    queryKey: ['admin-settings'],
    queryFn: async () => unwrapOrThrow(await adminGetSettings()),
  })

  useEffect(() => {
    if (!settingsQuery.data) return
    const next: Record<string, string> = {}
    for (const item of settingsQuery.data.items) {
      next[item.key] = formatSettingForInput(item.key, item.value)
    }
    setFormValues(next)
    setFieldErrors({})
  }, [settingsQuery.data])

  const extraItems = (settingsQuery.data?.items ?? []).filter((item) => !KNOWN_KEYS.has(item.key))

  const validateAndBuildPayload = (
    scope: 'basic' | 'admission' | 'economy',
  ): Record<string, string | number | Array<number>> | null => {
    const errors: Record<string, string> = {}
    const payload: Record<string, string | number | Array<number>> = {}

    const targetGroups =
      scope === 'basic'
        ? SETTING_GROUPS.filter((g) => g.eyebrow === 'SITE IDENTITY')
        : scope === 'economy'
          ? SETTING_GROUPS.filter((g) => g.eyebrow !== 'SITE IDENTITY')
          : []

    for (const group of targetGroups) {
      for (const field of group.fields) {
        const raw = (formValues[field.key] ?? '').trim()
        if (field.kind === 'string') {
          if (!raw) {
            errors[field.key] = '不能为空'
          } else {
            payload[field.key] = raw
          }
          continue
        }

        if (field.kind === 'int_array' || field.kind === 'signed_int_array') {
          const parsed = parseIntArrayInput(raw, field.kind === 'signed_int_array')
          if (typeof parsed === 'string') {
            errors[field.key] = parsed
          } else {
            payload[field.key] = parsed
          }
          continue
        }

        if (field.kind === 'mult') {
          const num = Number(raw)
          if (!raw || !Number.isFinite(num) || num < 1.0 || num > 10.0) {
            errors[field.key] = '须为 1.0 ~ 10.0 之间的有限数值'
          } else {
            payload[field.key] = num
          }
          continue
        }

        if (!/^-?\d+$/.test(raw)) {
          errors[field.key] = '须为合法整数'
          continue
        }
        const num = Number(raw)
        if (!Number.isSafeInteger(num)) {
          errors[field.key] = '数值超出安全整数范围'
          continue
        }

        if (field.kind === 'int' && num < 0) {
          errors[field.key] = '必须 >= 0'
        } else if (field.kind === 'pos_int' && num < 1) {
          errors[field.key] = '必须 >= 1'
        } else if (field.kind === 'bps' && (num < 100 || num > 10000)) {
          errors[field.key] = '基点必须处于 100 ~ 10000 之间'
        } else {
          payload[field.key] = num
        }
      }
    }

    if (scope === 'admission') {
      // Registration & admission settings
      const inviteReqVal = (formValues.invite_code_required ?? 'false').trim().toLowerCase()
      payload.invite_code_required = inviteReqVal === 'true' ? 'true' : 'false'

      const domainModeVal = (formValues.email_domain_mode ?? 'all').trim().toLowerCase()
      if (!['all', 'whitelist', 'blacklist'].includes(domainModeVal)) {
        errors.email_domain_mode = '后缀策略必须为 all / whitelist / blacklist'
      } else {
        payload.email_domain_mode = domainModeVal
      }
      const wlVal = (formValues.email_domain_whitelist ?? '').trim()
      const blVal = (formValues.email_domain_blacklist ?? '').trim()
      if (domainModeVal === 'whitelist' && !wlVal) {
        errors.email_domain_whitelist = '白名单模式下，允许的邮箱后缀不能为空'
      }
      payload.email_domain_whitelist = wlVal
      payload.email_domain_blacklist = blVal

      // Register bonus settings
      const regBonusEnabled = (formValues.register_bonus_enabled ?? 'false').trim().toLowerCase()
      payload.register_bonus_enabled = regBonusEnabled === 'true' ? 'true' : 'false'
      const regBonusRaw = (formValues.register_bonus_points ?? '0').trim()
      if (!/^\d+$/.test(regBonusRaw)) {
        errors.register_bonus_points = '须为 0 ~ 100000 之间的非负整数（单位：分）'
      } else {
        const regBonusNum = Number(regBonusRaw)
        if (!Number.isSafeInteger(regBonusNum) || regBonusNum < 0 || regBonusNum > 100000) {
          errors.register_bonus_points = '须在 0 ~ 100000 之间（最高 1000.00 PTS）'
        } else {
          payload.register_bonus_points = regBonusNum
        }
      }
    }

    if (scope === 'basic') {
      for (const item of extraItems) {
        const raw = formValues[item.key]
        if (raw !== undefined) {
          const trimmed = raw.trim()
          if (trimmed === 'true' || trimmed === 'false') {
            errors[item.key] = '系统设置接口禁止提交布尔值'
          } else {
            payload[item.key] = raw
          }
        }
      }
    }

    setFieldErrors(errors)
    if (Object.keys(errors).length > 0) return null
    return payload
  }

  const saveMutation = useMutation({
    mutationFn: async (scope: 'basic' | 'admission' | 'economy') => {
      const payload = validateAndBuildPayload(scope)
      if (!payload) {
        throw new Error('部分配置项校验未通过，请检查红字提示')
      }
      return {
        scope,
        res: unwrapOrThrow(
          await adminUpdateSettings({
            body: { settings: payload },
          }),
        ),
      }
    },
    onSuccess: ({ scope, res }) => {
      const label =
        scope === 'basic' ? '基础设置' : scope === 'admission' ? '准入设置' : '经济设置'
      push(`已保存${label}（${res.items.length} 项）`, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-settings'] })
      void qc.invalidateQueries({ queryKey: ['auth-public-config'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const renderPreview = (field: SettingFieldDef, val: string): string | null => {
    const n = Number(val)
    if (!Number.isFinite(n)) return null
    if (field.kind === 'bps' && n >= 100 && n <= 10000) {
      return `折合 ${(n / 1000).toFixed(2)} 折（支付比例 ${(n / 100).toFixed(1)}%）`
    }
    if (
      field.key.endsWith('price') ||
      field.key.endsWith('reward') ||
      field.key.endsWith('cap')
    ) {
      return `折合 ${formatPoints(n)} PTS`
    }
    return null
  }

  return (
    <>
      <AdminHeaderActions>
        <div className="overflow-x-auto">
          <SegmentedControl<SettingsTab>
            value={activeTab}
            onChange={setActiveTab}
            options={SETTINGS_TABS}
          />
        </div>
      </AdminHeaderActions>
      {settingsQuery.isLoading ? (
        <AdminListSkeleton rows={4} />
      ) : settingsQuery.isError ? (
        <AdminErrorCard
          title="无法加载系统设置"
          message={extractApiError(settingsQuery.error)}
          onRetry={() => settingsQuery.refetch()}
        />
      ) : (
        <div className="flex flex-col gap-5">
          {activeTab === 'admission' && (
            <Card>
              <CardHeaderMeta
                eyebrow="REGISTRATION & ADMISSION"
                title="注册与准入策略"
              />
              <div className="mt-4 grid gap-4 md:grid-cols-2">
              <div>
                <FieldLabel
                  label="邀请码是否必填"
                  hint="关闭时邀请码选填（填写仍会校验并核销）；开启时非白名单邮箱必须填写有效邀请码"
                />
                <SegmentedControl
                  value={
                    (formValues.invite_code_required ?? 'false').trim().toLowerCase() === 'true'
                      ? 'true'
                      : 'false'
                  }
                  onChange={(val) =>
                    setFormValues((prev) => ({ ...prev, invite_code_required: val }))
                  }
                  options={[
                    { value: 'false', label: '选填' },
                    { value: 'true', label: '必填*' },
                  ]}
                  className="w-full"
                />
              </div>

              <div>
                <FieldLabel
                  label="邮箱后缀策略 (email_domain_mode)"
                  hint="支持热更新立即生效；all 模式下若填了黑名单同样会拦截"
                />
                <SegmentedControl
                  value={
                    (['all', 'whitelist', 'blacklist'].includes(
                      (formValues.email_domain_mode ?? 'all').trim().toLowerCase(),
                    )
                      ? (formValues.email_domain_mode ?? 'all').trim().toLowerCase()
                      : 'all') as 'all' | 'whitelist' | 'blacklist'
                  }
                  onChange={(val) => {
                    setFormValues((prev) => ({ ...prev, email_domain_mode: val }))
                    if (fieldErrors.email_domain_whitelist) {
                      setFieldErrors((prev) => {
                        const copy = { ...prev }
                        delete copy.email_domain_whitelist
                        return copy
                      })
                    }
                  }}
                  options={[
                    { value: 'all', label: '全部允许' },
                    { value: 'whitelist', label: '仅白名单' },
                    { value: 'blacklist', label: '黑名单拦截' },
                  ]}
                  className="w-full"
                />
              </div>

              <div>
                <FieldLabel
                  label="邮箱后缀白名单 (email_domain_whitelist)"
                  hint="逗号或换行分隔，如 qq.com, 163.com, gmail.com（精准域名或安全子域匹配）"
                />
                <textarea
                  rows={3}
                  value={formValues.email_domain_whitelist ?? ''}
                  onChange={(e) => {
                    const nextVal = e.target.value
                    setFormValues((prev) => ({ ...prev, email_domain_whitelist: nextVal }))
                    if (fieldErrors.email_domain_whitelist) {
                      setFieldErrors((prev) => {
                        const copy = { ...prev }
                        delete copy.email_domain_whitelist
                        return copy
                      })
                    }
                  }}
                  placeholder="qq.com, 163.com, gmail.com"
                  className="w-full rounded-2xl border border-line bg-surface px-3.5 py-2.5 font-mono text-xs text-ink outline-none focus:border-ink/30"
                />
                {fieldErrors.email_domain_whitelist && (
                  <p className="mt-1 text-xs text-rose">{fieldErrors.email_domain_whitelist}</p>
                )}
              </div>

              <div>
                <FieldLabel
                  label="邮箱后缀黑名单 (email_domain_blacklist)"
                  hint="逗号或换行分隔，如 tempmail.com, guerrillamail.com"
                />
                <textarea
                  rows={3}
                  value={formValues.email_domain_blacklist ?? ''}
                  onChange={(e) => {
                    const nextVal = e.target.value
                    setFormValues((prev) => ({ ...prev, email_domain_blacklist: nextVal }))
                  }}
                  placeholder="tempmail.com, mailinator.com"
                  className="w-full rounded-2xl border border-line bg-surface px-3.5 py-2.5 font-mono text-xs text-ink outline-none focus:border-ink/30"
                />
              </div>

              <div className="border-t border-line pt-4">
                <FieldLabel
                  label="新用户注册送积分 (register_bonus_enabled)"
                  hint="开启后，新注册用户完成验证并创建账号时自动发放注册奖励积分（老用户不补发）"
                />
                <SegmentedControl
                  value={
                    (formValues.register_bonus_enabled ?? 'false').trim().toLowerCase() === 'true'
                      ? 'true'
                      : 'false'
                  }
                  onChange={(val) =>
                    setFormValues((prev) => ({ ...prev, register_bonus_enabled: val }))
                  }
                  options={[
                    { value: 'false', label: '关闭' },
                    { value: 'true', label: '开启' },
                  ]}
                  className="w-full"
                />
              </div>

              <div className="border-t border-line pt-4">
                <FieldLabel
                  label="新用户注册赠送积分 (分，100 = 1.00 PTS)"
                  hint="范围 0 ~ 100000，修改后实时对后续新注册用户生效"
                />
                <Input
                  type="number"
                  min={0}
                  max={100000}
                  value={formValues.register_bonus_points ?? '0'}
                  onChange={(e) => {
                    const nextVal = e.target.value
                    setFormValues((prev) => ({ ...prev, register_bonus_points: nextVal }))
                    if (fieldErrors.register_bonus_points) {
                      setFieldErrors((prev) => {
                        const copy = { ...prev }
                        delete copy.register_bonus_points
                        return copy
                      })
                    }
                  }}
                />
                {fieldErrors.register_bonus_points ? (
                  <p className="mt-1 text-xs text-rose">{fieldErrors.register_bonus_points}</p>
                ) : Number.isFinite(Number(formValues.register_bonus_points ?? '0')) ? (
                  <p className="mt-1 font-mono text-[11px] text-ink-muted">
                    折合 {formatPoints(Number(formValues.register_bonus_points ?? '0'))} PTS
                  </p>
                ) : null}
              </div>
            </div>
            <div className="mt-5 flex justify-end border-t border-line pt-4">
              <PillButton
                size="sm"
                disabled={saveMutation.isPending}
                onClick={() => saveMutation.mutate('admission')}
              >
                <Save className="size-3.5" />
                {saveMutation.isPending ? '保存中...' : '保存准入设置'}
              </PillButton>
            </div>
            </Card>
          )}

          {activeTab === 'email' && <SmtpSettingsCard />}

          {activeTab === 'backup' && <BackupRestoreCard />}

          {SETTING_GROUPS.filter((group) =>
            activeTab === 'basic'
              ? group.eyebrow === 'SITE IDENTITY'
              : activeTab === 'economy'
                ? group.eyebrow !== 'SITE IDENTITY'
                : false,
          ).map((group) => (
            <Card key={group.eyebrow}>
              <CardHeaderMeta eyebrow={group.eyebrow} title={group.title} />
              <div className="mt-4 grid gap-4 md:grid-cols-2">
                {group.fields.map((field) => {
                  const val = formValues[field.key] ?? ''
                  const err = fieldErrors[field.key]
                  const preview = renderPreview(field, val)
                  return (
                    <div
                      key={field.key}
                      className={
                        field.kind === 'int_array' || field.kind === 'signed_int_array'
                          ? 'md:col-span-2'
                          : undefined
                      }
                    >
                      <FieldLabel label={field.label} hint={field.hint} />
                      <Input
                        value={val}
                        onChange={(e) => {
                          const nextVal = e.target.value
                          setFormValues((prev) => ({ ...prev, [field.key]: nextVal }))
                          if (fieldErrors[field.key]) {
                            setFieldErrors((prev) => {
                              const copy = { ...prev }
                              delete copy[field.key]
                              return copy
                            })
                          }
                        }}
                      />
                      {err ? (
                        <p className="mt-1 text-xs text-rose">{err}</p>
                      ) : preview ? (
                        <p className="mt-1 font-mono text-[11px] text-ink-muted">{preview}</p>
                      ) : null}
                    </div>
                  )
                })}
              </div>
            </Card>
          ))}

          {activeTab === 'basic' && extraItems.length > 0 && (
            <Card>
              <CardHeaderMeta
                eyebrow="EXTRA KEYS"
                title="其他配置项"
                right={<Settings className="size-4 text-ink-muted" />}
              />
              <div className="mt-4 grid gap-4 md:grid-cols-2">
                {extraItems.map((item) => (
                  <div key={item.key}>
                    <FieldLabel label={item.key} hint={item.description || undefined} />
                    <Input
                      value={formValues[item.key] ?? ''}
                      onChange={(e) => {
                        const nextVal = e.target.value
                        setFormValues((prev) => ({ ...prev, [item.key]: nextVal }))
                        if (fieldErrors[item.key]) {
                          setFieldErrors((prev) => {
                            const copy = { ...prev }
                            delete copy[item.key]
                            return copy
                          })
                        }
                      }}
                    />
                    {fieldErrors[item.key] && (
                      <p className="mt-1 text-xs text-rose">{fieldErrors[item.key]}</p>
                    )}
                  </div>
                ))}
              </div>
            </Card>
          )}

          {activeTab === 'basic' && (
            <div className="flex justify-end">
              <PillButton
                size="sm"
                disabled={saveMutation.isPending}
                onClick={() => saveMutation.mutate('basic')}
              >
                <Save className="size-3.5" />
                {saveMutation.isPending ? '保存中...' : '保存基础设置'}
              </PillButton>
            </div>
          )}

          {activeTab === 'economy' && (
            <div className="flex justify-end">
              <PillButton
                size="sm"
                disabled={saveMutation.isPending}
                onClick={() => saveMutation.mutate('economy')}
              >
                <Save className="size-3.5" />
                {saveMutation.isPending ? '保存中...' : '保存经济设置'}
              </PillButton>
            </div>
          )}

          {activeTab === 'basic' && <AdminAnnouncementManager />}
        </div>
      )}
    </>
  )
}

function AdminAnnouncementManager() {
  const qc = useQueryClient()
  const { push } = useToast()
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [editingId, setEditingId] = useState<number | null>(null)

  const annQuery = useQuery({
    queryKey: ['admin-announcements'],
    queryFn: async () => unwrapOrThrow(await adminListAnnouncements()),
  })

  useEffect(() => {
    const first = annQuery.data?.[0]
    if (first && editingId === null && !title && !content) {
      setEditingId(first.id)
      setTitle(first.title)
      setContent(first.content)
    }
  }, [annQuery.data, editingId, title, content])

  const saveAnnMutation = useMutation({
    mutationFn: async () => {
      if (editingId !== null) {
        return unwrapOrThrow(
          await adminUpdateAnnouncement({
            path: { announcement_id: editingId },
            body: { title: title.trim(), content: content.trim() },
          }),
        )
      }
      return unwrapOrThrow(
        await adminCreateAnnouncement({
          body: { title: title.trim(), content: content.trim() },
        }),
      )
    },
    onSuccess: () => {
      push('公告已保存并生效', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-announcements'] })
      void qc.invalidateQueries({ queryKey: ['dashboard'] })
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  return (
    <Card>
      <CardHeaderMeta
        eyebrow="ANNOUNCEMENTS"
        title="平台公告管理"
        right={
          <PillButton
            size="sm"
            variant="secondary"
            onClick={() => {
              setEditingId(null)
              setTitle('')
              setContent('')
            }}
          >
            新建公告
          </PillButton>
        }
      />
      <div className="mt-4 grid gap-3">
        <div>
          <FieldLabel label="公告标题" hint="面向普通用户展示，建议简洁友好，避免内部技术细节" />
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="例如：欢迎使用托管鸭控制台"
          />
        </div>
        <div>
          <FieldLabel label="公告正文" />
          <textarea
            rows={3}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder="填写面向用户的公告内容…"
            className="w-full rounded-2xl border border-line bg-surface px-3.5 py-2.5 text-xs text-ink outline-none focus:border-ink/30"
          />
        </div>
        <div className="flex justify-end">
          <PillButton
            size="sm"
            disabled={!title.trim() || saveAnnMutation.isPending}
            onClick={() => saveAnnMutation.mutate()}
          >
            <Save className="size-3.5" />
            {saveAnnMutation.isPending ? '保存中…' : editingId !== null ? '更新当前公告' : '发布新公告'}
          </PillButton>
        </div>
      </div>
    </Card>
  )
}

function SmtpSettingsCard() {
  const qc = useQueryClient()
  const { push } = useToast()

  const [enabled, setEnabled] = useState(false)
  const [host, setHost] = useState('')
  const [port, setPort] = useState('465')
  const [security, setSecurity] = useState<'ssl' | 'starttls' | 'none'>('ssl')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [clearPassword, setClearPassword] = useState(false)
  const [fromEmail, setFromEmail] = useState('')
  const [fromName, setFromName] = useState('')
  const [testRecipient, setTestRecipient] = useState('')

  const smtpQuery = useQuery({
    queryKey: ['admin-smtp-config'],
    queryFn: async () => unwrapOrThrow(await adminGetSmtpConfig()),
  })

  useEffect(() => {
    const d = smtpQuery.data
    if (!d) return
    setEnabled(d.enabled ?? false)
    setHost(d.host ?? '')
    setPort(String(d.port ?? 465))
    setSecurity(d.security ?? 'ssl')
    setUsername(d.username ?? '')
    setPassword('')
    setClearPassword(false)
    setFromEmail(d.from_email ?? '')
    setFromName(d.from_name ?? '')
  }, [smtpQuery.data])

  const saveSmtpMutation = useMutation({
    mutationFn: async () => {
      const parsedPort = Number(port)
      if (!Number.isInteger(parsedPort) || parsedPort < 1 || parsedPort > 65535) {
        throw new Error('SMTP 端口须为 1 ~ 65535 的整数')
      }
      return unwrapOrThrow(
        await adminUpdateSmtpConfig({
          body: {
            enabled,
            host: host.trim(),
            port: parsedPort,
            security,
            username: username.trim(),
            password: clearPassword ? null : password.trim() || null,
            from_email: fromEmail.trim(),
            from_name: fromName.trim(),
            clear_fields: clearPassword ? ['password'] : [],
          },
        }),
      )
    },
    onSuccess: () => {
      setPassword('')
      setClearPassword(false)
      push('发件邮箱 (SMTP) 配置已保存', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-smtp-config'] })
      void qc.invalidateQueries({ queryKey: ['auth-public-config'] })
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const testSmtpMutation = useMutation({
    mutationFn: async () => {
      const target = testRecipient.trim()
      if (!target || !target.includes('@')) {
        throw new Error('请输入有效的测试收件人邮箱')
      }
      return unwrapOrThrow(
        await adminTestSmtpConfig({
          body: { to_email: target },
        }),
      )
    },
    onSuccess: (res) => {
      push(res.message || '测试邮件发送成功', 'sage')
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const cfg = smtpQuery.data
  const sourceLabel =
    cfg?.source === 'db' ? '数据库配置生效' : cfg?.source === 'env' ? '.env 默认生效' : '未配置'

  return (
    <Card>
      <CardHeaderMeta
        eyebrow="EMAIL & SMTP"
        title="邮件与发件配置"
        right={
          <div className="flex items-center gap-2">
            <Badge tone={cfg?.effective_configured ? 'sage' : 'amber'} dot>
              {cfg?.effective_configured ? `已就绪 · ${sourceLabel}` : sourceLabel}
            </Badge>
            <Mail className="size-4 text-ink-muted" />
          </div>
        }
      />

      <p className="mt-2 text-xs text-ink-muted">
        数据库配置优先于 .env 环境变量；授权码/密码经独立 HKDF 派生子密钥 Fernet 加密保存，接口仅返回掩码。留空不覆盖原密码。
      </p>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <div>
          <FieldLabel label="发件服务开关 (enabled)" hint="关闭且无 .env 配置时，验证码接口明确提示未配置" />
          <SegmentedControl
            value={enabled ? 'true' : 'false'}
            onChange={(v) => setEnabled(v === 'true')}
            options={[
              { value: 'false', label: '停用' },
              { value: 'true', label: '启用' },
            ]}
            className="w-full"
          />
        </div>

        <div>
          <FieldLabel label="安全协议 (smtp_security)" hint="常用端口：SSL 465 / STARTTLS 587 / 无加密 25" />
          <SegmentedControl
            value={security}
            onChange={(v) => setSecurity(v)}
            options={[
              { value: 'ssl', label: 'SSL' },
              { value: 'starttls', label: 'STARTTLS' },
              { value: 'none', label: 'None' },
            ]}
            className="w-full"
          />
        </div>

        <div>
          <FieldLabel label="SMTP 服务器地址 (smtp_host)" hint="例如 smtp.qq.com / smtp.163.com / smtp.gmail.com" />
          <Input
            value={host}
            onChange={(e) => setHost(e.target.value)}
            placeholder="smtp.qq.com"
            className="font-mono"
          />
        </div>

        <div>
          <FieldLabel label="SMTP 端口 (smtp_port)" hint="1 ~ 65535，默认 465" />
          <Input
            type="number"
            min={1}
            max={65535}
            value={port}
            onChange={(e) => setPort(e.target.value)}
            placeholder="465"
            className="font-mono"
          />
        </div>

        <div>
          <FieldLabel label="SMTP 用户名 (smtp_username)" hint="通常为发件邮箱账号" />
          <Input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="bot@example.com"
          />
        </div>

        <div>
          <FieldLabel
            label="SMTP 密码 / 授权码 (smtp_password)"
            hint={
              cfg?.has_password
                ? `已保存 (${cfg.password_mask || '****'})，留空保留原值`
                : '首次配置请填入邮箱授权码或密码'
            }
          />
          <Input
            type="password"
            autoComplete="new-password"
            disabled={clearPassword}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder={cfg?.has_password ? `已加密保存 (${cfg.password_mask || '****'})` : '输入授权码/密码'}
          />
          {cfg?.has_password && (
            <label className="mt-1.5 inline-flex items-center gap-2 text-xs text-ink-muted cursor-pointer">
              <input
                type="checkbox"
                checked={clearPassword}
                onChange={(e) => {
                  setClearPassword(e.target.checked)
                  if (e.target.checked) setPassword('')
                }}
              />
              清空已保存的密码/授权码
            </label>
          )}
        </div>

        <div>
          <FieldLabel label="发件人邮箱 (from_email)" hint="展示在收件人看到的 From 地址中" />
          <Input
            type="email"
            value={fromEmail}
            onChange={(e) => setFromEmail(e.target.value)}
            placeholder="noreply@example.com"
          />
        </div>

        <div>
          <FieldLabel label="发件人显示名 (from_name)" hint="格式为 from_name <from_email>，如 托管鸭 TaskDeck" />
          <Input
            value={fromName}
            onChange={(e) => setFromName(e.target.value)}
            placeholder="托管鸭 TaskDeck"
          />
        </div>
      </div>

      <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <div className="flex min-w-[240px] flex-1 flex-wrap items-center gap-2">
          <Input
            type="email"
            value={testRecipient}
            onChange={(e) => setTestRecipient(e.target.value)}
            placeholder="输入测试收件邮箱，如 test@example.com"
            className="max-w-xs"
          />
          <PillButton
            size="sm"
            variant="secondary"
            disabled={testSmtpMutation.isPending || !testRecipient.trim()}
            onClick={() => testSmtpMutation.mutate()}
          >
            <Send className="size-3.5" />
            {testSmtpMutation.isPending ? '发送中…' : '发送测试邮件'}
          </PillButton>
        </div>

        <PillButton
          size="sm"
          disabled={saveSmtpMutation.isPending}
          onClick={() => saveSmtpMutation.mutate()}
        >
          <Save className="size-3.5" />
          {saveSmtpMutation.isPending ? '保存中…' : '保存发件配置'}
        </PillButton>
      </div>
    </Card>
  )
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function BackupRestoreCard() {
  const qc = useQueryClient()
  const { push } = useToast()
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const [exporting, setExporting] = useState(false)
  const [downloadingName, setDownloadingName] = useState<string | null>(null)
  const [pendingFile, setPendingFile] = useState<File | null>(null)
  const [restoring, setRestoring] = useState(false)
  const [restoreResult, setRestoreResult] = useState<{
    message: string
    pre_restore_backup: string
    warnings: string[]
    relogin_recommended: boolean
  } | null>(null)

  const backupsQuery = useQuery({
    queryKey: ['admin-backups'],
    queryFn: async () => unwrapOrThrow(await adminListBackups()),
  })

  const buildAuthHeaders = (): Record<string, string> => {
    const token = getStoredToken()
    return token ? { Authorization: `Bearer ${token}` } : {}
  }

  const triggerBlobDownload = (blob: Blob, filename: string) => {
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const handleExport = async () => {
    setExporting(true)
    try {
      const resp = await fetch('/api/admin/backups/export', {
        method: 'POST',
        credentials: 'include',
        headers: buildAuthHeaders(),
      })
      if (!resp.ok) {
        const err = (await resp.json().catch(() => null)) as { message?: string } | null
        throw new Error(err?.message || `导出失败 (${resp.status})`)
      }
      const cd = resp.headers.get('content-disposition') || ''
      const match = cd.match(/filename="?([^"]+)"?/)
      const filename = match?.[1] || `taskdeck-backup-${Date.now()}.tar.gz`
      const blob = await resp.blob()
      triggerBlobDownload(blob, filename)
      push(`已导出完整备份包：${filename}`, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-backups'] })
    } catch (err) {
      push(extractApiError(err), 'rose')
    } finally {
      setExporting(false)
    }
  }

  const handleDownloadExisting = async (filename: string) => {
    setDownloadingName(filename)
    try {
      const resp = await fetch(`/api/admin/backups/${encodeURIComponent(filename)}/download`, {
        method: 'GET',
        credentials: 'include',
        headers: buildAuthHeaders(),
      })
      if (!resp.ok) {
        const err = (await resp.json().catch(() => null)) as { message?: string } | null
        throw new Error(err?.message || `下载失败 (${resp.status})`)
      }
      const blob = await resp.blob()
      triggerBlobDownload(blob, filename)
      push(`已开始下载 ${filename}`, 'sage')
    } catch (err) {
      push(extractApiError(err), 'rose')
    } finally {
      setDownloadingName(null)
    }
  }

  const handleConfirmRestore = async () => {
    if (!pendingFile) return
    setRestoring(true)
    try {
      const resp = await fetch('/api/admin/backups/restore?confirm=true', {
        method: 'POST',
        credentials: 'include',
        headers: {
          ...buildAuthHeaders(),
          'Content-Type': 'application/gzip',
        },
        body: pendingFile,
      })
      const data = (await resp.json().catch(() => null)) as {
        message?: string
        pre_restore_backup?: string
        warnings?: string[]
        relogin_recommended?: boolean
      } | null
      if (!resp.ok) {
        throw new Error(data?.message || `恢复失败 (${resp.status})`)
      }
      setPendingFile(null)
      if (fileInputRef.current) fileInputRef.current.value = ''
      setRestoreResult({
        message: data?.message || '备份已成功恢复至当前容器',
        pre_restore_backup: data?.pre_restore_backup || '',
        warnings: data?.warnings || [],
        relogin_recommended: Boolean(data?.relogin_recommended),
      })
      push(data?.message || '恢复成功', 'sage')
      if (data?.relogin_recommended) {
        setStoredToken(null)
      } else {
        void qc.invalidateQueries()
      }
    } catch (err) {
      push(extractApiError(err), 'rose')
    } finally {
      setRestoring(false)
    }
  }

  const items = backupsQuery.data?.items ?? []

  return (
    <Card>
      <CardHeaderMeta
        eyebrow="BACKUP & MIGRATION"
        title="跨容器备份与恢复"
        right={
          <div className="flex items-center gap-2">
            <Badge tone={backupsQuery.data?.sqlite_supported === false ? 'amber' : 'sage'} dot>
              {backupsQuery.data?.sqlite_supported === false ? '外部数据库模式' : 'SQLite 整包迁移就绪'}
            </Badge>
            <HardDrive className="size-4 text-ink-muted" />
          </div>
        }
      />

      <p className="mt-2 text-xs leading-relaxed text-ink-muted">
        在 <strong>A 容器</strong> 点击「导出备份包」生成包含在线一致性数据库与加密密钥（<code className="font-mono">.runtime_secret</code>）的单个 <code className="font-mono">.tar.gz</code> 文件；随后在 <strong>B 容器</strong> 上传该文件即可一键完整迁移（含用户、活动、卡密、节点凭据与 SMTP 配置）。恢复前会自动为当前容器保留一份回滚快照。
      </p>

      <div className="mt-4 flex flex-wrap items-center gap-2.5">
        <PillButton
          size="sm"
          disabled={exporting || backupsQuery.data?.sqlite_supported === false}
          onClick={() => void handleExport()}
        >
          <Download className="size-3.5" />
          {exporting ? '正在打包导出…' : '导出当前容器备份 (.tar.gz)'}
        </PillButton>

        <input
          ref={fileInputRef}
          type="file"
          accept=".tar.gz,.tgz,application/gzip"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0] ?? null
            if (f) setPendingFile(f)
          }}
        />
        <PillButton
          size="sm"
          variant="secondary"
          disabled={restoring || backupsQuery.data?.sqlite_supported === false}
          onClick={() => fileInputRef.current?.click()}
        >
          <Upload className="size-3.5" />
          上传备份包并恢复到此容器
        </PillButton>
      </div>

      <div className="mt-3 rounded-2xl border border-amber/25 bg-amber-soft px-3.5 py-2.5 text-xs text-amber">
        安全提示：备份包内含数据库与主加密密钥，请妥善保管，切勿上传至公开网盘或 Git 仓库。
      </div>

      {restoreResult && (
        <div className="mt-3 rounded-2xl border border-sage/30 bg-sage-soft p-3.5 text-xs text-ink">
          <div className="font-semibold text-sage">{restoreResult.message}</div>
          {restoreResult.pre_restore_backup && (
            <div className="mt-1 font-mono text-[11px] text-ink-muted">
              已自动保存恢复前快照：{restoreResult.pre_restore_backup}
            </div>
          )}
          {restoreResult.warnings.map((w, idx) => (
            <div key={idx} className="mt-1 text-amber">
              {w}
            </div>
          ))}
          {restoreResult.relogin_recommended && (
            <div className="mt-2">
              <PillButton
                size="sm"
                onClick={() => {
                  window.location.href = '/login'
                }}
              >
                前往重新登录
              </PillButton>
            </div>
          )}
        </div>
      )}

      {items.length > 0 && (
        <div className="mt-4 border-t border-line pt-3.5">
          <MonoLabel className="text-[10px] text-ink-faint">
            LOCAL SNAPSHOTS ({items.length})
          </MonoLabel>
          <div className="mt-2 flex flex-col gap-2">
            {items.slice(0, 6).map((item) => (
              <div
                key={item.filename}
                className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/60 px-3.5 py-2 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 font-mono text-ink">
                    <Archive className="size-3.5 shrink-0 text-ink-muted" />
                    <span className="truncate">{item.filename}</span>
                  </div>
                  <div className="mt-0.5 flex flex-wrap gap-2 font-mono text-[10px] text-ink-faint">
                    <span>{formatBytes(item.size_bytes)}</span>
                    <span>{formatTimeShort(item.created_at)}</span>
                    {item.counts?.users !== undefined && (
                      <span>
                        用户 {item.counts.users} · 活动 {item.counts.projects ?? 0} · 节点{' '}
                        {item.counts.service_endpoints ?? 0}
                      </span>
                    )}
                  </div>
                </div>
                <PillButton
                  size="sm"
                  variant="secondary"
                  disabled={downloadingName === item.filename}
                  onClick={() => void handleDownloadExisting(item.filename)}
                >
                  <Download className="size-3" />
                  {downloadingName === item.filename ? '下载中…' : '下载'}
                </PillButton>
              </div>
            ))}
          </div>
        </div>
      )}

      <AdminModal
        open={Boolean(pendingFile)}
        onClose={() => {
          if (restoring) return
          setPendingFile(null)
          if (fileInputRef.current) fileInputRef.current.value = ''
        }}
        eyebrow="CONFIRM RESTORE"
        title="确认恢复备份包到此容器？"
        maxWidthClass="max-w-md"
        footer={
          <div className="flex items-center justify-end gap-2">
            <PillButton
              size="sm"
              variant="secondary"
              disabled={restoring}
              onClick={() => {
                setPendingFile(null)
                if (fileInputRef.current) fileInputRef.current.value = ''
              }}
            >
              取消
            </PillButton>
            <PillButton
              size="sm"
              variant="danger"
              disabled={restoring}
              onClick={() => void handleConfirmRestore()}
            >
              <Upload className="size-3.5" />
              {restoring ? '正在校验并恢复…' : '确认覆盖并恢复'}
            </PillButton>
          </div>
        }
      >
        <div className="flex flex-col gap-3 text-xs leading-relaxed text-ink-muted">
          <div className="flex items-start gap-2 rounded-2xl border border-amber/30 bg-amber-soft p-3 text-amber">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" />
            <span>
              此操作将校验 SHA-256 与 SQLite 完整性后，用备份包中的数据与密钥覆盖当前容器。系统会先自动生成一份当前容器的恢复前快照（pre-restore-*.tar.gz）。
            </span>
          </div>
          {pendingFile && (
            <div className="rounded-2xl border border-line bg-bg/65 px-3.5 py-2.5 font-mono text-ink">
              <div className="truncate font-medium">{pendingFile.name}</div>
              <div className="mt-0.5 text-[11px] text-ink-faint">
                体积：{formatBytes(pendingFile.size)}
              </div>
            </div>
          )}
        </div>
      </AdminModal>
    </Card>
  )
}
