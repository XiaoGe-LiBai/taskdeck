import * as React from 'react'
import { BlurText } from '@/components/animations/BlurText'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { cn } from '@/lib/utils'

export function Card({
  className,
  interactive = false,
  ...props
}: React.HTMLAttributes<HTMLDivElement> & { interactive?: boolean }) {
  return (
    <div
      className={cn('glass-card p-6', interactive && 'glass-card-hover', className)}
      {...props}
    />
  )
}

export function CardHeaderMeta({
  eyebrow,
  title,
  right,
  className,
}: {
  eyebrow: string
  title?: string
  right?: React.ReactNode
  className?: string
}) {
  return (
    <div className={cn('flex items-start justify-between gap-3', className)}>
      <div className="min-w-0">
        <MonoLabel>{eyebrow}</MonoLabel>
        {title && <h3 className="mt-1.5 text-lg font-semibold tracking-tight text-ink">{title}</h3>}
      </div>
      {right && <div className="shrink-0">{right}</div>}
    </div>
  )
}

export function EmptyState({
  icon,
  code = 'EMPTY',
  title,
  description,
  action,
}: {
  icon: React.ReactNode
  code?: string
  title: string
  description: string
  action?: React.ReactNode
}) {
  return (
    <Card className="motion-card-enter flex flex-col items-center justify-center py-14 text-center">
      <div className="flex size-12 items-center justify-center rounded-2xl bg-black/[0.04] text-ink-muted">
        {icon}
      </div>
      <MonoLabel className="mt-4 text-ink-faint">{code}</MonoLabel>
      <h3 className="mt-2 min-h-[24px] text-base font-semibold text-ink">
        {title.length <= 12 ? (
          <BlurText text={title} delay={18} stepDuration={0.28} blur={4} distance={8} trigger="view" />
        ) : (
          title
        )}
      </h3>
      <p className="mt-1 max-w-sm text-sm text-ink-muted">{description}</p>
      {action && <div className="mt-5">{action}</div>}
    </Card>
  )
}
