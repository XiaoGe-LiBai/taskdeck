import { createContext, useCallback, useContext, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { UserProfile } from '@/lib/api/types.gen'
import { useQuery } from '@tanstack/react-query'
import { Link, useRouterState } from '@tanstack/react-router'
import {
  Activity,
  CreditCard,
  Eye,
  EyeOff,
  LayoutDashboard,
  Link2,
  Package,
  Settings,
  ShieldAlert,
  Sliders,
  Terminal,
  Users,
} from 'lucide-react'
import { authMe } from '@/lib/api/sdk.gen'
import { BlurText } from '@/components/animations/BlurText'
import { Card } from '@/components/ui/Card'
import { EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { useAdminPrefs } from '@/features/admin/lib/adminPrefs'
import { unwrapOrThrow } from '@/lib/apiClient'
import { useAppearance, type DensityPreset, type RadiusPreset } from '@/lib/appearance'
import { cn } from '@/lib/utils'

interface AdminNavItem {
  to: string
  label: string
  icon: React.ComponentType<{ className?: string }>
  exact?: boolean
}

export const ADMIN_NAV_ITEMS: ReadonlyArray<AdminNavItem> = [
  { to: '/admin', label: '概览', icon: LayoutDashboard, exact: true },
  { to: '/admin/users', label: '用户与准入', icon: Users },
  { to: '/admin/cards', label: '卡密批次', icon: CreditCard },
  { to: '/admin/products', label: '商品与订单', icon: Package },
  { to: '/admin/activities', label: '活动管理', icon: Activity },
  { to: '/admin/settings', label: '系统参数', icon: Settings },
  { to: '/admin/endpoints', label: '服务节点', icon: Link2 },
  { to: '/admin/runtime', label: '调度与日志', icon: Terminal },
]

const AdminMeContext = createContext<UserProfile | null>(null)
const AdminActionsTargetContext = createContext<HTMLDivElement | null>(null)

export function useAdminMe(): UserProfile | null {
  return useContext(AdminMeContext)
}

export function AdminHeaderActions({ children }: { children: React.ReactNode }) {
  const target = useContext(AdminActionsTargetContext)
  if (!target) return null
  return createPortal(children, target)
}

function AdminLayoutSkeleton() {
  return (
    <div className="flex min-w-0 flex-col gap-5">
      <div className="glass-card h-28 animate-pulse" />
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div className="glass-card h-28 animate-pulse" />
        <div className="glass-card h-28 animate-pulse" />
        <div className="glass-card h-28 animate-pulse" />
        <div className="glass-card h-28 animate-pulse" />
      </div>
      <div className="glass-card h-64 animate-pulse" />
    </div>
  )
}

export function AdminLayout({
  eyebrow = 'ADMIN CONSOLE',
  title,
  description,
  actions,
  children,
}: {
  eyebrow?: string
  title: string
  description?: string
  actions?: React.ReactNode
  children: React.ReactNode
}) {
  const pathname = useRouterState({ select: (s) => s.location.pathname })
  const [actionsTarget, setActionsTarget] = useState<HTMLDivElement | null>(null)
  const [tuneOpen, setTuneOpen] = useState(false)
  const { radius, density, setRadius, setDensity } = useAppearance()
  const { maskSensitive, toggleMaskSensitive } = useAdminPrefs()
  const navRef = useRef<HTMLElement | null>(null)
  const itemRefs = useRef<Record<string, HTMLAnchorElement | null>>({})
  const [navPill, setNavPill] = useState<{
    left: number
    top: number
    width: number
    height: number
    ready: boolean
  }>({ left: 0, top: 0, width: 0, height: 0, ready: false })

  const activeAdminKey =
    ADMIN_NAV_ITEMS.find((item) =>
      item.exact ? pathname === item.to : pathname === item.to || pathname.startsWith(`${item.to}/`),
    )?.to ?? null

  const measureNav = useCallback(() => {
    if (!activeAdminKey) {
      setNavPill((prev) => (prev.ready ? { ...prev, ready: false } : prev))
      return
    }
    const el = itemRefs.current[activeAdminKey]
    if (!el) return
    setNavPill({
      left: el.offsetLeft,
      top: el.offsetTop,
      width: el.offsetWidth,
      height: el.offsetHeight,
      ready: true,
    })
  }, [activeAdminKey])

  useLayoutEffect(() => {
    measureNav()
    const nav = navRef.current
    if (!nav || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => measureNav())
    ro.observe(nav)
    return () => ro.disconnect()
  }, [measureNav])

  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: async () => unwrapOrThrow(await authMe()),
    retry: false,
    staleTime: 30_000,
  })

  if (meQuery.isPending || meQuery.isLoading) {
    return <AdminLayoutSkeleton />
  }

  if (meQuery.isError || !meQuery.data || meQuery.data.role !== 'admin') {
    return (
      <div className="mx-auto max-w-xl py-8">
        <EmptyState
          icon={<ShieldAlert className="size-6 text-rose" />}
          code="403 · FORBIDDEN"
          title="需要管理员权限"
          description="当前账号不具备运营后台访问权限，或登录会话尚未建立。请返回总览或使用管理员账号登录。"
          action={
            <PillButton asChild>
              <Link to="/">返回总览</Link>
            </PillButton>
          }
        />
      </div>
    )
  }

  const me = meQuery.data

  return (
    <AdminMeContext.Provider value={me}>
      <AdminActionsTargetContext.Provider value={actionsTarget}>
        <div className="flex min-w-0 flex-col gap-5">
          <Card className="p-4 sm:p-5">
            <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <MonoLabel>{eyebrow}</MonoLabel>
                  <span className="font-mono text-[10px] text-ink-faint">·</span>
                  <span className="font-mono text-[10px] text-ink-faint truncate">{me.email}</span>
                  <button
                    type="button"
                    onClick={toggleMaskSensitive}
                    className={cn(
                      'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[10px] transition-colors cursor-pointer',
                      maskSensitive
                        ? 'border-violet/30 bg-violet-soft text-violet'
                        : 'border-line bg-bg/70 text-ink-faint hover:text-ink',
                    )}
                    title="按需掩码敏感变量（YYB_SERVER / Token / UID）"
                  >
                    {maskSensitive ? <EyeOff className="size-3" /> : <Eye className="size-3" />}
                    {maskSensitive ? '脱敏中' : '脱敏'}
                  </button>
                  <div className="relative">
                    <button
                      type="button"
                      onClick={() => setTuneOpen((v) => !v)}
                      className={cn(
                        'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[10px] transition-colors cursor-pointer',
                        tuneOpen
                          ? 'border-pill/30 bg-pill text-white dark:text-[#141416]'
                          : 'border-line bg-bg/70 text-ink-faint hover:text-ink',
                      )}
                      title="微调圆角与界面密度（CSS 变量）"
                    >
                      <Sliders className="size-3" />
                      外观微调
                    </button>
                    {tuneOpen && (
                      <>
                        <div className="fixed inset-0 z-40" onClick={() => setTuneOpen(false)} />
                        <div
                          style={{ backgroundColor: 'var(--color-modal-surface)' }}
                          className="motion-toast-enter absolute left-0 top-7 z-50 w-64 rounded-[20px] border border-line-strong p-3.5 shadow-[var(--shadow-soft-hover)]"
                        >
                          <div className="font-mono text-[10px] text-ink-faint uppercase">
                            RADIUS · 圆角微调
                          </div>
                          <div className="mt-1.5 grid grid-cols-3 gap-1">
                            {(
                              [
                                ['compact', '紧凑'],
                                ['normal', '标准'],
                                ['round', '圆润'],
                              ] as ReadonlyArray<[RadiusPreset, string]>
                            ).map(([val, lbl]) => (
                              <button
                                key={val}
                                type="button"
                                onClick={() => setRadius(val)}
                                className={cn(
                                  'rounded-full py-1 text-[11px] font-medium transition-colors cursor-pointer',
                                  radius === val
                                    ? 'bg-pill text-white dark:text-[#141416]'
                                    : 'bg-bg/70 text-ink-muted hover:text-ink',
                                )}
                              >
                                {lbl}
                              </button>
                            ))}
                          </div>

                          <div className="mt-3 font-mono text-[10px] text-ink-faint uppercase">
                            DENSITY · 密度微调
                          </div>
                          <div className="mt-1.5 grid grid-cols-3 gap-1">
                            {(
                              [
                                ['compact', '紧凑'],
                                ['normal', '标准'],
                                ['spacious', '宽松'],
                              ] as ReadonlyArray<[DensityPreset, string]>
                            ).map(([val, lbl]) => (
                              <button
                                key={val}
                                type="button"
                                onClick={() => setDensity(val)}
                                className={cn(
                                  'rounded-full py-1 text-[11px] font-medium transition-colors cursor-pointer',
                                  density === val
                                    ? 'bg-pill text-white dark:text-[#141416]'
                                    : 'bg-bg/70 text-ink-muted hover:text-ink',
                                )}
                              >
                                {lbl}
                              </button>
                            ))}
                          </div>
                        </div>
                      </>
                    )}
                  </div>
                </div>
                <h1 className="mt-1.5 min-h-[28px] text-xl font-semibold tracking-tight text-ink sm:text-2xl">
                  <BlurText key={title} text={title} delay={20} stepDuration={0.28} blur={4} distance={8} />
                </h1>
                {description && <p className="mt-1 text-sm text-ink-muted">{description}</p>}
              </div>
              <div
                ref={setActionsTarget}
                className="flex shrink-0 flex-wrap items-center gap-2 empty:hidden"
              >
                {actions}
              </div>
            </div>

            <nav
              ref={navRef}
              aria-label="运营后台导航"
              className="relative -mx-1 mt-4 flex items-center gap-1.5 overflow-x-auto px-1 pb-1 sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 sm:pb-0"
            >
              {navPill.ready && (
                <span
                  aria-hidden="true"
                  className="pill-primary pointer-events-none absolute left-0 top-0 rounded-full"
                  style={{
                    width: `${navPill.width}px`,
                    height: `${navPill.height}px`,
                    transform: `translate(${navPill.left}px, ${navPill.top}px)`,
                    transition:
                      'transform 220ms cubic-bezier(0.22, 1, 0.36, 1), width 220ms cubic-bezier(0.22, 1, 0.36, 1)',
                  }}
                />
              )}
              {ADMIN_NAV_ITEMS.map((item) => {
                const Icon = item.icon
                const active = item.to === activeAdminKey
                return (
                  <Link
                    key={item.to}
                    to={item.to as string}
                    ref={(node: HTMLAnchorElement | null) => {
                      itemRefs.current[item.to] = node
                    }}
                    className={cn(
                      'relative z-10 inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 py-2 text-xs font-medium whitespace-nowrap transition-colors duration-200',
                      active
                        ? navPill.ready
                          ? 'text-white dark:text-[#141416]'
                          : 'pill-primary'
                        : 'border border-line bg-white/75 text-ink-muted hover:border-line-strong hover:bg-white hover:text-ink',
                    )}
                  >
                    <Icon className="size-3.5 shrink-0" />
                    <span>{item.label}</span>
                  </Link>
                )
              })}
            </nav>
          </Card>

          {children}
        </div>
      </AdminActionsTargetContext.Provider>
    </AdminMeContext.Provider>
  )
}
