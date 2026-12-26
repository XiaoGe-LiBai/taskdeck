import * as React from 'react'
import { cn } from '@/lib/utils'

export const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, ...props }, ref) => {
    return (
      <input
        ref={ref}
        className={cn(
          'flex h-11 w-full rounded-2xl border border-line-strong bg-white/85 px-4 text-sm text-ink placeholder:text-ink-faint outline-none transition-all duration-200 focus:border-pill/40 focus:bg-white focus:ring-4 focus:ring-pill/[0.05] disabled:opacity-50',
          className,
        )}
        {...props}
      />
    )
  },
)
Input.displayName = 'Input'
