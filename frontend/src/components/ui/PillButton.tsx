import { Slot } from '@radix-ui/react-slot'
import { type VariantProps, cva } from 'class-variance-authority'
import * as React from 'react'
import { cn } from '@/lib/utils'

const pillButtonVariants = cva(
  'inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-full text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-pill/20 disabled:pointer-events-none disabled:opacity-45 cursor-pointer select-none',
  {
    variants: {
      variant: {
        primary: 'pill-primary',
        secondary: 'pill-secondary',
        ghost: 'text-ink-muted hover:bg-black/[0.04] hover:text-ink transition-colors duration-200',
        sage: 'bg-sage-soft text-sage border border-sage/20 hover:bg-sage/20 transition-colors duration-200',
        amber: 'bg-amber-soft text-amber border border-amber/20 hover:bg-amber/20 transition-colors duration-200',
        danger: 'bg-rose-soft text-rose border border-rose/20 hover:bg-rose/20 transition-colors duration-200',
      },
      size: {
        sm: 'h-8 px-3.5 text-xs',
        md: 'h-10 px-5 text-sm',
        lg: 'h-11 px-6 text-sm',
        icon: 'h-9 w-9 p-0',
      },
    },
    defaultVariants: {
      variant: 'primary',
      size: 'md',
    },
  },
)

export interface PillButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof pillButtonVariants> {
  asChild?: boolean
}

export const PillButton = React.forwardRef<HTMLButtonElement, PillButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : 'button'
    return <Comp className={cn(pillButtonVariants({ variant, size, className }))} ref={ref} {...props} />
  },
)
PillButton.displayName = 'PillButton'
