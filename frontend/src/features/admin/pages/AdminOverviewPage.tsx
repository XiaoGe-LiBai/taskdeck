import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import {
  Activity,
  ArrowRight,
  CreditCard,
  Link2,
  Package,
  RefreshCw,
  Settings,
  ShoppingBag,
  Terminal,
  Users,
} from 'lucide-react'
import {
  adminGetOverviewStats,
  adminListActivities,
  adminListAuditLogs,
  adminListEndpoints,
  adminListOrders,
  adminListRuntimeJobs,
  adminListUsers,
} from '@/lib/api/sdk.gen'
import { Badge } from '@/components/ui/Badge'
import { Card, CardHeaderMeta, EmptyState } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { unwrapOrThrow, extractApiError } from '@/lib/apiClient'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  AdminErrorCard,
  AdminListSkeleton,
  AdminNoticeBanner,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'

const QUICK_LINKS: ReadonlyArray<{
  to: string
  title: string
  subtitle: string
  icon: React.ComponentType<{ className?: string }>
}> = [
  { to: '/admin/users', title: '用户与准入', subtitle: 'VIP、车位、积分调账、邀请码与白名单', icon: Users },
  { to: '/admin/cards', title: '卡密批次', subtitle: '批量制卡（≤500）、一次性导出与作废', icon: CreditCard },
  { to: '/admin/products', title: '商品与订单', subtitle: '套餐商品配置与全量支付订单查询', icon: Package },
  { to: '/admin/activities', title: '活动管理', subtitle: 'QingLong / YYB 绑定活动、扣费与截止时间', icon: Activity },
  { to: '/admin/settings', title: '系统参数', subtitle: '签到奖励、惊喜池、翻牌限制与 VIP 经济系数', icon: Settings },
  { to: '/admin/endpoints', title: '服务节点', subtitle: 'QingLong / YYB 凭据掩码、测连与 SSRF 校验', icon: Link2 },
  { to: '/admin/runtime', title: '调度与日志', subtitle: '任务触发、实时 SSE 日志流与操作审计', icon: Terminal },
]

export function AdminOverviewPage() {
  return (
    <AdminLayout
      title="运营概览"
      description="TaskDeck v2 全局运行态、集成节点健康与近期管理审计摘要。"
    >
      <AdminOverviewContent />
    </AdminLayout>
  )
}

function AdminOverviewContent() {
  const usersQuery = useQuery({
    queryKey: ['admin-overview-users'],
    queryFn: async () => unwrapOrThrow(await adminListUsers({ query: { page: 1, size: 1 } })),
  })
  const ordersQuery = useQuery({
    queryKey: ['admin-overview-orders'],
    queryFn: async () => unwrapOrThrow(await adminListOrders({ query: { page: 1, size: 1 } })),
  })
  const activitiesQuery = useQuery({
    queryKey: ['admin-overview-activities'],
    queryFn: async () => unwrapOrThrow(await adminListActivities()),
  })
  const endpointsQuery = useQuery({
    queryKey: ['admin-endpoints'],
    queryFn: async () => unwrapOrThrow(await adminListEndpoints()),
  })
  const jobsQuery = useQuery({
    queryKey: ['admin-runtime-jobs'],
    queryFn: async () => unwrapOrThrow(await adminListRuntimeJobs()),
  })
  const auditQuery = useQuery({
    queryKey: ['admin-overview-audit'],
    queryFn: async () => unwrapOrThrow(await adminListAuditLogs({ query: { page: 1, size: 6 } })),
  })
  const statsQuery = useQuery({
    queryKey: ['admin-overview-stats'],
    queryFn: async () => unwrapOrThrow(await adminGetOverviewStats()),
  })

  const isLoading =
    usersQuery.isLoading ||
    ordersQuery.isLoading ||
    activitiesQuery.isLoading ||
    endpointsQuery.isLoading ||
    jobsQuery.isLoading

  const firstError =
    usersQuery.error ??
    ordersQuery.error ??
    activitiesQuery.error ??
    endpointsQuery.error ??
    jobsQuery.error

  const refetchAll = () => {
    void usersQuery.refetch()
    void ordersQuery.refetch()
    void activitiesQuery.refetch()
    void endpointsQuery.refetch()
    void jobsQuery.refetch()
    void auditQuery.refetch()
    void statsQuery.refetch()
  }

  const endpoints = endpointsQuery.data?.items ?? []
  const degradedEndpoints = endpoints.filter((ep) => ep.status === 'degraded')
  const lanEndpoints = endpoints.filter((ep) => ep.lan_warning)
  const enabledEndpoints = endpoints.filter((ep) => ep.enabled)
  const allStandby =
    endpoints.length === 0 ||
    (enabledEndpoints.length > 0 && enabledEndpoints.every((ep) => ep.status === 'standby'))

  const jobs = jobsQuery.data?.items ?? []
  const activeJobs = jobsQuery.data?.active_count ?? 0
  const schedulerStatus = jobsQuery.data?.scheduler_status ?? 'unknown'

  return (
    <>
      <AdminHeaderActions>
        <PillButton variant="secondary" size="sm" onClick={refetchAll}>
          <RefreshCw className="size-3.5" />
          刷新数据
        </PillButton>
      </AdminHeaderActions>
      {isLoading ? (
        <AdminListSkeleton rows={4} />
      ) : firstError ? (
        <AdminErrorCard
          title="无法加载运营概览"
          message={extractApiError(firstError)}
          onRetry={refetchAll}
        />
      ) : (
        <div className="flex flex-col gap-5">
          {degradedEndpoints.length > 0 && (
            <AdminNoticeBanner
              tone="rose"
              code="DEGRADED · KEY_MISMATCH"
              title={`检测到 ${degradedEndpoints.length} 个降级服务节点`}
              description="部分节点凭据解密失败 ([KEY_MISMATCH]) 或最近测连失败，请前往服务节点重新录入凭据或排查可达性。"
              action={
                <PillButton size="sm" variant="danger" asChild>
                  <Link to={'/admin/endpoints' as string}>前往处理</Link>
                </PillButton>
              }
            />
          )}

          {allStandby && (
            <AdminNoticeBanner
              tone="amber"
              code="STANDBY"
              title="外部集成处于 STANDBY 待命模式"
              description="当前尚未激活 QingLong / YYB 外部上游节点，站点核心积分、签到、兑换与本地任务调度仍正常运行。"
              action={
                <PillButton size="sm" variant="amber" asChild>
                  <Link to={'/admin/endpoints' as string}>配置服务节点</Link>
                </PillButton>
              }
            />
          )}

          {lanEndpoints.length > 0 && (
            <AdminNoticeBanner
              tone="amber"
              code="LAN"
              title={`存在 ${lanEndpoints.length} 个内网地址服务节点`}
              description="已触发 RFC1918 / 本地域名 LAN 提示，请确认运行容器具备访问对应内网地址的网络连通性。"
            />
          )}

          <div className="motion-list-stagger grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <Card>
              <CardHeaderMeta
                eyebrow="USERS"
                right={<Users className="size-4 text-ink-muted" />}
              />
              <div className="mt-3 font-mono text-3xl font-semibold tabular-nums text-ink">
                {usersQuery.data?.total ?? 0}
              </div>
              <p className="mt-1 text-xs text-ink-muted">注册用户总数</p>
            </Card>

            <Card>
              <CardHeaderMeta
                eyebrow="ORDERS"
                right={<ShoppingBag className="size-4 text-ink-muted" />}
              />
              <div className="mt-3 font-mono text-3xl font-semibold tabular-nums text-ink">
                {ordersQuery.data?.total ?? 0}
              </div>
              <p className="mt-1 text-xs text-ink-muted">累计商品与支付订单</p>
            </Card>

            <Card>
              <CardHeaderMeta
                eyebrow="ACTIVITIES"
                right={<Activity className="size-4 text-ink-muted" />}
              />
              <div className="mt-3 font-mono text-3xl font-semibold tabular-nums text-ink">
                {activitiesQuery.data?.total ?? 0}
              </div>
              <p className="mt-1 text-xs text-ink-muted">
                已启用{' '}
                {(activitiesQuery.data?.items ?? []).filter((a) => a.status === 'enabled').length}{' '}
                项活动
              </p>
            </Card>

            <Card>
              <CardHeaderMeta
                eyebrow="SCHEDULER"
                right={<StatusBadge status={schedulerStatus} />}
              />
              <div className="mt-3 font-mono text-3xl font-semibold tabular-nums text-ink">
                {activeJobs} / {jobs.length}
              </div>
              <p className="mt-1 text-xs text-ink-muted">已启用调度任务 / 总任务数</p>
            </Card>
          </div>

          {statsQuery.data && (() => {
            const st = statsQuery.data as {
              economy?: Record<string, unknown>
              storage?: Record<string, unknown>
            }
            const eco = st.economy ?? {}
            const sto = st.storage ?? {}
            const issued7d = Number(eco.issued_7d ?? 0)
            const spent7d = Number(eco.spent_7d ?? 0)
            const net7d = Number(eco.net_7d ?? 0)
            const totalBal = Number(eco.total_balance ?? 0)
            const unusedCards = Number(eco.unused_cards_count ?? 0)
            const vipOrders = Number(eco.vip_orders_count ?? 0)
            const dbSizeMb = Number(sto.db_size_mb ?? 0)
            const secretSource = String(sto.secret_source ?? 'runtime_secret_file')
            const latestBackup = sto.last_backup_at ? String(sto.last_backup_at) : '尚未生成'
            return (
              <Card>
                <CardHeaderMeta
                  eyebrow="ECONOMY & BACKUP"
                  title="近 7 日积分经济与运维快照"
                  right={
                    <Badge tone={sto.last_backup_at ? 'sage' : 'amber'}>
                      备份：{latestBackup}
                    </Badge>
                  }
                />
                <div className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="rounded-2xl border border-line bg-surface-soft px-3.5 py-3">
                    <MonoLabel className="text-[10px]">7D ISSUED / SPENT</MonoLabel>
                    <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-ink">
                      +{formatPoints(issued7d)} / -{formatPoints(spent7d)}
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-muted">
                      净增 {net7d >= 0 ? '+' : ''}{formatPoints(net7d)} PTS
                    </div>
                  </div>
                  <div className="rounded-2xl border border-line bg-surface-soft px-3.5 py-3">
                    <MonoLabel className="text-[10px]">TOTAL FLOAT</MonoLabel>
                    <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-ink">
                      {formatPoints(totalBal)} PTS
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-muted">全站用户余额存量</div>
                  </div>
                  <div className="rounded-2xl border border-line bg-surface-soft px-3.5 py-3">
                    <MonoLabel className="text-[10px]">CARDS & VIP</MonoLabel>
                    <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-ink">
                      {unusedCards} 卡 · {vipOrders} 单
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-muted">未兑换卡密 / 累计VIP单</div>
                  </div>
                  <div className="rounded-2xl border border-line bg-surface-soft px-3.5 py-3">
                    <MonoLabel className="text-[10px]">STORAGE & SECRET</MonoLabel>
                    <div className="mt-1 font-mono text-sm font-semibold tabular-nums text-ink">
                      {dbSizeMb.toFixed(2)} MB
                    </div>
                    <div className="mt-0.5 text-[11px] text-ink-muted">
                      密钥源：{secretSource === 'env' ? 'ENV 环境变量' : '.runtime_secret'}
                    </div>
                  </div>
                </div>
              </Card>
            )
          })()}

          <div className="grid gap-5 lg:grid-cols-12">
            <Card className="lg:col-span-5">
              <CardHeaderMeta
                eyebrow="INTEGRATIONS"
                title="服务节点状态"
                right={
                  <Link
                    to={'/admin/endpoints' as string}
                    className="inline-flex items-center gap-1 text-xs font-medium text-ink-muted hover:text-ink"
                  >
                    管理节点
                    <ArrowRight className="size-3.5" />
                  </Link>
                }
              />
              <div className="mt-4 flex flex-col gap-2.5">
                {endpoints.length === 0 ? (
                  <p className="text-sm text-ink-muted">
                    暂无服务节点，可前往「服务节点」添加 QingLong 或 YYB 上游。
                  </p>
                ) : (
                  endpoints.map((ep) => (
                    <div
                      key={ep.id}
                      className="flex items-center justify-between gap-3 rounded-2xl border border-line bg-surface-soft px-3.5 py-2.5"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate text-sm font-medium text-ink">{ep.name}</span>
                          <Badge tone="neutral">{ep.kind}</Badge>
                          {ep.lan_warning && <Badge tone="amber">LAN</Badge>}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] text-ink-faint">
                          {ep.base_url}
                        </div>
                      </div>
                      <StatusBadge status={ep.status} />
                    </div>
                  ))
                )}
              </div>
            </Card>

            <Card className="lg:col-span-7">
              <CardHeaderMeta
                eyebrow="QUICK NAVIGATION"
                title="管理模块入口"
              />
              <div className="motion-list-stagger mt-4 grid gap-3 sm:grid-cols-2">
                {QUICK_LINKS.map((item) => {
                  const Icon = item.icon
                  return (
                    <Link
                      key={item.to}
                      to={item.to as string}
                      className="group flex items-start gap-3 rounded-2xl border border-line bg-surface-soft p-3.5 transition-all hover:border-line-strong hover:bg-surface"
                    >
                      <div className="flex size-9 shrink-0 items-center justify-center rounded-xl bg-black/[0.04] text-ink transition-colors group-hover:bg-pill group-hover:text-white dark:group-hover:text-[#141416]">
                        <Icon className="size-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm font-semibold text-ink">{item.title}</span>
                          <ArrowRight className="size-3.5 text-ink-faint transition-transform group-hover:translate-x-0.5 group-hover:text-ink" />
                        </div>
                        <p className="mt-0.5 text-xs text-ink-muted">{item.subtitle}</p>
                      </div>
                    </Link>
                  )
                })}
              </div>
            </Card>
          </div>

          <Card>
            <CardHeaderMeta
              eyebrow="RECENT AUDIT LOGS"
              title="近期管理审计记录"
              right={
                <Link
                  to={'/admin/runtime' as string}
                  className="inline-flex items-center gap-1 text-xs font-medium text-ink-muted hover:text-ink"
                >
                  查看全部
                  <ArrowRight className="size-3.5" />
                </Link>
              }
            />

            {auditQuery.isLoading ? (
              <div className="mt-4 h-32 animate-pulse rounded-2xl bg-black/[0.03]" />
            ) : auditQuery.isError ? (
              <p className="mt-4 text-sm text-rose">{extractApiError(auditQuery.error)}</p>
            ) : (auditQuery.data?.items.length ?? 0) === 0 ? (
              <div className="mt-4">
                <EmptyState
                  icon={<Terminal className="size-5" />}
                  code="NO AUDIT"
                  title="暂无审计记录"
                  description="管理员执行修改操作后，系统会自动记录操作人与前后摘要。"
                />
              </div>
            ) : (
              <>
                <div className="mt-4 hidden overflow-x-auto md:block">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line text-xs text-ink-muted">
                        <th className="pb-2.5 pr-4 font-medium">时间</th>
                        <th className="pb-2.5 pr-4 font-medium">操作人</th>
                        <th className="pb-2.5 pr-4 font-medium">动作</th>
                        <th className="pb-2.5 pr-4 font-medium">目标</th>
                        <th className="pb-2.5 font-medium">Request ID</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {auditQuery.data?.items.map((log) => (
                        <tr key={log.id} className="text-xs">
                          <td className="py-2.5 pr-4 font-mono tabular-nums text-ink-muted">
                            {formatTimeShort(log.created_at)}
                          </td>
                          <td className="py-2.5 pr-4 text-ink">{log.operator_label}</td>
                          <td className="py-2.5 pr-4">
                            <Badge tone="neutral">{log.action}</Badge>
                          </td>
                          <td className="py-2.5 pr-4 font-mono text-ink-muted">
                            {log.target_type}#{log.target_id}
                          </td>
                          <td className="py-2.5 font-mono text-[11px] text-ink-faint">
                            {log.request_id}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="mt-4 flex flex-col gap-2.5 md:hidden">
                  {auditQuery.data?.items.map((log) => (
                    <div
                      key={log.id}
                      className="rounded-2xl border border-line bg-white/80 p-3.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <Badge tone="neutral">{log.action}</Badge>
                        <MonoLabel className="text-ink-faint">
                          {formatTimeShort(log.created_at)}
                        </MonoLabel>
                      </div>
                      <div className="mt-2 text-xs font-medium text-ink">
                        {log.operator_label} ·{' '}
                        <span className="font-mono text-ink-muted">
                          {log.target_type}#{log.target_id}
                        </span>
                      </div>
                      <div className="mt-1 truncate font-mono text-[10px] text-ink-faint">
                        REQ: {log.request_id}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </Card>
        </div>
      )}
    </>
  )
}
