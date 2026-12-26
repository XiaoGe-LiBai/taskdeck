import { type VariantProps, cva } from 'class-variance-authority'
import * as React from 'react'
import { cn } from '@/lib/utils'

const badgeVariants = cva(
  'inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-[10px] font-medium tracking-[0.08em] uppercase border transition-colors',
  {
    variants: {
      tone: {
        neutral: 'bg-black/[0.04] text-ink-muted border-black/[0.06]',
        sage: 'bg-sage-soft text-sage border-sage/20',
        amber: 'bg-amber-soft text-amber border-amber/20',
        violet: 'bg-violet-soft text-violet border-violet/20',
        rose: 'bg-rose-soft text-rose border-rose/20',
        dark: 'bg-pill text-white border-white/10',
        glassDark: 'bg-white/10 text-white/90 border-white/15',
      },
    },
    defaultVariants: {
      tone: 'neutral',
    },
  },
)

export interface BadgeProps
  extends React.HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {
  dot?: boolean
}

export function Badge({ className, tone, dot, children, ...props }: BadgeProps) {
  return (
    <span className={cn(badgeVariants({ tone }), className)} {...props}>
      {dot && (
        <span
          className={cn(
            'size-1.5 rounded-full',
            tone === 'sage' && 'bg-sage',
            tone === 'amber' && 'bg-amber',
            tone === 'violet' && 'bg-violet',
            tone === 'rose' && 'bg-rose',
            tone === 'dark' && 'bg-emerald-400',
            tone === 'glassDark' && 'bg-white/80',
            (!tone || tone === 'neutral') && 'bg-ink-faint',
          )}
        />
      )}
      {children}
    </span>
  )
}
