import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Save, Settings } from 'lucide-react'
import { adminGetSettings, adminUpdateSettings } from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Card, CardHeaderMeta } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatPoints } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  AdminErrorCard,
  AdminListSkeleton,
  AdminNoticeBanner,
  FieldLabel,
} from '@/features/admin/components/AdminPrimitives'

type SettingKind = 'string' | 'int' | 'pos_int' | 'bps' | 'mult' | 'int_array'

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
        label: '惊喜签到奖励池 (分)',
        kind: 'int_array',
        hint: '英文逗号分隔非负整数，如 0, 0, 50, 100, 150, 200',
      },
    ],
  },
  {
    eyebrow: 'LUCKY FLIP',
    title: '幸运翻牌规则',
    fields: [
      { key: 'lucky_flip_daily_limit', label: '每日最大翻牌次数', kind: 'int', hint: '>= 0' },
      {
        key: 'lucky_flip_cooldown_seconds',
        label: '冷却时间 (秒)',
        kind: 'int',
        hint: '>= 0',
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
        hint: '>= 0',
      },
    ],
  },
  {
    eyebrow: 'VIP & SLOTS',
    title: 'VIP1 / VIP2 权益与车位定价',
    fields: [
      { key: 'vip1_price', label: 'VIP1 价格 (分)', kind: 'int', hint: '>= 0' },
      { key: 'vip1_days', label: 'VIP1 天数', kind: 'pos_int', hint: '>= 1 整数' },
      { key: 'vip1_slots', label: 'VIP1 赠送车位', kind: 'int', hint: '>= 0' },
      { key: 'vip1_pay_bps', label: 'VIP1 扣费基点 (pay_bps)', kind: 'bps', hint: '100 ~ 10000' },
      { key: 'vip1_signin_mult', label: 'VIP1 签到倍率', kind: 'mult', hint: '1.0 ~ 10.0' },
      { key: 'vip2_price', label: 'VIP2 价格 (分)', kind: 'int', hint: '>= 0' },
      { key: 'vip2_days', label: 'VIP2 天数', kind: 'pos_int', hint: '>= 1 整数' },
      { key: 'vip2_slots', label: 'VIP2 赠送车位', kind: 'int', hint: '>= 0' },
      { key: 'vip2_pay_bps', label: 'VIP2 扣费基点 (pay_bps)', kind: 'bps', hint: '100 ~ 10000' },
      { key: 'vip2_signin_mult', label: 'VIP2 签到倍率', kind: 'mult', hint: '1.0 ~ 10.0' },
      { key: 'slot_price', label: '单车位基准价格 (分)', kind: 'int', hint: '>= 0' },
    ],
  },
]

const KNOWN_KEYS = new Set(SETTING_GROUPS.flatMap((g) => g.fields.map((f) => f.key)))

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

function parseIntArrayInput(raw: string): number[] | string {
  const cleaned = raw.trim().replace(/^\[|\]$/g, '')
  if (!cleaned) return '数组不能为空，至少包含一个非负整数'
  const parts = cleaned
    .split(/[\s,，]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  if (parts.length === 0) return '数组不能为空'
  const result: number[] = []
  for (const part of parts) {
    if (!/^\d+$/.test(part)) {
      return `非法整数项 "${part}"，仅允许非负整数`
    }
    const num = Number(part)
    if (!Number.isSafeInteger(num) || num < 0) {
      return `数值 "${part}" 超出有效非负整数范围`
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

function AdminSettingsContent() {
  const qc = useQueryClient()
  const { push } = useToast()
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

  const validateAndBuildPayload = (): Record<string, string | number | Array<number>> | null => {
    const errors: Record<string, string> = {}
    const payload: Record<string, string | number | Array<number>> = {}

    for (const group of SETTING_GROUPS) {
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

        if (field.kind === 'int_array') {
          const parsed = parseIntArrayInput(raw)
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

    setFieldErrors(errors)
    if (Object.keys(errors).length > 0) return null
    return payload
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      const payload = validateAndBuildPayload()
      if (!payload) {
        throw new Error('部分配置项校验未通过，请检查红字提示')
      }
      return unwrapOrThrow(
        await adminUpdateSettings({
          body: { settings: payload },
        }),
      )
    },
    onSuccess: (res) => {
      push(`已保存 ${res.items.length} 项系统设置`, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-settings'] })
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
        <PillButton
          size="sm"
          disabled={settingsQuery.isLoading || saveMutation.isPending}
          onClick={() => saveMutation.mutate()}
        >
          <Save className="size-3.5" />
          {saveMutation.isPending ? '保存中...' : '保存全部设置'}
        </PillButton>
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
          <AdminNoticeBanner
            tone="sage"
            code="VALIDATION"
            title="严格类型与非负校验"
            description="后端严格校验整数、数组与范围（禁止布尔值、惊喜池禁止负数、VIP 天数 >= 1、基点 100..10000、倍率 1.0..10.0）。"
          />

          {SETTING_GROUPS.map((group) => (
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
                      className={field.kind === 'int_array' ? 'md:col-span-2' : undefined}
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

          {extraItems.length > 0 && (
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

          <div className="flex items-center justify-between gap-3">
            <MonoLabel className="text-ink-faint">
              共 {settingsQuery.data?.items.length ?? 0} 项配置
            </MonoLabel>
            <PillButton
              disabled={saveMutation.isPending}
              onClick={() => saveMutation.mutate()}
            >
              <Save className="size-4" />
              {saveMutation.isPending ? '保存中...' : '保存全部设置'}
            </PillButton>
          </div>
        </div>
      )}
    </>
  )
}
