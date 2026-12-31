import type { CSSProperties } from 'react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { cn } from '@/lib/utils'

export interface BlurTextProps {
  text: string
  className?: string
  animateBy?: 'letters' | 'words'
  /** Per-glyph stagger delay in ms (recommended 18-26 for short Chinese headings) */
  delay?: number
  /** Per-glyph transition duration in seconds (recommended 0.28-0.35) */
  stepDuration?: number
  /** Initial blur radius in px (recommended 4-6) */
  blur?: number
  /** Initial vertical offset in px (recommended 8-14) */
  distance?: number
  direction?: 'top' | 'bottom'
  staggerFrom?: 'start' | 'center'
  trigger?: 'load' | 'view'
}

/**
 * Lightweight zero-dependency BlurText adapted from React Bits.
 * Uses GPU-composited opacity/transform/filter CSS keyframes, plays once only,
 * preserves full sr-only text, and instantly reveals under prefers-reduced-motion.
 */
export function BlurText({
  text,
  className,
  animateBy = 'letters',
  delay = 22,
  stepDuration = 0.32,
  blur = 5,
  distance = 10,
  direction = 'top',
  staggerFrom = 'start',
  trigger = 'load',
}: BlurTextProps) {
  const ref = useRef<HTMLSpanElement | null>(null)
  const [active, setActive] = useState(() => {
    if (trigger === 'load') return true
    if (typeof window !== 'undefined') {
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return true
      if (typeof IntersectionObserver === 'undefined') return true
    }
    return false
  })

  useEffect(() => {
    if (active || trigger !== 'view') return
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') {
      setActive(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setActive(true)
          io.disconnect()
        }
      },
      { threshold: 0.1 },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [active, trigger])

  const segments = useMemo(() => {
    if (animateBy === 'words') return text.split(' ')
    return Array.from(text)
  }, [text, animateBy])

  const offsetPx = direction === 'top' ? -Math.abs(distance) : Math.abs(distance)
  const mid = (segments.length - 1) / 2

  return (
    <span ref={ref} className={cn('inline-flex flex-wrap items-baseline', className)}>
      <span className="sr-only">{text}</span>
      {segments.map((seg, i) => {
        const order = staggerFrom === 'center' ? Math.abs(i - mid) : i
        const glyphDelay = Math.round(order * delay)
        const style: CSSProperties = {
          ['--bt-blur' as string]: `${blur}px`,
          ['--bt-offset' as string]: `${offsetPx}px`,
          ['--bt-dur' as string]: `${Math.round(stepDuration * 1000)}ms`,
          ['--bt-delay' as string]: `${glyphDelay}ms`,
        }
        return (
          <span
            key={`${seg}-${i}`}
            aria-hidden="true"
            style={style}
            className={cn(
              'whitespace-pre',
              active ? 'motion-blur-glyph' : 'opacity-0',
              animateBy === 'words' && i < segments.length - 1 && 'mr-[0.25em]',
            )}
          >
            {seg === ' ' ? '\u00A0' : seg}
          </span>
        )
      })}
    </span>
  )
}
