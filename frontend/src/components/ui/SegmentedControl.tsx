import * as React from 'react'
import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { cn } from '@/lib/utils'

export interface SegmentedOption<T extends string> {
  value: T
  label: string
  icon?: React.ReactNode
}

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  className,
}: {
  options: ReadonlyArray<SegmentedOption<T>>
  value: T
  onChange: (next: T) => void
  className?: string
}) {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const btnRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const [thumb, setThumb] = useState<{ left: number; width: number; ready: boolean }>({
    left: 0,
    width: 0,
    ready: false,
  })

  const measure = useCallback(() => {
    const activeBtn = btnRefs.current[value]
    if (!activeBtn) return
    setThumb({
      left: activeBtn.offsetLeft,
      width: activeBtn.offsetWidth,
      ready: true,
    })
  }, [value])

  useLayoutEffect(() => {
    measure()
    const el = containerRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => measure())
    ro.observe(el)
    return () => ro.disconnect()
  }, [measure, options.length])

  return (
    <div
      ref={containerRef}
      role="tablist"
      className={cn(
        'relative inline-flex rounded-full border border-line bg-bg/85 p-1 backdrop-blur-md',
        className,
      )}
    >
      {thumb.ready && (
        <span
          aria-hidden="true"
          className="pill-primary pointer-events-none absolute bottom-1 top-1 left-0 rounded-full"
          style={{
            width: `${thumb.width}px`,
            transform: `translateX(${thumb.left}px)`,
            transition: 'transform 240ms cubic-bezier(0.22, 1, 0.36, 1), width 240ms cubic-bezier(0.22, 1, 0.36, 1)',
          }}
        />
      )}
      {options.map((opt) => {
        const active = opt.value === value
        return (
          <button
            key={opt.value}
            ref={(node) => {
              btnRefs.current[opt.value] = node
            }}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={cn(
              'relative z-10 flex flex-1 items-center justify-center gap-1.5 rounded-full px-3.5 py-2 text-xs font-medium whitespace-nowrap transition-colors duration-200 cursor-pointer active:scale-[0.98]',
              active ? 'text-white dark:text-[#141416]' : 'text-ink-muted hover:text-ink',
              active && !thumb.ready && 'pill-primary',
            )}
          >
            {opt.icon}
            <span>{opt.label}</span>
          </button>
        )
      })}
    </div>
  )
}
