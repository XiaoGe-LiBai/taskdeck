import type { UserProfile } from '@/lib/api/types.gen'
import { AlertTriangle, ArrowUpRight, Crown, Shield, ShieldCheck } from 'lucide-react'
import { AnimatedNumber } from '@/components/ui/AnimatedNumber'
import { Badge } from '@/components/ui/Badge'
import { getMembershipTierMeta, MembershipBadge } from '@/components/ui/MembershipBadge'
import { cn, formatPoints } from '@/lib/utils'

export function MembershipPassCard({
  user,
  compact = false,
  onAction,
  actionLabel = '充值 / 升级',
  className,
}: {
  user: UserProfile
  compact?: boolean
  onAction?: () => void
  actionLabel?: string
  className?: string
}) {
  const tier = getMembershipTierMeta(user.vip_level)
  const slotRatio =
    user.slot_effective > 0
      ? Math.min(100, (user.slot_used / user.slot_effective) * 100)
      : user.slot_used > 0
        ? 100
        : 0
  const expireShort = user.vip_expire ? user.vip_expire.slice(0, 10) : 'PERMANENT'

  const surfaceTone =
    tier.level === 2
      ? 'border border-violet/30 bg-gradient-to-br from-[#141418] via-[#221C30] to-[#111114] shadow-[0_14px_40px_rgba(124,111,214,0.16)]'
      : tier.level === 1
        ? 'border border-white/15 bg-gradient-to-br from-[#18181B] via-[#242428] to-[#141416]'
        : 'border border-white/10'

  const TierIcon = tier.level === 2 ? Crown : tier.level === 1 ? Shield : ShieldCheck

  return (
    <div
      data-mb-card=""
      className={cn(
        'pass-card mb-card flex flex-col justify-between p-6 sm:p-7',
        surfaceTone,
        compact ? 'min-h-[210px]' : 'min-h-[248px]',
        className,
      )}
    >
      <span className="mb-card__light" aria-hidden="true" />
      <span className="mb-card__border" aria-hidden="true" />

      {/* Always-on ambient glow drift (<=8% opacity, GPU transform only) */}
      <div className="pass-card__ambient" aria-hidden="true">
        <span className="pass-card__glow pass-card__glow--violet" />
        <span className="pass-card__glow pass-card__glow--amber" />
      </div>

      {/* Concentric orbital SVG rings (outer CW 40s, inner CCW 30s) */}
      <div className="pass-card__orbit" aria-hidden="true">
        <svg
          className="pass-card__ring pass-card__ring--outer"
          viewBox="0 0 240 240"
          fill="none"
        >
          <circle
            cx="120"
            cy="120"
            r="108"
            stroke={tier.level === 2 ? 'rgba(196, 181, 253, 0.24)' : 'rgba(228, 228, 231, 0.18)'}
            strokeWidth="1"
            strokeDasharray="10 12 46 14"
          />
          <circle
            cx="120"
            cy="120"
            r="90"
            stroke={tier.level === 2 ? 'rgba(196, 181, 253, 0.14)' : 'rgba(228, 228, 231, 0.12)'}
            strokeWidth="0.75"
          />
        </svg>
        <svg
          className="pass-card__ring pass-card__ring--inner"
          viewBox="0 0 160 160"
          fill="none"
        >
          <circle
            cx="80"
            cy="80"
            r="68"
            stroke={tier.level === 2 ? 'rgba(167, 139, 250, 0.22)' : 'rgba(212, 212, 216, 0.16)'}
            strokeWidth="1"
            strokeDasharray="24 16 6 12"
          />
          <circle
            cx="80"
            cy="80"
            r="50"
            stroke={tier.level === 2 ? 'rgba(244, 242, 238, 0.14)' : 'rgba(244, 242, 238, 0.12)'}
            strokeWidth="0.75"
            strokeDasharray="3 9"
          />
        </svg>
      </div>

      {/* Periodic subtle diagonal sheen sweep (every 8s) */}
      <span className="pass-card__sheen" aria-hidden="true" />

      <div className="relative z-10 flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 font-mono text-[10px] tracking-[0.14em] text-white/65 uppercase">
            <TierIcon
              className={cn(
                'pass-card__icon size-3.5',
                tier.level === 2 ? 'text-violet-300' : 'text-white/80',
              )}
            />
            <span>PASS · {tier.code}</span>
          </div>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium text-white/95">{tier.label}</span>
            <span className="pass-card__badge-glint inline-flex">
              <MembershipBadge level={user.vip_level} compact />
            </span>
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-1.5">
          {user.over_limit && (
            <Badge
              tone="rose"
              className="border-rose/40 bg-rose/25 text-rose-100"
            >
              <AlertTriangle className="size-3" />
              超限
            </Badge>
          )}
          <Badge tone="glassDark" className="gap-1.5">
            {user.status === 'normal' ? (
              <span className="pass-card__dot" aria-hidden="true">
                <span className="pass-card__dot-ring" />
                <span className="pass-card__dot-core" />
              </span>
            ) : null}
            {user.status === 'normal' ? 'ACTIVE' : user.status.toUpperCase()}
          </Badge>
        </div>
      </div>

      <div className="relative z-10 my-5">
        <div className="font-mono text-[10px] tracking-[0.14em] text-white/50 uppercase">
          POINTS BALANCE
        </div>
        <div className="mt-1 flex items-baseline gap-2">
          <span
            className={cn(
              'font-mono font-semibold tracking-tight tabular-nums text-white',
              compact ? 'text-3xl' : 'text-4xl',
            )}
          >
            {<AnimatedNumber value={user.points_balance} formatter={formatPoints} />}
          </span>
          <span className="font-mono text-xs text-white/50 uppercase">PTS</span>
        </div>
      </div>

      <div className="relative z-10 flex items-end justify-between gap-4 border-t border-white/10 pt-4">
        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex items-center justify-between gap-2 font-mono text-[10px] tracking-[0.1em] text-white/55 uppercase">
            <span className="truncate">{user.member_no}</span>
            <span className={cn('shrink-0', user.over_limit && 'text-amber-200')}>
              SLOTS {user.slot_used}/{user.slot_effective} · {user.signin_mult}X
            </span>
          </div>
          <div className="h-1 w-full overflow-hidden rounded-full bg-white/10">
            <div
              className={cn(
                'pass-card__bar relative h-full overflow-hidden rounded-full transition-all duration-300',
                user.over_limit
                  ? 'bg-rose-400'
                  : tier.level === 2
                    ? 'bg-violet-300'
                    : 'bg-white/85',
              )}
              style={{ width: `${user.slot_used > 0 ? Math.max(8, slotRatio) : 0}%` }}
            />
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px] tracking-[0.1em] text-white/45 uppercase">
            <span>VALID THRU {expireShort}</span>
            {user.over_limit && (
              <span className="text-amber-200/90">车位超限 · 暂停新增绑定</span>
            )}
          </div>
        </div>

        {onAction && (
          <button
            type="button"
            onClick={onAction}
            style={{ backgroundColor: '#FFFFFF', color: '#18181B' }}
            className="inline-flex shrink-0 items-center gap-1 rounded-full px-3.5 py-2 text-xs font-medium shadow-[0_2px_10px_rgba(0,0,0,0.22)] transition-transform duration-200 hover:scale-[1.02] active:scale-[0.98] cursor-pointer"
          >
            {actionLabel}
            <ArrowUpRight className="size-3.5" />
          </button>
        )}
      </div>
    </div>
  )
}
