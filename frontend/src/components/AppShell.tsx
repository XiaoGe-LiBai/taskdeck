import type { UserProfile } from '@/lib/api/types.gen'
import { Link, useRouterState } from '@tanstack/react-router'
import {
  Activity,
  AlertTriangle,
  Coins,
  Compass,
  LayoutGrid,
  LogOut,
  Shield,
  User,
} from 'lucide-react'
import { Badge } from '@/components/ui/Badge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { cn, formatPointsCompact } from '@/lib/utils'

const NAV_ITEMS = [
  { to: '/', label: '总览', code: 'DASHBOARD', icon: LayoutGrid },
  { to: '/points', label: '积分', code: 'POINTS', icon: Coins },
  { to: '/activities', label: '活动', code: 'ACTIVITIES', icon: Compass },
  { to: '/me', label: '我的', code: 'ME', icon: User },
] as const

export function AppShell({
  user,
  arch,
  runtimeState,
  onLogout,
  children,
}: {
  user: UserProfile
  arch: string
  runtimeState: string
  onLogout: () => void
  children: React.ReactNode
}) {
  const pathname = useRouterState({ select: (s) => s.location.pathname })
  const isAdmin = user.role === 'admin'
  const isAdminRoute = pathname === '/admin' || pathname.startsWith('/admin/')
  const activeNav = NAV_ITEMS.find((item) => item.to === pathname)
  const headerCode = isAdminRoute ? 'ADMIN' : (activeNav?.code ?? 'DASHBOARD')

  return (
    <div className="min-h-dvh pb-28 lg:pb-12">
      <header className="sticky top-0 z-30 border-b border-line bg-bg/80 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-[1360px] items-center justify-between gap-2 px-4 sm:gap-4 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
            <Link to="/" className="flex shrink-0 items-center gap-2.5">
              <span className="pill-primary flex size-8 items-center justify-center rounded-xl">
                <Activity className="size-4" />
              </span>
              <span className="text-sm font-semibold tracking-tight text-ink">托管鸭</span>
            </Link>
            <span className="hidden h-4 w-px bg-line-strong sm:block" />
            <div className="hidden min-w-0 items-center gap-2 sm:flex">
              <span className="size-1.5 rounded-full bg-sage animate-pulse" />
              <MonoLabel className="truncate">
                {runtimeState} / {headerCode} / {arch}
              </MonoLabel>
            </div>
          </div>

          <div className="flex items-center gap-1.5 sm:gap-2.5">
            {isAdmin && (
              <Link
                to="/admin"
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium transition-all duration-200',
                  isAdminRoute
                    ? 'pill-primary'
                    : 'border border-line bg-white/85 text-ink shadow-[0_1px_2px_rgba(24,24,27,0.03)] hover:bg-white',
                )}
                title="进入运营后台"
              >
                <Shield className="size-3.5 shrink-0" />
                <span className="whitespace-nowrap">运营后台</span>
              </Link>
            )}

            <Link
              to="/points"
              className="inline-flex items-center gap-1.5 rounded-full border border-line bg-white/85 px-3 py-1.5 text-xs font-medium text-ink shadow-[0_1px_2px_rgba(24,24,27,0.03)] backdrop-blur-md transition-colors hover:bg-white sm:gap-2 sm:px-3.5"
            >
              <span className="size-1.5 rounded-full bg-amber" />
              <span className="font-mono tabular-nums">{formatPointsCompact(user.points_balance)}</span>
              <MonoLabel className="hidden text-[10px] sm:inline">PTS</MonoLabel>
            </Link>

            <Link
              to="/me"
              className="hidden items-center gap-2 rounded-full border border-line bg-white/80 py-1 pl-1.5 pr-3 transition-colors hover:bg-white sm:flex"
              title="个人中心与车位管理"
            >
              <span className="flex size-6 items-center justify-center rounded-full bg-pill font-mono text-[10px] font-medium text-white uppercase">
                {(user.nickname || user.email).slice(0, 1)}
              </span>
              <span className="max-w-[110px] truncate text-xs font-medium text-ink">
                {user.nickname || user.email}
              </span>
              <Badge tone="violet" className="px-2 py-0.5 text-[9px]">
                {user.vip_code.split(' ')[0]}
              </Badge>
              {user.over_limit && (
                <Badge tone="rose" className="px-1.5 py-0.5 text-[9px]" title="车位超限">
                  <AlertTriangle className="size-2.5" />
                  超限
                </Badge>
              )}
            </Link>

            <button
              type="button"
              onClick={onLogout}
              className="flex size-9 shrink-0 items-center justify-center rounded-full border border-line bg-white/80 text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
              title="退出登录"
              aria-label="退出登录"
            >
              <LogOut className="size-4" />
            </button>
          </div>
        </div>
      </header>

      <div className="mx-auto max-w-[1360px] px-4 pt-6 sm:px-6 lg:flex lg:gap-8 lg:px-8 lg:pt-8">
        <aside className="hidden w-56 shrink-0 lg:block">
          <nav className="glass-card sticky top-24 flex flex-col gap-1.5 p-2.5">
            <MonoLabel className="px-3 pb-1.5 pt-2 text-ink-faint">WORKSPACE</MonoLabel>
            {NAV_ITEMS.map((item) => {
              const active = pathname === item.to
              const Icon = item.icon
              return (
                <Link
                  key={item.to}
                  to={item.to}
                  className={cn(
                    'flex items-center gap-3 rounded-full px-3.5 py-2.5 text-sm font-medium transition-all duration-200',
                    active ? 'pill-primary' : 'text-ink-muted hover:bg-black/[0.04] hover:text-ink',
                  )}
                >
                  <Icon className="size-4 shrink-0" />
                  <span className="truncate">{item.label}</span>
                  {item.to === '/me' && user.over_limit && (
                    <span className="ml-auto size-2 rounded-full bg-rose" title="车位超限" />
                  )}
                </Link>
              )
            })}

            {isAdmin && (
              <>
                <div className="my-1.5 h-px bg-line" />
                <MonoLabel className="px-3 pb-1 pt-1 text-ink-faint">ADMIN</MonoLabel>
                <Link
                  to="/admin"
                  className={cn(
                    'flex items-center gap-3 rounded-full px-3.5 py-2.5 text-sm font-medium transition-all duration-200',
                    isAdminRoute
                      ? 'pill-primary'
                      : 'text-ink-muted hover:bg-black/[0.04] hover:text-ink',
                  )}
                >
                  <Shield className="size-4 shrink-0" />
                  <span className="truncate">运营后台</span>
                </Link>
              </>
            )}

            <div className="mt-3 rounded-[18px] border border-line bg-bg/70 px-3.5 py-3">
              <MonoLabel className="text-ink-faint">ENGINE</MonoLabel>
              <div className="mt-1.5 flex items-center justify-between text-xs text-ink-muted">
                <span className="font-medium text-ink">FastAPI + WAL</span>
                <span className="size-1.5 rounded-full bg-sage" />
              </div>
              <div className="mt-1 font-mono text-[10px] tracking-[0.06em] text-ink-faint">
                SSE · QUERY SYNC
              </div>
            </div>
          </nav>
        </aside>

        <main className="min-w-0 flex-1">{children}</main>
      </div>

      {/* Mobile Floating Capsule Dock */}
      <div className="mobile-dock-safe pointer-events-none fixed inset-x-0 bottom-0 z-40 flex justify-center px-4 lg:hidden">
        <nav
          className="pointer-events-auto flex items-center gap-1 rounded-full border border-line-strong bg-white/88 p-1.5 shadow-[var(--shadow-dock)] backdrop-blur-2xl"
          aria-label="主导航"
        >
          {NAV_ITEMS.map((item) => {
            const active = pathname === item.to
            const Icon = item.icon
            return (
              <Link
                key={item.to}
                to={item.to}
                aria-label={item.label}
                title={item.label}
                className={cn(
                  'relative flex items-center gap-1.5 rounded-full px-3.5 py-2.5 text-xs font-medium transition-all duration-200',
                  active ? 'pill-primary' : 'text-ink-muted hover:bg-black/[0.04]',
                )}
              >
                <Icon className="size-4 shrink-0" />
                {active && <span className="whitespace-nowrap">{item.label}</span>}
                {item.to === '/me' && user.over_limit && (
                  <span
                    className={cn(
                      'size-1.5 rounded-full',
                      active ? 'bg-rose-300' : 'bg-rose',
                    )}
                  />
                )}
              </Link>
            )
          })}
        </nav>
      </div>
    </div>
  )
}
