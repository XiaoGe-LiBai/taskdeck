import { useEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from '@tanstack/react-router'
import {
  Activity,
  Bell,
  BellOff,
  Coins,
  Compass,
  CreditCard,
  Eye,
  EyeOff,
  LayoutDashboard,
  LayoutGrid,
  Link2,
  Monitor,
  Moon,
  Package,
  Search,
  Settings,
  Sliders,
  Sun,
  Terminal,
  User,
  Users,
  X,
} from 'lucide-react'
import { useToast } from '@/components/Toast'
import { useAdminPrefs } from '@/features/admin/lib/adminPrefs'
import { useAppearance } from '@/lib/appearance'
import { useTheme } from '@/lib/theme'
import { cn } from '@/lib/utils'

interface CommandEntry {
  id: string
  group: '管理端跳页' | '朋友端视图' | '快捷操作'
  label: string
  keywords: string
  shortcut?: string
  icon: React.ComponentType<{ className?: string }>
  badge?: string
  run: () => void | Promise<void>
}

export function AdminCommandPalette({
  open,
  onClose,
}: {
  open: boolean
  onClose: () => void
}) {
  const navigate = useNavigate()
  const { push } = useToast()
  const { preference, cycleTheme } = useTheme()
  const { radius, density, setRadius, setDensity } = useAppearance()
  const { maskSensitive, toggleMaskSensitive, desktopNotify, setDesktopNotify } = useAdminPrefs()

  const [query, setQuery] = useState('')
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef<HTMLInputElement | null>(null)

  useEffect(() => {
    if (!open) return
    setQuery('')
    setActiveIdx(0)
    const timer = window.setTimeout(() => inputRef.current?.focus(), 20)
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.clearTimeout(timer)
      document.body.style.overflow = prevOverflow
    }
  }, [open])

  const entries: CommandEntry[] = useMemo(() => {
    const go = (to: string) => {
      onClose()
      void navigate({ to: to as string })
    }
    return [
      { id: 'admin-overview', group: '管理端跳页', label: '运营概览', keywords: 'overview admin dashboard gailan', shortcut: 'G O', icon: LayoutDashboard, run: () => go('/admin') },
      { id: 'admin-users', group: '管理端跳页', label: '用户与准入', keywords: 'users invite whitelist yonghu', shortcut: 'G U', icon: Users, run: () => go('/admin/users') },
      { id: 'admin-cards', group: '管理端跳页', label: '卡密批次', keywords: 'cards batch key kami', shortcut: 'G C', icon: CreditCard, run: () => go('/admin/cards') },
      { id: 'admin-products', group: '管理端跳页', label: '商品与订单', keywords: 'products orders vip shangpin', shortcut: 'G P', icon: Package, run: () => go('/admin/products') },
      { id: 'admin-activities', group: '管理端跳页', label: '活动管理', keywords: 'activities projects huodong', shortcut: 'G A', icon: Activity, run: () => go('/admin/activities') },
      { id: 'admin-settings', group: '管理端跳页', label: '系统参数', keywords: 'settings config canshu', shortcut: 'G S', icon: Settings, run: () => go('/admin/settings') },
      { id: 'admin-endpoints', group: '管理端跳页', label: '服务节点', keywords: 'endpoints qinglong daidai yyb jiedian', shortcut: 'G E', icon: Link2, run: () => go('/admin/endpoints') },
      { id: 'admin-runtime', group: '管理端跳页', label: '调度与实时日志 (SSE)', keywords: 'runtime logs sse jobs diaodu rizhi', shortcut: 'G R', icon: Terminal, run: () => go('/admin/runtime') },

      { id: 'friend-home', group: '朋友端视图', label: '朋友端 · 总览', keywords: 'home dashboard zonglan', shortcut: 'G H', icon: LayoutGrid, run: () => go('/') },
      { id: 'friend-activities', group: '朋友端视图', label: '朋友端 · 活动中心', keywords: 'activities huodong', icon: Compass, run: () => go('/activities') },
      { id: 'friend-points', group: '朋友端视图', label: '朋友端 · 积分与签到', keywords: 'points checkin jifen', icon: Coins, run: () => go('/points') },
      { id: 'friend-me', group: '朋友端视图', label: '朋友端 · 我的账号', keywords: 'me profile yyb wode', icon: User, run: () => go('/me') },

      {
        id: 'act-theme',
        group: '快捷操作',
        label: '切换主题模式（亮色 / 暗色 / 跟随系统）',
        keywords: 'theme dark light system zhuti anse',
        badge: preference === 'light' ? '亮色' : preference === 'dark' ? '暗色' : '跟随系统',
        icon: preference === 'light' ? Sun : preference === 'dark' ? Moon : Monitor,
        run: () => {
          cycleTheme()
          onClose()
        },
      },
      {
        id: 'act-mask',
        group: '快捷操作',
        label: maskSensitive ? '关闭敏感变量脱敏（显示明文标识）' : '开启敏感变量脱敏（掩码 YYB_SERVER / UID）',
        keywords: 'mask sensitive yyb_server uid tuomin yanma',
        badge: maskSensitive ? '已开启' : '未开启',
        icon: maskSensitive ? EyeOff : Eye,
        run: () => {
          toggleMaskSensitive()
          push(maskSensitive ? '已关闭敏感变量脱敏' : '已开启敏感变量脱敏', 'sage')
          onClose()
        },
      },
      {
        id: 'act-notify',
        group: '快捷操作',
        label: desktopNotify ? '关闭任务失败桌面通知' : '开启任务失败桌面通知（仅管理员）',
        keywords: 'notify desktop notification failure tongzhi',
        badge: desktopNotify ? '已开启' : '未开启',
        icon: desktopNotify ? Bell : BellOff,
        run: async () => {
          const res = await setDesktopNotify(!desktopNotify)
          if (res.ok) {
            push(desktopNotify ? '已关闭任务失败桌面通知' : '已开启任务失败桌面通知', 'sage')
          } else {
            push(res.reason || '无法开启桌面通知', 'amber')
          }
          onClose()
        },
      },
      {
        id: 'act-radius',
        group: '快捷操作',
        label: '切换界面圆角风格（紧凑 / 标准 / 圆润）',
        keywords: 'radius corner appearance yuanjiao',
        badge: radius === 'compact' ? '紧凑' : radius === 'round' ? '圆润' : '标准',
        icon: Sliders,
        run: () => {
          const next = radius === 'normal' ? 'compact' : radius === 'compact' ? 'round' : 'normal'
          setRadius(next)
          push(`圆角已切换为：${next === 'compact' ? '紧凑' : next === 'round' ? '圆润' : '标准'}`, 'sage')
          onClose()
        },
      },
      {
        id: 'act-density',
        group: '快捷操作',
        label: '切换界面密度（紧凑 / 标准 / 宽松）',
        keywords: 'density compact spacious midu',
        badge: density === 'compact' ? '紧凑' : density === 'spacious' ? '宽松' : '标准',
        icon: Sliders,
        run: () => {
          const next = density === 'normal' ? 'compact' : density === 'compact' ? 'spacious' : 'normal'
          setDensity(next)
          push(`密度已切换为：${next === 'compact' ? '紧凑' : next === 'spacious' ? '宽松' : '标准'}`, 'sage')
          onClose()
        },
      },
    ]
  }, [
    navigate,
    onClose,
    preference,
    cycleTheme,
    maskSensitive,
    toggleMaskSensitive,
    desktopNotify,
    setDesktopNotify,
    radius,
    setRadius,
    density,
    setDensity,
    push,
  ])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return entries
    return entries.filter(
      (e) =>
        e.label.toLowerCase().includes(q) ||
        e.keywords.toLowerCase().includes(q) ||
        e.group.toLowerCase().includes(q),
    )
  }, [entries, query])

  useEffect(() => {
    setActiveIdx(0)
  }, [query])

  if (!open || typeof document === 'undefined') return null

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault()
      onClose()
    } else if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIdx((i) => (filtered.length > 0 ? (i + 1) % filtered.length : 0))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActiveIdx((i) => (filtered.length > 0 ? (i - 1 + filtered.length) % filtered.length : 0))
    } else if (e.key === 'Enter' && filtered[activeIdx]) {
      e.preventDefault()
      void filtered[activeIdx].run()
    }
  }

  return createPortal(
    <div
      className="motion-modal-backdrop fixed inset-0 z-[10000] flex items-start justify-center bg-[#121214]/45 px-4 pt-[12vh] backdrop-blur-[8px]"
      role="dialog"
      aria-modal="true"
      aria-label="管理员命令面板"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div
        style={{ backgroundColor: 'var(--color-modal-surface)' }}
        onKeyDown={handleKeyDown}
        className="motion-modal-panel flex max-h-[72dvh] w-full max-w-lg flex-col overflow-hidden rounded-[24px] border border-line-strong text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.34)]"
      >
        <div className="flex items-center gap-2.5 border-b border-line px-4 py-3.5">
          <Search className="size-4 shrink-0 text-ink-faint" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索管理页面、切换主题、脱敏或外观设置…"
            className="min-w-0 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-faint outline-none"
          />
          <kbd className="hidden rounded-md border border-line bg-bg px-1.5 py-0.5 font-mono text-[10px] text-ink-faint sm:inline">
            ESC
          </kbd>
          <button
            type="button"
            onClick={onClose}
            className="rounded-full p-1 text-ink-muted hover:bg-black/[0.05] hover:text-ink cursor-pointer"
            aria-label="关闭命令面板"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2">
          {filtered.length === 0 ? (
            <div className="py-10 text-center text-xs text-ink-faint">没有匹配的命令或页面</div>
          ) : (
            filtered.map((item, idx) => {
              const Icon = item.icon
              const active = idx === activeIdx
              const showGroupHeader = idx === 0 || filtered[idx - 1].group !== item.group
              return (
                <div key={item.id}>
                  {showGroupHeader && (
                    <div className="px-3 pb-1 pt-2 font-mono text-[10px] tracking-[0.1em] text-ink-faint uppercase">
                      {item.group}
                    </div>
                  )}
                  <button
                    type="button"
                    onMouseEnter={() => setActiveIdx(idx)}
                    onClick={() => void item.run()}
                    className={cn(
                      'flex w-full items-center justify-between gap-3 rounded-2xl px-3 py-2.5 text-left text-xs font-medium transition-colors cursor-pointer',
                      active
                        ? 'bg-pill text-white dark:text-[#141416]'
                        : 'text-ink hover:bg-black/[0.04]',
                    )}
                  >
                    <span className="flex min-w-0 items-center gap-2.5">
                      <Icon className="size-4 shrink-0 opacity-80" />
                      <span className="truncate">{item.label}</span>
                    </span>
                    <span className="flex shrink-0 items-center gap-1.5">
                      {item.badge && (
                        <span
                          className={cn(
                            'rounded-full px-2 py-0.5 font-mono text-[10px]',
                            active
                              ? 'bg-white/20 text-white dark:bg-black/15 dark:text-[#141416]'
                              : 'bg-bg text-ink-muted',
                          )}
                        >
                          {item.badge}
                        </span>
                      )}
                      {item.shortcut && (
                        <kbd
                          className={cn(
                            'rounded-md border px-1.5 py-0.5 font-mono text-[10px]',
                            active
                              ? 'border-white/25 bg-white/15 text-white dark:border-black/20 dark:bg-black/10 dark:text-[#141416]'
                              : 'border-line bg-bg text-ink-faint',
                          )}
                        >
                          {item.shortcut}
                        </kbd>
                      )}
                    </span>
                  </button>
                </div>
              )
            })
          )}
        </div>

        <div className="flex items-center justify-between border-t border-line bg-modal-footer px-4 py-2 font-mono text-[10px] text-ink-faint">
          <span>↑↓ 选择 · ENTER 执行 · CTRL+K 开关</span>
          <span>G + 字母 快捷跳页</span>
        </div>
      </div>
    </div>,
    document.body,
  )
}
