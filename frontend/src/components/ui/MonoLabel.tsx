import * as React from 'react'
import { cn } from '@/lib/utils'

export function MonoLabel({
  className,
  children,
  ...props
}: React.HTMLAttributes<HTMLSpanElement>) {
  return (
    <span
      className={cn(
        'font-mono text-[11px] leading-none tracking-[0.08em] uppercase text-ink-muted',
        className,
      )}
      {...props}
    >
      {children}
    </span>
  )
}
