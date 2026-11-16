'use client';

import type {
  GrabJob,
  MeituanAccount,
  StoreWatch,
  XcAction,
  XcOrder,
} from './actions';
import type { PanelAccount } from '@/types/Panel';
import Link from 'next/link';
import { useMemo, useState } from 'react';
import { ClearLogsButton } from './ClearLogsButton';
import { GrabScheduler } from './GrabScheduler';
import { MeituanCard } from './MeituanCard';
import { OrdersCard } from './OrdersCard';
import { OwnAccounts } from './OwnAccounts';
import { StoresExplorer } from './StoresExplorer';
import { Card, Empty, StatCard, Tag } from './Ui';
import { WatchCard } from './WatchCard';
import { WechatDirectPanel } from './WechatDirectPanel';
import { XiaocanAutomation } from './XiaocanAutomation';
import { XiaocanBindPanel } from './XiaocanBindPanel';
import { XiaocanConsole } from './XiaocanConsole';
import { XiaocanSniping } from './XiaocanSniping';
import { XiaocanToolbox } from './XiaocanToolbox';

/**
 * 小蚕助手统一工作台。
 *
 * 原「小蚕小帮手」是七个独立页签；本站已有账号归属与接口鉴权，所以这里只把
 * 业务视图收进一个页面，不为任何模块复制第二套账号或数据表。默认只挂载当前
 * 页签，切过的页签保留状态，避免每次切换都重新打一轮平台接口。
 */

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

type MeituanState = {
  accounts: MeituanAccount[];
  runtime_ready: boolean;
};

export type XiaocanWorkspaceProps = {
  initialTab?: string;
  isAdmin: boolean;
  accounts: PanelAccount[];
  stats: Stats | null;
  chart: ChartData | null;
  scheduler: Scheduler | null;
  logs: JobLog[];
  orders: XcOrder[];
  watches: StoreWatch[];
  meituan: MeituanState | null;
  clock: TimeStatus | null;
  actions: XcAction[];
};

const TABS = [
  { key: 'overview', label: '总览', icon: '📊' },
  { key: 'accounts', label: '账号', icon: '👤' },
  { key: 'automation', label: '自动任务', icon: '⚙️' },
  { key: 'sniping', label: '抢单预约', icon: '🎯' },
  { key: 'assets', label: '资产福利', icon: '💰' },
  { key: 'orders', label: '订单', icon: '🧾' },
  { key: 'monitor', label: '监控与工具', icon: '🛰️' },
  { key: 'logs', label: '运行日志', icon: '📜' },
  { key: 'bind', label: '绑定与设置', icon: '🔗' },
] as const;

type TabKey = (typeof TABS)[number]['key'];

const TAB_KEYS = new Set<string>(TABS.map(tab => tab.key));

const STATUS_LABEL: Record<string, string> = {
  completed: '已到账',
  auditing: '审核中',
  pending: '在途',
  rejected: '已拒绝',
  cancelled: '已取消',
  success: '成功',
  failed: '失败',
  unknown: '结果待核实',
  running: '执行中',
  scheduled: '等待中',
  monitoring: '监听中',
  expired: '已过期',
};

const STATUS_TONE: Record<string, 'success' | 'info' | 'warning' | 'gray' | 'danger'> = {
  completed: 'success',
  success: 'success',
  auditing: 'warning',
  pending: 'info',
  scheduled: 'info',
  monitoring: 'warning',
  running: 'info',
  rejected: 'danger',
  cancelled: 'gray',
  failed: 'danger',
  unknown: 'danger',
};

const money = (value: number) => `¥${Number(value || 0).toFixed(2)}`;

const shortTime = (raw: string) => {
  if (!raw) {
    return '—';
  }
  return raw.replace('T', ' ').slice(5, 19);
};

const accountLabel = (accounts: PanelAccount[], id: number | null) => {
  if (!id) {
    return '—';
  }
  const account = accounts.find(item => item.id === id);
  return account ? (account.nickname?.trim() || account.account_info) : `账号 #${id}`;
};

const OverviewTab = (props: {
  accounts: PanelAccount[];
  stats: Stats | null;
  chart: ChartData | null;
  scheduler: Scheduler | null;
  clock: TimeStatus | null;
  logs: JobLog[];
  orders: XcOrder[];
  onGo: (tab: TabKey) => void;
}) => {
  const trend = props.chart?.trend ?? [];
  const peak = Math.max(1, ...trend.map(point => point.rebate));
  const pendingOrders = props.orders.filter(order => order.status === 'pending' || order.status === 'auditing');
  const summary = props.chart?.today_summary;
  const activeJobs = (props.scheduler?.grab_jobs ?? []).filter(
    job => job.status === 'scheduled' || job.status === 'monitoring' || job.status === 'running',
  );

  return (
    <div className="flex flex-col gap-6">
      <div className="
        grid gap-4
        sm:grid-cols-2
        xl:grid-cols-4
      "
      >
        <StatCard
          label="累计到账返现"
          value={money(props.stats?.total_rebate ?? 0)}
          hint={`已完成 ${props.stats?.completed_orders ?? 0} 单 · 消费 ${money(props.stats?.total_spent ?? 0)}`}
          icon="💰"
        />
        <StatCard
          label="在途 / 待入账"
          value={money(props.stats?.pending_rebate ?? 0)}
          hint={`在途 ${props.stats?.pending_orders ?? 0} 单，可在订单页跟进`}
          icon="⏳"
        />
        <StatCard
          label="今日已省外卖费"
          value={money(props.stats?.today_saved ?? 0)}
          hint={`今日 ${props.stats?.today_orders ?? 0} 单 · 已完成 ${summary?.today_completed_orders ?? 0}`}
          icon="🎯"
        />
        <StatCard
          label="账号与任务"
          value={`${props.accounts.length} 个账号`}
          hint={`${activeJobs.length} 个抢单任务运行中 · ${props.clock?.synced ? '授时已校准' : '授时未校准'}`}
          icon="👥"
        />
      </div>

      <div className="
        grid gap-6
        xl:grid-cols-[1.25fr_1fr]
      "
      >
        <Card title="近 7 天返现" description="按订单创建日期统计，不含被拒与取消">
          <div className="
            flex h-44 items-end gap-2
            sm:gap-3
          "
          >
            {trend.length
              ? trend.map(point => (
                  <div
                    key={point.date}
                    className="flex min-w-0 flex-1 flex-col items-center gap-1"
                  >
                    <span className="
                      text-[10px] text-muted-foreground tabular-nums
                    "
                    >
                      {point.rebate > 0 ? `¥${point.rebate.toFixed(0)}` : ''}
                    </span>
                    <div className="flex h-28 w-full items-end">
                      <div
                        className="
                          w-full rounded-t bg-brand-gradient transition-all
                          hover:opacity-80
                        "
                        style={{ height: `${Math.max(2, (point.rebate / peak) * 100)}%` }}
                        title={`${point.date} · ${money(point.rebate)} · ${point.orders} 单`}
                      />
                    </div>
                    <span className="text-[10px] text-muted-foreground">{point.date.slice(5)}</span>
                  </div>
                ))
              : <Empty text="还没有订单数据，抢单成功或手动录入后会出现在这里" />}
          </div>
        </Card>

        <Card title="今日概况" description="订单分布与运行状态">
          <div className="
            grid gap-4
            sm:grid-cols-2
          "
          >
            <div>
              <div className="mb-2 text-xs font-medium text-muted-foreground">按状态</div>
              <ul className="flex flex-col gap-1.5 text-sm">
                {Object.entries(props.chart?.status_counts ?? {}).length
                  ? Object.entries(props.chart?.status_counts ?? {}).map(([key, count]) => (
                      <li
                        key={key}
                        className="flex items-center justify-between gap-2"
                      >
                        <span className="text-muted-foreground">{STATUS_LABEL[key] ?? key}</span>
                        <span className="tabular-nums">{count}</span>
                      </li>
                    ))
                  : <li className="text-xs text-muted-foreground">暂无数据</li>}
              </ul>
            </div>
            <div>
              <div className="mb-2 text-xs font-medium text-muted-foreground">按平台</div>
              <ul className="flex flex-col gap-1.5 text-sm">
                {Object.entries(props.chart?.platform_counts ?? {}).length
                  ? Object.entries(props.chart?.platform_counts ?? {}).map(([key, count]) => (
                      <li
                        key={key}
                        className="flex items-center justify-between gap-2"
                      >
                        <span className="text-muted-foreground">{key}</span>
                        <span className="tabular-nums">{count}</span>
                      </li>
                    ))
                  : <li className="text-xs text-muted-foreground">暂无数据</li>}
              </ul>
            </div>
          </div>
          <div className="mt-4 flex flex-wrap gap-2 border-t pt-3 text-xs">
            <Tag tone={props.clock?.synced ? 'success' : 'warning'}>
              {props.clock?.synced
                ? `授时 ${props.clock.offset_ms > 0 ? '+' : ''}${props.clock.offset_ms.toFixed(0)}ms`
                : '授时未校准'}
            </Tag>
            <Tag tone={props.scheduler?.level_refresh ? 'success' : 'gray'}>
              {props.scheduler?.level_refresh ? '等级刷新已开启' : '等级刷新已关闭'}
            </Tag>
            <Tag tone="info">{`待跟进订单 ${pendingOrders.length}`}</Tag>
          </div>
        </Card>
      </div>

      <div className="
        grid gap-6
        xl:grid-cols-2
      "
      >
        <GrabScheduler accounts={props.accounts} />
        <Card
          title="快捷入口"
          description="常用操作都在这里，和左侧导航指向同一个工作台"
          actions={<Tag tone="info">当前页签</Tag>}
        >
          <div className="
            grid gap-2
            sm:grid-cols-2
          "
          >
            {[
              { key: 'accounts' as const, title: '账号与凭据', hint: '查看账号、任务开关与推送设置', icon: '👤' },
              { key: 'automation' as const, title: '自动任务', hint: '三组任务开关、参数与立即执行', icon: '⚙️' },
              { key: 'sniping' as const, title: '抢单与预约', hint: '附近店铺、活动预约、名额监听', icon: '🎯' },
              { key: 'assets' as const, title: '资产与福利', hint: '元宝、签到、抽奖、卡券与红包', icon: '💰' },
              { key: 'orders' as const, title: '霸王餐订单', hint: '同步订单、提交单号、延时券', icon: '🧾' },
              { key: 'bind' as const, title: '绑定与设置', hint: '扫码绑定、电脑微信直连', icon: '🔗' },
            ].map(item => (
              <button
                key={item.key}
                type="button"
                onClick={() => props.onGo(item.key)}
                className="
                  rounded-lg border p-3 text-left transition-all
                  hover:-translate-y-0.5 hover:border-primary/40
                  hover:bg-muted/40
                  active:scale-[0.99]
                "
              >
                <div className="text-sm font-medium">
                  {item.icon}
                  {' '}
                  {item.title}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">{item.hint}</div>
              </button>
            ))}
          </div>
        </Card>
      </div>

      <Card
        title="最近运行"
        description="抢单、日常与扫码动作的最近记录"
        actions={<ClearLogsButton />}
      >
        {props.logs.length
          ? (
              <ul className="flex flex-col gap-1 text-sm">
                {props.logs.slice(0, 10).map(log => (
                  <li
                    key={log.id}
                    className="
                      flex flex-wrap items-center gap-2 border-b py-1.5 text-xs
                      last:border-0
                    "
                  >
                    <Tag tone={STATUS_TONE[log.status] ?? 'gray'}>
                      {STATUS_LABEL[log.status] ?? log.status}
                    </Tag>
                    <span className="font-medium">{log.kind}</span>
                    <span className="text-muted-foreground">{accountLabel(props.accounts, log.account_id)}</span>
                    <span className="
                      min-w-0 flex-1 truncate text-muted-foreground
                    "
                    >
                      {log.message || '—'}
                    </span>
                    <span className="text-muted-foreground tabular-nums">{shortTime(log.created_time)}</span>
                  </li>
                ))}
              </ul>
            )
          : <Empty text="还没有运行记录" />}
      </Card>
    </div>
  );
};

const AccountsTab = (props: {
  accounts: PanelAccount[];
  isAdmin: boolean;
}) => (
  <div className="flex flex-col gap-4">
    <Card
      title="账号归属"
      description="这里只展示当前登录用户可操作的账号；管理员账号可跨用户查看与执行"
      actions={(
        <div className="flex flex-wrap gap-2">
          <Link
            href="/dashboard/accounts"
            className="
              rounded-md border px-3 py-1.5 text-xs font-medium
              hover:bg-muted
            "
          >
            打开账号管理页
          </Link>
          {props.isAdmin && (
            <Link
              href="/dashboard/users"
              className="
                rounded-md border px-3 py-1.5 text-xs font-medium
                hover:bg-muted
              "
            >
              用户管理
            </Link>
          )}
        </div>
      )}
    >
      <div className="
        grid gap-2
        sm:grid-cols-3
      "
      >
        <div className="rounded-md border bg-muted/30 px-3 py-2">
          <div className="text-xs text-muted-foreground">可见账号</div>
          <div className="mt-0.5 text-lg font-semibold tabular-nums">{props.accounts.length}</div>
        </div>
        <div className="rounded-md border bg-muted/30 px-3 py-2">
          <div className="text-xs text-muted-foreground">运行中</div>
          <div className="mt-0.5 text-lg font-semibold tabular-nums">
            {props.accounts.filter(account => account.status === 'enabled').length}
          </div>
        </div>
        <div className="rounded-md border bg-muted/30 px-3 py-2">
          <div className="text-xs text-muted-foreground">SVIP 账号</div>
          <div className="mt-0.5 text-lg font-semibold tabular-nums">
            {props.accounts.filter(account => Number(account.vip_level) > 0).length}
          </div>
        </div>
      </div>
    </Card>
    <OwnAccounts
      accounts={props.accounts}
      title={props.isAdmin ? '全部小蚕账号' : undefined}
    />
  </div>
);

const LogsTab = (props: {
  logs: JobLog[];
  accounts: PanelAccount[];
}) => (
  <Card
    title="运行日志"
    description="抢单、日常、订单与工具执行的最近记录；按时间倒序"
    actions={<ClearLogsButton />}
  >
    {props.logs.length
      ? (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[760px] text-left text-sm">
              <thead className="border-b text-xs text-muted-foreground">
                <tr>
                  <th className="py-2 pr-3 font-medium">状态</th>
                  <th className="py-2 pr-3 font-medium">类型</th>
                  <th className="py-2 pr-3 font-medium">账号</th>
                  <th className="py-2 pr-3 font-medium">结果</th>
                  <th className="py-2 font-medium">时间</th>
                </tr>
              </thead>
              <tbody>
                {props.logs.map(log => (
                  <tr
                    key={log.id}
                    className="
                      border-b align-top
                      last:border-0
                    "
                  >
                    <td className="py-2 pr-3">
                      <Tag tone={STATUS_TONE[log.status] ?? 'gray'}>
                        {STATUS_LABEL[log.status] ?? log.status}
                      </Tag>
                    </td>
                    <td className="py-2 pr-3 font-medium">{log.kind}</td>
                    <td className="py-2 pr-3 text-xs text-muted-foreground">
                      {accountLabel(props.accounts, log.account_id)}
                    </td>
                    <td className="
                      max-w-xl py-2 pr-3 text-xs text-muted-foreground
                    "
                    >
                      <div className="
                        line-clamp-3 wrap-break-word whitespace-pre-wrap
                      "
                      >
                        {log.message || '—'}
                      </div>
                    </td>
                    <td className="
                      py-2 text-xs text-muted-foreground tabular-nums
                    "
                    >
                      {shortTime(log.created_time)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      : <Empty text="还没有运行记录" />}
  </Card>
);

const MonitorTab = (props: {
  accounts: PanelAccount[];
  watches: StoreWatch[];
  meituan: MeituanState | null;
  actions: XcAction[];
}) => (
  <div className="flex flex-col gap-6">
    <StoresExplorer accounts={props.accounts} />
    <WatchCard watches={props.watches} accounts={props.accounts} />
    <MeituanCard
      accounts={props.meituan?.accounts ?? []}
      runtimeReady={Boolean(props.meituan?.runtime_ready)}
      boundAccounts={props.accounts}
    />
    <XiaocanToolbox accounts={props.accounts} actions={props.actions} />
  </div>
);

const BindTab = (props: { accounts: PanelAccount[]; isAdmin: boolean }) => (
  <div className="flex flex-col gap-6">
    <Card
      title="绑定小蚕账号"
      description="微信扫码登录，或在 Windows 上直连电脑微信提取 token；绑定后账号归当前用户所有"
    >
      <XiaocanBindPanel />
      <WechatDirectPanel />
    </Card>
    <Card title="推送与通知" description="账号级推送设置可在「账号」页的账号卡片中展开">
      <p className="text-sm text-muted-foreground">
        全局通知渠道由站点管理员在系统设置中维护；每个小蚕账号可以单独选择
        「跟随全局 / 专属通道 / 静音」。绑定完成后，任务结果、凭据到期和订单状态都会走对应配置。
      </p>
      <div className="mt-3 flex flex-wrap gap-2">
        <Link
          href="/dashboard/notifications"
          className="
            rounded-md border px-3 py-1.5 text-xs
            hover:bg-muted
          "
        >
          消息推送与公告
        </Link>
        {props.isAdmin && (
          <Link
            href="/dashboard/settings"
            className="
              rounded-md border px-3 py-1.5 text-xs
              hover:bg-muted
            "
          >
            系统设置 → 通知渠道
          </Link>
        )}
      </div>
    </Card>
  </div>
);

export const XiaocanWorkspace = (props: XiaocanWorkspaceProps) => {
  const initialTab = props.initialTab && TAB_KEYS.has(props.initialTab)
    ? props.initialTab as TabKey
    : 'overview';
  const [activeTab, setActiveTab] = useState<TabKey>(initialTab);
  const [visited, setVisited] = useState<Set<TabKey>>(() => new Set([initialTab]));

  const counts = useMemo(() => ({
    accounts: props.accounts.length,
    orders: props.orders.filter(order => order.status === 'pending' || order.status === 'auditing').length,
    jobs: props.scheduler?.grab_jobs.filter(
      job => job.status === 'scheduled' || job.status === 'monitoring' || job.status === 'running',
    ).length ?? 0,
    logs: props.logs.length,
  }), [props.accounts.length, props.orders, props.scheduler, props.logs.length]);

  const go = (tab: TabKey) => {
    setActiveTab(tab);
    setVisited((prev) => {
      if (prev.has(tab)) {
        return prev;
      }
      const next = new Set(prev);
      next.add(tab);
      return next;
    });
  };

  return (
    <div className="flex flex-col gap-4">
      <div className="overflow-x-auto rounded-xl border bg-card p-1.5 shadow-sm">
        <div className="flex min-w-max items-center gap-1" role="tablist" aria-label="小蚕助手功能页签">
          {TABS.map((tab) => {
            const active = activeTab === tab.key;
            const badge = tab.key === 'accounts'
              ? counts.accounts
              : tab.key === 'orders'
                ? counts.orders
                : tab.key === 'sniping'
                  ? counts.jobs
                  : tab.key === 'logs'
                    ? counts.logs
                    : 0;
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => go(tab.key)}
                className={`
                  flex items-center gap-1.5 rounded-lg px-3 py-2 text-sm
                  font-medium whitespace-nowrap transition-all duration-150
                  ${active
                ? 'bg-brand-gradient text-white shadow-sm'
                : `
                  text-muted-foreground
                  hover:bg-muted hover:text-foreground
                `}
                `}
              >
                <span>{tab.icon}</span>
                <span>{tab.label}</span>
                {badge > 0 && (
                  <span className={`
                    rounded-full px-1.5 py-0.5 text-[10px] tabular-nums
                    ${active ? 'bg-white/25' : 'bg-muted'}
                  `}
                  >
                    {badge}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {visited.has('overview') && (
        <div hidden={activeTab !== 'overview'} className="min-w-0">
          <OverviewTab
            accounts={props.accounts}
            stats={props.stats}
            chart={props.chart}
            scheduler={props.scheduler}
            clock={props.clock}
            logs={props.logs}
            orders={props.orders}
            onGo={go}
          />
        </div>
      )}

      {visited.has('accounts') && (
        <div hidden={activeTab !== 'accounts'} className="min-w-0">
          <AccountsTab accounts={props.accounts} isAdmin={props.isAdmin} />
        </div>
      )}

      {visited.has('automation') && (
        <div hidden={activeTab !== 'automation'} className="min-w-0">
          <XiaocanAutomation accounts={props.accounts} />
        </div>
      )}

      {visited.has('sniping') && (
        <div hidden={activeTab !== 'sniping'} className="min-w-0">
          <XiaocanSniping accounts={props.accounts} />
        </div>
      )}

      {visited.has('assets') && (
        <div hidden={activeTab !== 'assets'} className="min-w-0">
          <XiaocanConsole accounts={props.accounts} />
        </div>
      )}

      {visited.has('orders') && (
        <div hidden={activeTab !== 'orders'} className="min-w-0">
          <OrdersCard orders={props.orders} accounts={props.accounts} />
        </div>
      )}

      {visited.has('monitor') && (
        <div hidden={activeTab !== 'monitor'} className="min-w-0">
          <MonitorTab
            accounts={props.accounts}
            watches={props.watches}
            meituan={props.meituan}
            actions={props.actions}
          />
        </div>
      )}

      {visited.has('logs') && (
        <div hidden={activeTab !== 'logs'} className="min-w-0">
          <LogsTab logs={props.logs} accounts={props.accounts} />
        </div>
      )}

      {visited.has('bind') && (
        <div hidden={activeTab !== 'bind'} className="min-w-0">
          <BindTab accounts={props.accounts} isAdmin={props.isAdmin} />
        </div>
      )}
    </div>
  );
};
