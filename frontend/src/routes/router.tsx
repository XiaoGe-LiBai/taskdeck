import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Outlet,
  createRootRoute,
  createRoute,
  createRouter,
  useNavigate,
  useRouterState,
} from '@tanstack/react-router'
import { AlertTriangle, Compass } from 'lucide-react'
import { useEffect } from 'react'
import type { UserProfile } from '@/lib/api/types.gen'
import { authLogout, authMe, getHealth } from '@/lib/api/sdk.gen'
import { AppShell } from '@/components/AppShell'
import { Card, EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { ActivitiesView } from '@/features/activities/ActivitiesView'
import { createAdminRoutes } from '@/features/admin/routes'
import { LoginView } from '@/features/auth/LoginView'
import { DashboardView } from '@/features/dashboard/DashboardView'
import { MeView } from '@/features/me/MeView'
import { PointsView } from '@/features/points/PointsView'
import { PublicRebindView } from '@/features/rebind/PublicRebindView'
import { setUnauthorizedHandler, unwrapOrThrow } from '@/lib/apiClient'
import { broadcastAuthEvent, setStoredToken, subscribeAuthSync } from '@/lib/auth'

function AuthLoadingSkeleton() {
  return (
    <div className="min-h-dvh pb-16">
      <div className="border-b border-line bg-bg/80 backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-[1360px] items-center justify-between px-4 sm:px-6 lg:px-8">
          <div className="skeleton-block h-8 w-36 rounded-full" />
          <div className="flex items-center gap-2">
            <div className="skeleton-block h-8 w-24 rounded-full" />
            <div className="skeleton-block size-9 rounded-full" />
          </div>
        </div>
      </div>
      <div className="mx-auto max-w-[1360px] px-4 pt-6 sm:px-6 lg:flex lg:gap-8 lg:px-8 lg:pt-8">
        <div className="hidden w-56 shrink-0 lg:block">
          <div className="skeleton-block h-72 w-full rounded-[24px]" />
        </div>
        <div className="flex flex-1 flex-col gap-5">
          <div className="grid gap-5 lg:grid-cols-12">
            <div className="skeleton-block h-64 lg:col-span-7" />
            <div className="skeleton-block h-64 lg:col-span-5" />
          </div>
          <div className="skeleton-block h-56" />
        </div>
      </div>
    </div>
  )
}

function LoginRedirectView() {
  const navigate = useNavigate()
  useEffect(() => {
    navigate({ to: '/', replace: true })
  }, [navigate])
  return <AuthLoadingSkeleton />
}

function getSafeRedirect(searchStr: string): string | null {
  try {
    const params = new URLSearchParams(searchStr)
    const raw = (params.get('redirect') ?? '').trim()
    if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw === '/login') {
      return null
    }
    return raw
  } catch {
    return null
  }
}

function isAdminPath(path: string): boolean {
  return path === '/admin' || path.startsWith('/admin/')
}

function AuthGateLayout() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const pathname = useRouterState({ select: (s) => s.location.pathname })
  const searchStr = useRouterState({ select: (s) => s.location.searchStr })
  const isPublicRebind = pathname === '/rebind' || pathname.startsWith('/rebind/')

  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: async () => unwrapOrThrow(await authMe()),
    enabled: !isPublicRebind,
    retry: false,
    staleTime: 30_000,
  })

  const healthQuery = useQuery({
    queryKey: ['health'],
    queryFn: async () => unwrapOrThrow(await getHealth()),
    enabled: !isPublicRebind,
    staleTime: 30_000,
  })

  useEffect(() => {
    const clearSessionLocal = () => {
      setStoredToken(null)
      qc.setQueryData<UserProfile | null>(['me'], null)
      qc.removeQueries({ predicate: (query) => query.queryKey[0] !== 'me' })
    }
    setUnauthorizedHandler(clearSessionLocal)
    const unsubscribe = subscribeAuthSync((type) => {
      if (type === 'logout') {
        clearSessionLocal()
      } else if (type === 'login' || type === 'refresh') {
        qc.invalidateQueries({ queryKey: ['me'] })
      }
    })
    return () => {
      setUnauthorizedHandler(null)
      unsubscribe()
    }
  }, [qc])

  const handleLogout = async () => {
    try {
      await authLogout()
    } catch {
      // Ignore logout network failure
    }
    setStoredToken(null)
    broadcastAuthEvent('logout')
    await qc.cancelQueries()
    qc.setQueryData<UserProfile | null>(['me'], null)
    qc.removeQueries({ predicate: (query) => query.queryKey[0] !== 'me' })
  }

  if (isPublicRebind) {
    return <Outlet />
  }

  if (meQuery.isLoading) {
    return <AuthLoadingSkeleton />
  }

  if (meQuery.isError || !meQuery.data) {
    return (
      <LoginView
        onSuccess={(res) => {
          broadcastAuthEvent('login')
          qc.setQueryData(['me'], res.user)
          qc.invalidateQueries({ queryKey: ['me'] })
          const redirectTarget = getSafeRedirect(searchStr)
          if (res.user.role === 'admin') {
            if (redirectTarget) {
              navigate({ to: redirectTarget as string, replace: true })
            } else if (pathname === '/login' || pathname === '/') {
              navigate({ to: '/admin', replace: true })
            }
          } else {
            if (redirectTarget && !isAdminPath(redirectTarget)) {
              navigate({ to: redirectTarget as string, replace: true })
            } else if (pathname === '/login' || isAdminPath(pathname)) {
              navigate({ to: '/', replace: true })
            }
          }
        }}
      />
    )
  }

  return (
    <AppShell
      user={meQuery.data}
      arch={healthQuery.data?.arch ?? 'AMD64'}
      runtimeState={healthQuery.data?.runtime ?? 'STANDBY'}
      onLogout={handleLogout}
    >
      <Outlet />
    </AppShell>
  )
}

function NotFoundCard() {
  const navigate = useNavigate()
  return (
    <EmptyState
      icon={<Compass className="size-5" />}
      code="404 · NOT FOUND"
      title="页面不存在"
      description="当前路径没有匹配的控制台模块，请返回总览页。"
      action={<PillButton onClick={() => navigate({ to: '/' })}>返回总览</PillButton>}
    />
  )
}

function ErrorCard({ error, reset }: { error: unknown; reset: () => void }) {
  const message = error instanceof Error ? error.message : '未知渲染异常'
  return (
    <div className="flex min-h-dvh items-center justify-center p-6">
      <Card className="max-w-md text-center">
        <div className="mx-auto flex size-12 items-center justify-center rounded-2xl bg-rose-soft text-rose">
          <AlertTriangle className="size-5" />
        </div>
        <MonoLabel className="mt-4 block text-rose">RUNTIME ERROR</MonoLabel>
        <h2 className="mt-2 text-lg font-semibold text-ink">界面渲染发生异常</h2>
        <p className="mt-1 text-xs text-ink-muted">{message}</p>
        <PillButton className="mt-5" onClick={reset}>
          重新加载
        </PillButton>
      </Card>
    </div>
  )
}

const rootRoute = createRootRoute({
  component: AuthGateLayout,
  notFoundComponent: NotFoundCard,
  errorComponent: ErrorCard,
})

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/',
  component: DashboardView,
})

const pointsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/points',
  component: PointsView,
})

const activitiesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/activities',
  component: ActivitiesView,
})

const meRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/me',
  component: MeView,
})

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/login',
  component: LoginRedirectView,
})

const rebindRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/rebind/$token',
  component: PublicRebindView,
})

const routeTree = rootRoute.addChildren([
  indexRoute,
  pointsRoute,
  activitiesRoute,
  meRoute,
  loginRoute,
  rebindRoute,
  ...createAdminRoutes(rootRoute),
])

export const router = createRouter({ routeTree })

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router
  }
}
