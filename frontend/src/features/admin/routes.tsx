import { createRoute, type AnyRoute } from '@tanstack/react-router'
import { AdminActivitiesPage } from '@/features/admin/pages/AdminActivitiesPage'
import { AdminCardsPage } from '@/features/admin/pages/AdminCardsPage'
import { AdminEndpointsPage } from '@/features/admin/pages/AdminEndpointsPage'
import { AdminOverviewPage } from '@/features/admin/pages/AdminOverviewPage'
import { AdminProductsPage } from '@/features/admin/pages/AdminProductsPage'
import { AdminRuntimePage } from '@/features/admin/pages/AdminRuntimePage'
import { AdminSettingsPage } from '@/features/admin/pages/AdminSettingsPage'
import { AdminUsersPage } from '@/features/admin/pages/AdminUsersPage'

export function createAdminRoutes(parentRoute: AnyRoute): AnyRoute[] {
  const adminOverviewRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin',
    component: AdminOverviewPage,
  })

  const adminUsersRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/users',
    component: AdminUsersPage,
  })

  const adminCardsRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/cards',
    component: AdminCardsPage,
  })

  const adminProductsRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/products',
    component: AdminProductsPage,
  })

  const adminActivitiesRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/activities',
    component: AdminActivitiesPage,
  })

  const adminSettingsRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/settings',
    component: AdminSettingsPage,
  })

  const adminEndpointsRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/endpoints',
    component: AdminEndpointsPage,
  })

  const adminRuntimeRoute = createRoute({
    getParentRoute: () => parentRoute,
    path: '/admin/runtime',
    component: AdminRuntimePage,
  })

  return [
    adminOverviewRoute,
    adminUsersRoute,
    adminCardsRoute,
    adminProductsRoute,
    adminActivitiesRoute,
    adminSettingsRoute,
    adminEndpointsRoute,
    adminRuntimeRoute,
  ]
}
