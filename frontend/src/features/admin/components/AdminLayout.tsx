import { createContext, useContext, useState } from 'react'
import { createPortal } from 'react-dom'
import type { UserProfile } from '@/lib/api/types.gen'
import { useQuery } from '@tanstack/react-query'
import { Link, useRouterState } from '@tanstack/react-router'
import {
  Activity,
  CreditCard,
  LayoutDashboard,
  Link2,
  Package,
  Settings,
  ShieldAlert,
  Terminal,
  Users,
} from 'lucide-react'
import { authMe } from '@/lib/api/sdk.gen'
import { Card } from '@/components/ui/Card'
import { EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { unwrapOrThrow } from '@/lib/apiClient'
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
                </div>
                <h1 className="mt-1.5 text-xl font-semibold tracking-tight text-ink sm:text-2xl">
                  {title}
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
              aria-label="运营后台导航"
              className="-mx-1 mt-4 flex items-center gap-1.5 overflow-x-auto px-1 pb-1 sm:mx-0 sm:flex-wrap sm:overflow-visible sm:px-0 sm:pb-0"
            >
              {ADMIN_NAV_ITEMS.map((item) => {
                const Icon = item.icon
                const active = item.exact
                  ? pathname === item.to
                  : pathname === item.to || pathname.startsWith(`${item.to}/`)
                return (
                  <Link
                    key={item.to}
                    to={item.to as string}
                    className={cn(
                      'inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 py-2 text-xs font-medium whitespace-nowrap transition-all duration-200',
                      active
                        ? 'pill-primary'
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
