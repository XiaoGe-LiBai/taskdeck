import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import type { UserProfile } from '@/lib/api/types.gen'
import { Link, useRouterState } from '@tanstack/react-router'
import {
  Activity,
  AlertTriangle,
  Coins,
  Command,
  Compass,
  LayoutGrid,
  LogOut,
  Monitor,
  Moon,
  Shield,
  Sun,
  User,
} from 'lucide-react'
import { AnimatedNumber } from '@/components/ui/AnimatedNumber'
import { Badge } from '@/components/ui/Badge'
import { MembershipBadge } from '@/components/ui/MembershipBadge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { NotificationBell } from '@/components/ui/NotificationBell'
import { AdminCommandPalette } from '@/features/admin/components/AdminCommandPalette'
import { AdminRunningWidget } from '@/features/admin/components/AdminRunningWidget'
import { ADMIN_G_SHORTCUTS, useAdminShortcuts } from '@/features/admin/hooks/useAdminShortcuts'
import { useTheme } from '@/lib/theme'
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
  const { preference, cycleTheme } = useTheme()
  const themeLabel =
    preference === 'light' ? '亮色模式（点击切换暗色）' : preference === 'dark' ? '暗色模式（点击切换跟随系统）' : '跟随系统（点击切换亮色）'
  const isAdmin = user.role === 'admin'
  const [paletteOpen, setPaletteOpen] = useState(false)
  const togglePalette = useCallback(() => setPaletteOpen((v) => !v), [])
  const { gPending } = useAdminShortcuts({ enabled: isAdmin, onTogglePalette: togglePalette })
  const isAdminRoute = pathname === '/admin' || pathname.startsWith('/admin/')
  const isForbiddenAdmin = isAdminRoute && !isAdmin
  const activeNav = NAV_ITEMS.find((item) => item.to === pathname)
  const activeKey = isAdminRoute ? '/admin' : (activeNav?.to ?? null)
  const headerCode = isAdminRoute
    ? isAdmin
      ? 'ADMIN'
      : 'FORBIDDEN'
    : (activeNav?.code ?? 'DASHBOARD')

  // Smooth sliding capsule for desktop sidebar nav
  const sideNavRef = useRef<HTMLDivElement | null>(null)
  const sideItemRefs = useRef<Record<string, HTMLAnchorElement | null>>({})
  const [sidePill, setSidePill] = useState<{ top: number; height: number; ready: boolean }>({
    top: 0,
    height: 0,
    ready: false,
  })

  const measureSide = useCallback(() => {
    if (!activeKey) {
      setSidePill((prev) => (prev.ready ? { ...prev, ready: false } : prev))
      return
    }
    const el = sideItemRefs.current[activeKey]
    if (!el) {
      setSidePill((prev) => (prev.ready ? { ...prev, ready: false } : prev))
      return
    }
    setSidePill({ top: el.offsetTop, height: el.offsetHeight, ready: true })
  }, [activeKey])

  useLayoutEffect(() => {
    measureSide()
    const nav = sideNavRef.current
    if (!nav || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => measureSide())
    ro.observe(nav)
    return () => ro.disconnect()
  }, [measureSide, isAdmin])

  // Smooth sliding capsule for mobile floating dock
  const dockNavRef = useRef<HTMLElement | null>(null)
  const dockItemRefs = useRef<Record<string, HTMLAnchorElement | null>>({})
  const [dockPill, setDockPill] = useState<{ left: number; width: number; ready: boolean }>({
    left: 0,
    width: 0,
    ready: false,
  })

  const measureDock = useCallback(() => {
    const key = activeNav?.to ?? null
    if (!key) {
      setDockPill((prev) => (prev.ready ? { ...prev, ready: false } : prev))
      return
    }
    const el = dockItemRefs.current[key]
    if (!el) return
    setDockPill({ left: el.offsetLeft, width: el.offsetWidth, ready: true })
  }, [activeNav?.to])

  useLayoutEffect(() => {
    measureDock()
    const nav = dockNavRef.current
    if (!nav || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => measureDock())
    ro.observe(nav)
    return () => ro.disconnect()
  }, [measureDock])

  return (
    <div className="relative min-h-dvh pb-28 lg:pb-12">
      {/* Subtle GPU-only floating ambient aura */}
      <div className="ambient-aura-layer" aria-hidden="true">
        <span className="ambient-orb ambient-orb--1" />
        <span className="ambient-orb ambient-orb--2" />
        <span className="ambient-orb ambient-orb--3" />
      </div>

      {/* Top 2px route transition progress shimmer */}
      <div className="pointer-events-none fixed inset-x-0 top-0 z-50 h-[2px] overflow-hidden" aria-hidden="true">
        <div
          key={`route-bar-${pathname}`}
          className="route-progress-bar h-full w-full bg-gradient-to-r from-transparent via-amber to-violet opacity-80"
        />
      </div>

      <header className="sticky top-0 z-30 border-b border-line bg-bg/80 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-[1360px] items-center justify-between gap-2 px-4 sm:gap-4 sm:px-6 lg:px-8">
          <div className="flex min-w-0 items-center gap-2.5 sm:gap-3">
            <Link to="/" className="group flex shrink-0 items-center gap-2.5">
              <span className="brand-logo-mark pill-primary flex size-8 items-center justify-center rounded-xl">
                <Activity className="size-4" />
              </span>
              <span className="text-sm font-semibold tracking-tight text-ink">托管鸭</span>
            </Link>
            <span className="hidden h-4 w-px bg-line-strong sm:block" />
            <div className="hidden min-w-0 items-center gap-2 sm:flex">
              <span
                className={cn(
                  'size-1.5 rounded-full',
                  isForbiddenAdmin ? 'bg-rose' : 'bg-sage motion-dot-breathe',
                )}
              />
              <MonoLabel className="truncate">
                {runtimeState} / {headerCode} / {arch}
              </MonoLabel>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1 sm:gap-2.5">
            {isAdmin && (
              <>
                <button
                  type="button"
                  onClick={() => setPaletteOpen(true)}
                  className="hidden items-center gap-1.5 rounded-full border border-line bg-surface-soft px-3 py-1.5 text-xs text-ink-muted transition-colors hover:bg-surface hover:text-ink md:inline-flex cursor-pointer"
                  title="打开命令面板 (Ctrl+K)"
                >
                  <Command className="size-3.5" />
                  <span className="font-mono text-[10px]">Ctrl K</span>
                </button>
                <Link
                  to="/admin"
                  className={cn(
                    'inline-flex items-center gap-1 rounded-full px-2.5 py-1.5 text-xs font-medium transition-all duration-200 sm:gap-1.5 sm:px-3',
                    isAdminRoute
                      ? 'pill-primary'
                      : 'border border-line bg-surface-soft text-ink shadow-[0_1px_2px_rgba(24,24,27,0.03)] hover:bg-surface',
                  )}
                  title="进入运营后台"
                >
                  <Shield className="size-3.5 shrink-0" />
                  <span className="whitespace-nowrap">
                    <span className="hidden sm:inline">运营</span>后台
                  </span>
                </Link>
              </>
            )}

            <Link
              to="/points"
              className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-soft px-2.5 py-1.5 text-xs font-medium text-ink shadow-[0_1px_2px_rgba(24,24,27,0.03)] backdrop-blur-md transition-colors hover:bg-surface sm:gap-2 sm:px-3.5"
            >
              <span className="size-1.5 rounded-full bg-amber" />
              <span className="font-mono tabular-nums">
                <AnimatedNumber value={user.points_balance} formatter={formatPointsCompact} />
              </span>
              <MonoLabel className="hidden text-[10px] sm:inline">PTS</MonoLabel>
            </Link>

            <Link
              to="/me"
              className="hidden items-center gap-2 rounded-full border border-line bg-surface-soft py-1 pl-1.5 pr-3 transition-colors hover:bg-surface sm:flex"
              title="个人中心与车位管理"
            >
              <span className="flex size-6 items-center justify-center rounded-full bg-pill font-mono text-[10px] font-medium text-white dark:text-[#141416] uppercase">
                {(user.nickname || user.email).slice(0, 1)}
              </span>
              <span className="max-w-[110px] truncate text-xs font-medium text-ink">
                {user.nickname || user.email}
              </span>
              <MembershipBadge level={user.vip_level} compact />
              {user.over_limit && (
                <Badge tone="rose" className="px-1.5 py-0.5 text-[9px]" title="车位超限">
                  <AlertTriangle className="size-2.5" />
                  超限
                </Badge>
              )}
            </Link>

            <NotificationBell />

            <button
              type="button"
              onClick={cycleTheme}
              className="flex size-9 shrink-0 items-center justify-center rounded-full border border-line bg-surface-soft text-ink-muted transition-colors hover:bg-surface hover:text-ink active:scale-95 cursor-pointer"
              title={themeLabel}
              aria-label={themeLabel}
            >
              <span key={preference} className="theme-icon-pop inline-flex items-center justify-center">
                {preference === 'light' ? (
                  <Sun className="size-4" />
                ) : preference === 'dark' ? (
                  <Moon className="size-4" />
                ) : (
                  <Monitor className="size-4" />
                )}
              </span>
            </button>

            <button
              type="button"
              onClick={onLogout}
              className="flex size-9 shrink-0 items-center justify-center rounded-full border border-line bg-surface-soft text-ink-muted transition-colors hover:bg-surface hover:text-ink active:scale-95 cursor-pointer"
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
            <div ref={sideNavRef} className="relative flex flex-col gap-1.5">
              {sidePill.ready && (
                <span
                  aria-hidden="true"
                  className="pill-primary pointer-events-none absolute inset-x-0 top-0 rounded-full"
                  style={{
                    height: `${sidePill.height}px`,
                    transform: `translateY(${sidePill.top}px)`,
                    transition:
                      'transform 220ms cubic-bezier(0.22, 1, 0.36, 1), height 220ms cubic-bezier(0.22, 1, 0.36, 1)',
                  }}
                />
              )}
              {NAV_ITEMS.map((item) => {
                const active = pathname === item.to
                const Icon = item.icon
                return (
                  <Link
                    key={item.to}
                    to={item.to}
                    ref={(node: HTMLAnchorElement | null) => {
                      sideItemRefs.current[item.to] = node
                    }}
                    className={cn(
                      'group relative z-10 flex items-center gap-3 rounded-full px-3.5 py-2.5 text-sm font-medium transition-colors duration-200',
                      active
                        ? sidePill.ready
                          ? 'text-white dark:text-[#141416]'
                          : 'pill-primary'
                        : 'text-ink-muted hover:bg-black/[0.04] hover:text-ink',
                    )}
                  >
                    <Icon className="nav-icon-spring size-4 shrink-0" />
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
                    ref={(node: HTMLAnchorElement | null) => {
                      sideItemRefs.current['/admin'] = node
                    }}
                    className={cn(
                      'relative z-10 flex items-center gap-3 rounded-full px-3.5 py-2.5 text-sm font-medium transition-colors duration-200',
                      isAdminRoute
                        ? sidePill.ready
                          ? 'text-white dark:text-[#141416]'
                          : 'pill-primary'
                        : 'text-ink-muted hover:bg-black/[0.04] hover:text-ink',
                    )}
                  >
                    <Shield className="size-4 shrink-0" />
                    <span className="truncate">运营后台</span>
                  </Link>
                </>
              )}
            </div>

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

        <main className="min-w-0 flex-1">
          {(user as UserProfile & { must_change_password?: boolean }).must_change_password && (
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber/30 bg-amber-soft/75 px-4 py-2.5 text-xs text-ink">
              <div className="flex items-center gap-2">
                <AlertTriangle className="size-4 shrink-0 text-amber" />
                <span>您当前使用的是临时密码，请在 24 小时内修改为自定义密码以保障账号安全。</span>
              </div>
              <Link
                to="/me"
                className="rounded-full border border-amber/35 bg-surface px-3 py-1 font-medium text-ink transition-colors hover:bg-surface-soft"
              >
                前往修改密码
              </Link>
            </div>
          )}
          <div key={pathname} className="motion-page-enter">
            {children}
          </div>
        </main>
      </div>

      {/* Mobile Floating Capsule Dock */}
      <div className="mobile-dock-safe pointer-events-none fixed inset-x-0 bottom-0 z-40 flex justify-center px-4 lg:hidden">
        <nav
          ref={dockNavRef}
          className="pointer-events-auto relative flex items-center gap-1 rounded-full border border-line-strong bg-surface/92 p-1.5 shadow-[var(--shadow-dock)] backdrop-blur-2xl"
          aria-label="主导航"
        >
          {dockPill.ready && (
            <span
              aria-hidden="true"
              className="pill-primary pointer-events-none absolute bottom-1.5 top-1.5 left-0 rounded-full"
              style={{
                width: `${dockPill.width}px`,
                transform: `translateX(${dockPill.left}px)`,
                transition:
                  'transform 220ms cubic-bezier(0.22, 1, 0.36, 1), width 220ms cubic-bezier(0.22, 1, 0.36, 1)',
              }}
            />
          )}
          {NAV_ITEMS.map((item) => {
            const active = pathname === item.to
            const Icon = item.icon
            return (
              <Link
                key={item.to}
                to={item.to}
                ref={(node: HTMLAnchorElement | null) => {
                  dockItemRefs.current[item.to] = node
                }}
                aria-label={item.label}
                title={item.label}
                className={cn(
                  'relative z-10 flex items-center gap-1.5 rounded-full px-3.5 py-2.5 text-xs font-medium transition-colors duration-200',
                  active
                    ? dockPill.ready
                      ? 'text-white dark:text-[#141416]'
                      : 'pill-primary'
                    : 'text-ink-muted hover:bg-black/[0.04]',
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

      {/* Admin-only power tools: Command Palette (Ctrl+K), Running Widget, G+Key Chord Hint */}
      {isAdmin && (
        <>
          <AdminCommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
          <AdminRunningWidget enabled={isAdmin} />
          {gPending && (
            <div className="motion-toast-enter pointer-events-none fixed bottom-24 left-1/2 z-50 -translate-x-1/2 rounded-full border border-white/12 bg-[#18181B]/95 px-4 py-2 font-mono text-[11px] text-white shadow-xl backdrop-blur-xl lg:bottom-6">
              <span className="mr-2 font-semibold text-amber-300">G →</span>
              {ADMIN_G_SHORTCUTS.map((s) => `${s.key}:${s.label.slice(0, 2)}`).join(' · ')}
            </div>
          )}
        </>
      )}
    </div>
  )
}
