import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { AlertTriangle, Check, ChevronLeft, ChevronRight, Copy, Download, RefreshCw, X } from 'lucide-react'
import { useToast } from '@/components/Toast'
import { Badge, type BadgeProps } from '@/components/ui/Badge'
import { Card } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { copyText } from '@/lib/clipboard'
import { cn } from '@/lib/utils'
import { downloadTextFile } from '@/features/admin/components/UnitHelpers'

const STATUS_TONE_MAP: Record<string, BadgeProps['tone']> = {
  active: 'sage',
  enabled: 'sage',
  success: 'sage',
  paid: 'sage',
  normal: 'sage',
  unused: 'sage',
  open: 'sage',
  live: 'sage',
  ok: 'sage',

  standby: 'amber',
  pending: 'amber',
  warning: 'amber',
  warn: 'amber',
  reconnecting: 'amber',
  connecting: 'amber',
  limited: 'amber',
  running: 'amber',

  degraded: 'rose',
  failed: 'rose',
  banned: 'rose',
  void: 'rose',
  exhausted: 'rose',
  error: 'rose',
  err: 'rose',
  closed: 'rose',

  admin: 'violet',
  permanent: 'violet',

  disabled: 'neutral',
  used: 'neutral',
  skipped: 'neutral',
  cancelled: 'neutral',
  refunded: 'neutral',
  paused: 'neutral',
  idle: 'neutral',
  user: 'neutral',
  single: 'neutral',
}

export function StatusBadge({
  status,
  label,
  dot = true,
  className,
}: {
  status: string
  label?: string
  dot?: boolean
  className?: string
}) {
  const normalized = status.toLowerCase()
  const tone = STATUS_TONE_MAP[normalized] ?? 'neutral'
  const shouldPulse =
    normalized === 'running' ||
    normalized === 'live' ||
    normalized === 'open' ||
    normalized === 'active' ||
    normalized === 'reconnecting'
  return (
    <Badge tone={tone} dot={dot} pulse={shouldPulse} className={className}>
      {label ?? status.toUpperCase()}
    </Badge>
  )
}

export function AdminModal({
  open,
  onClose,
  eyebrow,
  title,
  description,
  maxWidthClass = 'max-w-[720px]',
  children,
  footer,
}: {
  open: boolean
  onClose: () => void
  eyebrow?: string
  title: string
  description?: string
  maxWidthClass?: string
  children: React.ReactNode
  footer?: React.ReactNode
}) {
  const panelRef = useRef<HTMLDivElement | null>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    if (!open) return
    const prevOverflow = document.body.style.overflow
    const prevFocused = document.activeElement as HTMLElement | null
    document.body.style.overflow = 'hidden'
    const handleKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        onCloseRef.current()
        return
      }
      if (ev.key === 'Tab' && panelRef.current) {
        const focusables = panelRef.current.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
        )
        if (focusables.length === 0) return
        const first = focusables[0]
        const last = focusables[focusables.length - 1]
        if (ev.shiftKey && document.activeElement === first) {
          ev.preventDefault()
          last.focus()
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault()
          first.focus()
        }
      }
    }
    window.addEventListener('keydown', handleKey)
    return () => {
      document.body.style.overflow = prevOverflow
      window.removeEventListener('keydown', handleKey)
      prevFocused?.focus?.()
    }
  }, [open])

  if (!open || typeof document === 'undefined') return null

  return createPortal(
    <div
      className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose()
      }}
    >
      <div
        ref={panelRef}
        style={{ isolation: 'isolate', backgroundColor: 'var(--color-modal-surface)' }}
        className={cn(
          'motion-modal-panel relative flex max-h-[calc(100dvh-48px)] w-full flex-col overflow-hidden rounded-[24px] border border-line-strong p-0 text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]',
          maxWidthClass,
        )}
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-line px-5 py-4 sm:px-6">
          <div className="min-w-0">
            {eyebrow && <MonoLabel>{eyebrow}</MonoLabel>}
            <h3 className="mt-1 text-base font-semibold tracking-tight text-ink sm:text-lg">
              {title}
            </h3>
            {description && (
              <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">{description}</p>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="shrink-0 rounded-full p-1.5 text-ink-muted transition-colors hover:bg-black/[0.05] hover:text-ink cursor-pointer"
            aria-label="关闭弹窗"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-6">{children}</div>

        {footer && (
          <div
            style={{ backgroundColor: 'var(--color-modal-footer)' }}
            className="flex shrink-0 flex-wrap items-center justify-end gap-2.5 border-t border-line px-5 py-3.5 sm:px-6"
          >
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}

export function AdminErrorCard({
  title = '加载失败',
  message,
  onRetry,
}: {
  title?: string
  message: string
  onRetry?: () => void
}) {
  return (
    <Card className="p-8 text-center">
      <MonoLabel className="text-rose">ERROR</MonoLabel>
      <div className="mt-2 text-base font-semibold text-ink">{title}</div>
      <p className="mx-auto mt-1 max-w-md text-sm text-ink-muted">{message}</p>
      {onRetry && (
        <PillButton className="mt-5" variant="secondary" onClick={onRetry}>
          <RefreshCw className="size-3.5" />
          重试
        </PillButton>
      )}
    </Card>
  )
}

export function AdminListSkeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-3">
      {Array.from({ length: rows }).map((_, idx) => (
        <div key={idx} className="glass-card h-24 animate-pulse" />
      ))}
    </div>
  )
}

export function PaginationBar({
  page,
  size,
  total,
  onPageChange,
}: {
  page: number
  size: number
  total: number
  onPageChange: (nextPage: number) => void
}) {
  const totalPages = Math.max(1, Math.ceil(total / size))
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
      <MonoLabel className="text-ink-faint">
        TOTAL {total} · PAGE {page} / {totalPages}
      </MonoLabel>
      <div className="flex items-center gap-2">
        <PillButton
          variant="secondary"
          size="sm"
          disabled={page <= 1}
          onClick={() => onPageChange(Math.max(1, page - 1))}
        >
          <ChevronLeft className="size-3.5" />
          上一页
        </PillButton>
        <PillButton
          variant="secondary"
          size="sm"
          disabled={page >= totalPages}
          onClick={() => onPageChange(Math.min(totalPages, page + 1))}
        >
          下一页
          <ChevronRight className="size-3.5" />
        </PillButton>
      </div>
    </div>
  )
}

export function AdminNoticeBanner({
  tone = 'amber',
  code,
  title,
  description,
  action,
}: {
  tone?: 'amber' | 'rose' | 'sage'
  code: string
  title: string
  description: string
  action?: React.ReactNode
}) {
  const borderBg =
    tone === 'rose'
      ? 'border-rose/25 bg-rose-soft/60'
      : tone === 'sage'
        ? 'border-sage/25 bg-sage-soft/60'
        : 'border-amber/25 bg-amber-soft/60'

  const iconColor = tone === 'rose' ? 'text-rose' : tone === 'sage' ? 'text-sage' : 'text-amber'

  return (
    <div
      className={cn(
        'flex flex-col gap-3 rounded-[20px] border px-4 py-3.5 sm:flex-row sm:items-center sm:justify-between sm:px-5',
        borderBg,
      )}
    >
      <div className="flex items-start gap-3">
        <AlertTriangle className={cn('mt-0.5 size-4 shrink-0', iconColor)} />
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={tone}>{code}</Badge>
            <span className="text-sm font-semibold text-ink">{title}</span>
          </div>
          <p className="mt-1 text-xs leading-relaxed text-ink-muted">{description}</p>
        </div>
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  )
}

export function CopyableSecretModal({
  open,
  onClose,
  eyebrow = 'ONE-TIME SECRET',
  title,
  warning,
  secretText,
  downloadFilename,
}: {
  open: boolean
  onClose: () => void
  eyebrow?: string
  title: string
  warning: string
  secretText: string
  downloadFilename?: string
}) {
  const { push } = useToast()
  const [copied, setCopied] = useState(false)
  const secretRef = useRef<HTMLPreElement | null>(null)

  useEffect(() => {
    if (!open) setCopied(false)
  }, [open])

  const handleCopy = async () => {
    const res = await copyText(secretText, secretRef.current)
    if (res.ok) {
      setCopied(true)
      push('已复制到剪贴板', 'sage')
      window.setTimeout(() => setCopied(false), 2000)
    } else if (res.method === 'selected') {
      push('已选中，请按 Ctrl+C', 'amber')
    } else {
      push('复制失败，请手动选中复制', 'amber')
    }
  }

  return (
    <AdminModal
      open={open}
      onClose={onClose}
      eyebrow={eyebrow}
      title={title}
      maxWidthClass="max-w-lg"
      footer={
        <>
          {downloadFilename && (
            <PillButton
              variant="secondary"
              size="sm"
              onClick={() => downloadTextFile(downloadFilename, secretText)}
            >
              <Download className="size-3.5" />
              导出 .txt
            </PillButton>
          )}
          <PillButton variant="secondary" size="sm" onClick={handleCopy}>
            {copied ? <Check className="size-3.5 text-sage" /> : <Copy className="size-3.5" />}
            {copied ? '已复制' : '复制全部'}
          </PillButton>
          <PillButton size="sm" onClick={onClose}>
            我已妥善保存
          </PillButton>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <div className="rounded-2xl border border-amber/25 bg-amber-soft px-3.5 py-2.5 text-xs text-ink">
          <span className="font-semibold text-amber">安全提示：</span>
          {warning}
        </div>
        <pre
          ref={secretRef}
          className="log-scroll max-h-64 overflow-auto rounded-2xl border border-white/10 bg-[#141416] p-4 font-mono text-xs leading-6 text-white select-all whitespace-pre-wrap break-all"
        >
          {secretText}
        </pre>
      </div>
    </AdminModal>
  )
}

export function FieldLabel({
  label,
  hint,
  required,
}: {
  label: string
  hint?: string
  required?: boolean
}) {
  return (
    <div className="mb-1.5 flex items-baseline justify-between gap-2">
      <span className="text-xs font-medium text-ink">
        {label}
        {required && <span className="ml-0.5 text-rose">*</span>}
      </span>
      {hint && <span className="font-mono text-[10px] text-ink-faint">{hint}</span>}
    </div>
  )
}

export const ADMIN_SELECT_CLASS =
  'flex h-11 w-full rounded-2xl border border-line-strong bg-surface-soft px-3.5 text-sm text-ink outline-none transition-all duration-200 focus:border-pill/40 focus:bg-surface focus:ring-4 focus:ring-pill/[0.05] disabled:opacity-50'

export const ADMIN_TEXTAREA_CLASS =
  'w-full rounded-2xl border border-line-strong bg-surface-soft p-3.5 text-sm text-ink placeholder:text-ink-faint outline-none transition-all duration-200 focus:border-pill/40 focus:bg-surface focus:ring-4 focus:ring-pill/[0.05] disabled:opacity-50'
