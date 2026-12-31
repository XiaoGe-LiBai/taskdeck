import { Crown, Shield, User } from 'lucide-react'
import { cn } from '@/lib/utils'

export interface MembershipTierMeta {
  level: 0 | 1 | 2
  code: 'MEMBER' | 'PRO' | 'SUPREME'
  label: string
  fullLabel: string
  badgeClass: string
}

export function getMembershipTierMeta(rawLevel?: number | null): MembershipTierMeta {
  const lvl = Number(rawLevel ?? 0)
  if (lvl >= 2) {
    return {
      level: 2,
      code: 'SUPREME',
      label: '至尊会员',
      fullLabel: 'SUPREME · 至尊会员',
      badgeClass:
        'border-violet/30 bg-gradient-to-r from-[#18181B] via-[#2A2438] to-[#18181B] text-[#E9DFFF] shadow-[0_1px_8px_rgba(124,111,214,0.22)]',
    }
  }
  if (lvl === 1) {
    return {
      level: 1,
      code: 'PRO',
      label: '黄金会员',
      fullLabel: 'PRO · 黄金会员',
      badgeClass:
        'border-black/15 bg-gradient-to-b from-[#2A2A2E] to-[#18181B] text-white shadow-[0_1px_4px_rgba(0,0,0,0.14)]',
    }
  }
  return {
    level: 0,
    code: 'MEMBER',
    label: '普通会员',
    fullLabel: 'MEMBER · 普通会员',
    badgeClass: 'border-line bg-bg text-ink-muted',
  }
}

export function MembershipBadge({
  level,
  compact = false,
  suffix,
  className,
}: {
  level?: number | null
  compact?: boolean
  suffix?: string
  className?: string
}) {
  const meta = getMembershipTierMeta(level)
  const Icon = meta.level === 2 ? Crown : meta.level === 1 ? Shield : User
  return (
    <span
      className={cn(
        'inline-flex shrink-0 items-center gap-1 rounded-full border font-mono font-medium uppercase tracking-[0.08em]',
        compact ? 'px-2 py-0.5 text-[9px]' : 'px-2.5 py-0.5 text-[10px]',
        meta.badgeClass,
        className,
      )}
      title={meta.fullLabel}
    >
      <Icon className={compact ? 'size-2.5 shrink-0' : 'size-3 shrink-0'} />
      <span>{suffix ? `${meta.code} ${suffix}` : compact ? meta.code : meta.fullLabel}</span>
    </span>
  )
}
