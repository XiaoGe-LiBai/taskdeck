import type { UserProfile } from '@/lib/api/types.gen'
import { AlertTriangle, ArrowUpRight, ShieldCheck } from 'lucide-react'
import { Badge } from '@/components/ui/Badge'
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
  const slotRatio =
    user.slot_effective > 0
      ? Math.min(100, (user.slot_used / user.slot_effective) * 100)
      : user.slot_used > 0
        ? 100
        : 0
  const expireShort = user.vip_expire ? user.vip_expire.slice(0, 10) : 'PERMANENT'

  return (
    <div
      className={cn(
        'pass-card flex flex-col justify-between p-6 sm:p-7',
        compact ? 'min-h-[210px]' : 'min-h-[248px]',
        className,
      )}
    >
      <div className="relative z-10 flex items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 font-mono text-[10px] tracking-[0.14em] text-white/60 uppercase">
            <ShieldCheck className="size-3.5 text-white/80" />
            <span>PASS · {user.vip_code}</span>
          </div>
          <div className="mt-1.5 text-sm font-medium text-white/90">{user.vip_level_name}</div>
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
          <Badge tone="glassDark" dot>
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
            {formatPoints(user.points_balance)}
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
                'h-full rounded-full transition-all duration-300',
                user.over_limit ? 'bg-rose-400' : 'bg-white/85',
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
            className="inline-flex shrink-0 items-center gap-1 rounded-full bg-white px-3.5 py-2 text-xs font-medium text-pill transition-transform duration-200 hover:scale-[1.02] active:scale-[0.98] cursor-pointer"
          >
            {actionLabel}
            <ArrowUpRight className="size-3.5" />
          </button>
        )}
      </div>
    </div>
  )
}
