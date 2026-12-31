import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowDown, Check, Copy, Pause, Play, RefreshCw, Trash2, WifiOff } from 'lucide-react'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { PillButton } from '@/components/ui/PillButton'
import { copyText } from '@/lib/clipboard'
import type { SseConnectionState } from '@/lib/sse'
import { cn, formatClock } from '@/lib/utils'

export interface SseLogLine {
  id: string | number
  level: string
  channel: string
  sublabel?: string
  message: string
  created_at: string
}

export interface SseLogViewerProps {
  logs: ReadonlyArray<SseLogLine>
  sseState: SseConnectionState
  retryCount?: number
  streamEnabled?: boolean
  onToggleStream?: () => void
  onReconnect?: () => void
  onRestFallback?: () => void
  restLoading?: boolean
  onClear?: () => void
  maskMessage?: (msg: string) => string
  emptyText?: string
  heightClass?: string
  className?: string
  toolbarLeft?: React.ReactNode
}

/**
 * Reusable SSE Log Viewer for both Admin Runtime Console and Friend Activity Live Feed.
 * - Auto-follows latest lines; scrolling up immediately pauses follow and reveals "回到底部" button.
 * - Shows LIVE breathing dot, reconnect banner, and REST fallback button.
 * - Keeps text selectable (`select-text cursor-text`) and never interferes with drag-selection.
 */
export function SseLogViewer({
  logs,
  sseState,
  retryCount = 0,
  streamEnabled = true,
  onToggleStream,
  onReconnect,
  onRestFallback,
  restLoading = false,
  onClear,
  maskMessage,
  emptyText = '暂无日志，等待实时事件…',
  heightClass = 'h-72',
  className,
  toolbarLeft,
}: SseLogViewerProps) {
  const { push } = useToast()
  const boxRef = useRef<HTMLDivElement | null>(null)
  const [following, setFollowing] = useState(true)
  const [unreadCount, setUnreadCount] = useState(0)
  const [copied, setCopied] = useState(false)
  const prevLenRef = useRef(logs.length)

  const scrollToBottom = useCallback((smooth = true) => {
    const el = boxRef.current
    if (!el) return
    const reduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    el.scrollTo({
      top: el.scrollHeight,
      behavior: smooth && !reduced ? 'smooth' : 'auto',
    })
  }, [])

  // Auto-follow when new logs arrive; otherwise count unread lines
  useEffect(() => {
    const delta = logs.length - prevLenRef.current
    prevLenRef.current = logs.length
    if (following) {
      scrollToBottom(true)
      if (unreadCount > 0) setUnreadCount(0)
    } else if (delta > 0) {
      setUnreadCount((c) => c + delta)
    }
  }, [logs.length, following, scrollToBottom, unreadCount])

  const handleScroll = () => {
    const el = boxRef.current
    if (!el) return
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    const nearBottom = distFromBottom <= 28
    if (nearBottom && !following) {
      setFollowing(true)
      setUnreadCount(0)
    } else if (!nearBottom && following) {
      setFollowing(false)
    }
  }

  const handleJumpBottom = () => {
    setFollowing(true)
    setUnreadCount(0)
    scrollToBottom(true)
  }

  const handleCopyAll = async () => {
    const text = logs
      .map((l) => {
        const msg = maskMessage ? maskMessage(l.message) : l.message
        const scope = l.sublabel ? `${l.channel}/${l.sublabel}` : l.channel
        return `${formatClock(l.created_at)} [${l.level.toUpperCase()}] [${scope}] ${msg}`
      })
      .join('\n')
    if (!text) return
    const res = await copyText(text, boxRef.current)
    if (res.ok) {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
      push(`已复制 ${logs.length} 条日志`, 'sage')
    } else if (res.method === 'selected') {
      push('已选中日志内容，请按 Ctrl+C 复制', 'amber')
    } else {
      push('复制失败，请手动选中复制', 'rose')
    }
  }

  const isDisconnected = sseState === 'reconnecting' || sseState === 'closed'
  const statusBadge =
    sseState === 'open'
      ? { tone: 'sage' as const, label: 'LIVE', pulse: true }
      : sseState === 'reconnecting'
        ? { tone: 'amber' as const, label: `重连中 (${retryCount})`, pulse: true }
        : sseState === 'connecting'
          ? { tone: 'amber' as const, label: '连接中', pulse: true }
          : sseState === 'closed'
            ? { tone: 'rose' as const, label: '连接已断开', pulse: false }
            : { tone: 'neutral' as const, label: sseState === 'paused' ? '已暂停' : '待机', pulse: false }

  return (
    <div className={cn('flex flex-col gap-2.5', className)}>
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={statusBadge.tone} dot pulse={statusBadge.pulse}>
            {statusBadge.label}
          </Badge>
          {!following && (
            <Badge tone="amber" className="text-[10px]">
              已暂停跟随
            </Badge>
          )}
          {toolbarLeft}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {onRestFallback && (
            <PillButton
              size="sm"
              variant="secondary"
              disabled={restLoading}
              onClick={onRestFallback}
            >
              <RefreshCw className={cn('size-3.5', restLoading && 'animate-spin')} />
              刷新
            </PillButton>
          )}
          <PillButton
            size="sm"
            variant="secondary"
            disabled={logs.length === 0}
            onClick={() => void handleCopyAll()}
          >
            {copied ? <Check className="size-3.5 text-sage" /> : <Copy className="size-3.5" />}
            {copied ? '已复制' : '复制'}
          </PillButton>
          {onToggleStream && (
            <PillButton size="sm" variant="secondary" onClick={onToggleStream}>
              {streamEnabled ? (
                <>
                  <Pause className="size-3.5" />
                  暂停
                </>
              ) : (
                <>
                  <Play className="size-3.5" />
                  恢复
                </>
              )}
            </PillButton>
          )}
          {onClear && (
            <PillButton size="sm" variant="ghost" onClick={onClear}>
              <Trash2 className="size-3.5" />
              清屏
            </PillButton>
          )}
        </div>
      </div>

      {/* Reconnect / REST fallback banner */}
      {isDisconnected && streamEnabled && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber/25 bg-amber-soft px-3.5 py-2 text-xs text-amber">
          <div className="flex items-center gap-2">
            <WifiOff className="size-3.5 shrink-0" />
            <span>
              {sseState === 'reconnecting'
                ? `实时流暂时断开，正在自动重连（第 ${retryCount} 次）…`
                : '实时流已断开，可使用 REST 兜底拉取最新状态。'}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            {sseState === 'closed' && onReconnect && (
              <button
                type="button"
                onClick={onReconnect}
                className="rounded-full border border-sage/35 bg-sage-soft px-2.5 py-1 text-[11px] font-medium text-sage transition-colors hover:bg-sage/20 cursor-pointer"
              >
                点击重连
              </button>
            )}
            {onRestFallback && (
              <button
                type="button"
                onClick={onRestFallback}
                className="rounded-full border border-amber/30 bg-surface px-2.5 py-1 text-[11px] font-medium text-ink transition-colors hover:bg-bg cursor-pointer"
              >
                REST 立即拉取
              </button>
            )}
          </div>
        </div>
      )}

      {/* Scrollable terminal container + floating "回到底部" button */}
      <div className="relative">
        <div
          ref={boxRef}
          onScroll={handleScroll}
          className={cn(
            'log-scroll select-text cursor-text overflow-y-auto rounded-[20px] border border-white/10 bg-[#141416] p-4 font-mono text-xs leading-6 text-white/90',
            heightClass,
          )}
        >
          {logs.length === 0 ? (
            <div className="flex h-full items-center justify-center text-white/45">
              {emptyText}
            </div>
          ) : (
            logs.map((line) => {
              const lvl = line.level.toUpperCase()
              const lvlColor =
                lvl === 'ERR' || lvl === 'ERROR'
                  ? 'text-rose-400'
                  : lvl === 'WARN'
                    ? 'text-amber-300'
                    : lvl === 'OK'
                      ? 'text-emerald-400'
                      : 'text-sky-300'
              const scope = line.sublabel ? `${line.channel}/${line.sublabel}` : line.channel
              const msg = maskMessage ? maskMessage(line.message) : line.message
              return (
                <div key={line.id} className="motion-log-enter break-all">
                  <span className="text-white/40">{formatClock(line.created_at)}</span>{' '}
                  <span className={lvlColor}>[{lvl}]</span>{' '}
                  <span className="text-white/55">[{scope}]</span>{' '}
                  <span>{msg}</span>
                </div>
              )
            })
          )}
        </div>

        {!following && logs.length > 0 && (
          <button
            type="button"
            onClick={handleJumpBottom}
            className="motion-toast-enter absolute bottom-3 right-4 inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-[#1F1F23]/95 px-3 py-1.5 text-[11px] font-medium text-white shadow-lg backdrop-blur-md transition-transform hover:scale-[1.03] active:scale-[0.98] cursor-pointer"
          >
            <ArrowDown className="size-3.5 text-emerald-400" />
            <span>回到底部</span>
            {unreadCount > 0 && (
              <span className="rounded-full bg-emerald-500/20 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                +{unreadCount}
              </span>
            )}
          </button>
        )}
      </div>
    </div>
  )
}
