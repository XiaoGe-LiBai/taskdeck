import type {
  GrabJob,
  MeituanAccount,
  StoreWatch,
  XcAction,
  XcOrder,
} from '@/features/panel/actions';
import type { PanelAccount, PanelAccountRow, PanelList } from '@/types/Panel';
import { PageTitle } from '@/features/panel/Ui';
import { XiaocanWorkspace } from '@/features/panel/XiaocanWorkspace';
import { panelGet, panelMe } from '@/libs/PanelApi';

type Stats = {
  total_orders: number;
  completed_orders: number;
  pending_orders: number;
  total_rebate: number;
  pending_rebate: number;
  total_spent: number;
  today_saved: number;
  today_orders: number;
  today_completed_orders: number;
  today_completed_rebate: number;
  today_pending_orders: number;
  today_pending_rebate: number;
};

type ChartData = {
  trend: Array<{ date: string; rebate: number; orders: number; spent: number }>;
  status_counts: Record<string, number>;
  platform_counts: Record<string, number>;
  today_summary: {
    today_saved: number;
    today_orders: number;
    today_pending_orders: number;
    today_completed_orders: number;
    today_completed_rebate: number;
  };
};

type TimeStatus = {
  synced: boolean;
  source: string;
  offset_ms: number;
  round_trip_ms: number;
  server_time: string;
  error: string;
};

type JobLog = {
  id: number;
  account_id: number | null;
  kind: string;
  status: string;
  message: string;
  created_time: string;
};

type Scheduler = {
  grab_jobs: GrabJob[];
  level_refresh: boolean;
};

/**
 * 小蚕助手统一工作台。
 *
 * 原面板是「账号 / 自动任务 / 抢单 / 订单 / 日志 / 设置」多个独立页签。
 * 这里把业务视图收进同一页面，复用本站账号归属与鉴权，而不是再启动一套
 * 无鉴权的共享服务。页面数据在本服务端一次性取齐，客户端只在切页签时决定
 * 挂载哪个视图，避免一次渲染十几个网关请求。
 */
export default async function XiaoCanPage(props: {
  searchParams: Promise<{ tab?: string }>;
}) {
  const [me, query] = await Promise.all([panelMe(), props.searchParams]);
  const isAdmin = me?.role === 'admin';

  const [
    ownAccounts,
    adminAccounts,
    stats,
    chart,
    scheduler,
    logData,
    orderData,
    watchData,
    meituan,
    clock,
    catalog,
  ] = await Promise.all([
    panelGet<PanelAccount[]>('/xiaocan/accounts'),
    isAdmin
      ? panelGet<PanelList<PanelAccountRow>>('/admin/accounts?page=1&size=200')
      : Promise.resolve(null),
    panelGet<Stats>('/xiaocan/stats'),
    panelGet<ChartData>('/xiaocan/chart-data'),
    panelGet<Scheduler>('/xiaocan/scheduler'),
    panelGet<{ jobs: JobLog[] }>('/xiaocan/job-logs?limit=80'),
    panelGet<{ orders: XcOrder[] }>('/xiaocan/orders?limit=200'),
    panelGet<{ watches: StoreWatch[] }>('/xiaocan/watch'),
    panelGet<{ accounts: MeituanAccount[]; runtime_ready: boolean }>('/xiaocan/meituan/accounts'),
    panelGet<TimeStatus>('/xiaocan/time'),
    panelGet<{ actions: XcAction[] }>('/xiaocan/actions'),
  ]);

  // 管理员默认有全站视野；普通用户只拿到自己的账号。两者都走同一套
  // 用户级写接口，后端会再次按 user_id / role 校验，前端不做权限信任。
  const accounts: PanelAccount[] = isAdmin
    ? (adminAccounts?.records ?? []).map(row => ({ ...row }))
    : (ownAccounts ?? []);

  return (
    <>
      <PageTitle
        title="小蚕助手"
        description="账号托管、自动任务、抢单预约、资产福利、订单与运行日志一体工作台；所有数据按登录账号隔离"
      />
      <XiaocanWorkspace
        key={query.tab ?? 'overview'}
        initialTab={query.tab}
        isAdmin={isAdmin}
        accounts={accounts}
        stats={stats}
        chart={chart}
        scheduler={scheduler}
        logs={logData?.jobs ?? []}
        orders={orderData?.orders ?? []}
        watches={watchData?.watches ?? []}
        meituan={meituan}
        clock={clock}
        actions={catalog?.actions ?? []}
      />
    </>
  );
}

export const dynamic = 'force-dynamic';
