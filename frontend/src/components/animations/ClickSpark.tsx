import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
  type CSSProperties,
  type ReactNode,
} from 'react'
import { cn } from '@/lib/utils'

export const SPARK_COLORS_LIGHT = ['#18181B', '#4F9A7A', '#C57B38'] as const
export const SPARK_COLORS_DARK = ['#F4F2EE', '#C57B38', '#7C6FD6'] as const

export interface SparkOptions {
  colors?: readonly string[]
  sparkCount?: number
  sparkSize?: number
  sparkWidth?: number
  sparkRadius?: number
  duration?: number
  randomness?: number
  glow?: number
  shape?: 'line' | 'dot'
}

export interface ClickSparkHandle {
  spark: (x?: number, y?: number, options?: SparkOptions) => void
}

interface SparkParticle {
  x: number
  y: number
  angle: number
  startTime: number
  duration: number
  size: number
  width: number
  radius: number
  color: string
  glow: number
  shape: 'line' | 'dot'
}

type SparkListener = (x: number, y: number, opts?: SparkOptions) => void

let globalSparkListener: SparkListener | null = null

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

function isCoarsePointer(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(hover: none), (pointer: coarse)').matches
  )
}

/**
 * Trigger a restrained ClickSpark burst on the shared viewport canvas.
 * Automatically respects prefers-reduced-motion and mobile throttling.
 */
export function triggerClickSpark(x: number, y: number, opts?: SparkOptions): void {
  if (prefersReducedMotion()) return
  globalSparkListener?.(x, y, opts)
}

/**
 * Restrained celebratory micro-burst for positive reward milestones
 * (check-in win, lucky flip bonus, card redeem, activity enroll).
 */
export function triggerCelebrateBurst(x?: number, y?: number): void {
  if (prefersReducedMotion() || typeof window === 'undefined') return
  const cx = x ?? window.innerWidth * 0.5
  const cy = y ?? window.innerHeight * 0.38
  const palette = ['#C57B38', '#4F9A7A', '#7C6FD6', '#E5A05D', '#6AC49F'] as const
  globalSparkListener?.(cx, cy, {
    colors: palette,
    sparkCount: 12,
    sparkSize: 12,
    sparkWidth: 2,
    sparkRadius: 48,
    duration: 560,
    randomness: 0.35,
    glow: 0.25,
    shape: 'line',
  })
  globalSparkListener?.(cx, cy, {
    colors: palette,
    sparkCount: 10,
    sparkSize: 6,
    sparkWidth: 2.6,
    sparkRadius: 62,
    duration: 640,
    randomness: 0.45,
    glow: 0.2,
    shape: 'dot',
  })
}

/**
 * Single fixed pointer-events:none overlay canvas mounted once in the app root.
 * Eliminates wrapper DOM bloat and layout jitter on buttons.
 */
export function ClickSparkOverlay() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const sparksRef = useRef<SparkParticle[]>([])
  const rafRef = useRef<number>(0)

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return

    const resize = () => {
      const dpr = Math.min(window.devicePixelRatio || 1, 2)
      const w = window.innerWidth
      const h = window.innerHeight
      canvas.width = Math.max(1, Math.round(w * dpr))
      canvas.height = Math.max(1, Math.round(h * dpr))
      canvas.style.width = `${w}px`
      canvas.style.height = `${h}px`
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
    }

    resize()
    window.addEventListener('resize', resize, { passive: true })

    const draw = (now: number) => {
      rafRef.current = 0
      const w = window.innerWidth
      const h = window.innerHeight
      ctx.clearRect(0, 0, w, h)

      const alive: SparkParticle[] = []
      for (const s of sparksRef.current) {
        const elapsed = now - s.startTime
        if (elapsed >= s.duration) continue
        const p = elapsed / s.duration
        // ease-out cubic
        const eased = 1 - Math.pow(1 - p, 3)
        const dist = eased * s.radius
        const lineLen = s.size * (1 - eased * 0.85)
        const alpha = Math.max(0, 1 - Math.pow(p, 1.35))

        ctx.save()
        ctx.globalAlpha = alpha
        if (s.glow > 0) {
          ctx.shadowBlur = s.glow * 16
          ctx.shadowColor = s.color
        }
        if (s.shape === 'dot') {
          const cx = s.x + Math.cos(s.angle) * dist
          const cy = s.y + Math.sin(s.angle) * dist
          ctx.fillStyle = s.color
          ctx.beginPath()
          ctx.arc(cx, cy, Math.max(0.8, s.width * (1 - p * 0.6)), 0, Math.PI * 2)
          ctx.fill()
        } else {
          const x1 = s.x + Math.cos(s.angle) * dist
          const y1 = s.y + Math.sin(s.angle) * dist
          const x2 = s.x + Math.cos(s.angle) * (dist + lineLen)
          const y2 = s.y + Math.sin(s.angle) * (dist + lineLen)
          ctx.strokeStyle = s.color
          ctx.lineWidth = s.width
          ctx.lineCap = 'round'
          ctx.beginPath()
          ctx.moveTo(x1, y1)
          ctx.lineTo(x2, y2)
          ctx.stroke()
        }
        ctx.restore()
        alive.push(s)
      }

      sparksRef.current = alive
      if (alive.length > 0) {
        rafRef.current = requestAnimationFrame(draw)
      }
    }

    const spawn: SparkListener = (x, y, opts) => {
      if (prefersReducedMotion()) return
      const coarse = isCoarsePointer()
      const colors = opts?.colors ?? SPARK_COLORS_LIGHT
      const count = coarse ? Math.min(4, opts?.sparkCount ?? 6) : (opts?.sparkCount ?? 6)
      const size = opts?.sparkSize ?? 10
      const width = opts?.sparkWidth ?? 1.6
      const radius = coarse ? Math.min(18, opts?.sparkRadius ?? 24) : (opts?.sparkRadius ?? 24)
      const duration = opts?.duration ?? 420
      const randomness = opts?.randomness ?? 0.18
      const glow = opts?.glow ?? 0.12
      const shape = opts?.shape ?? 'line'
      const now = performance.now()

      const baseOffset = Math.random() * Math.PI * 2
      for (let i = 0; i < count; i++) {
        const angle =
          baseOffset + (Math.PI * 2 * i) / count + (Math.random() - 0.5) * randomness * 1.4
        const speedMul = 1 + (Math.random() - 0.5) * randomness
        sparksRef.current.push({
          x,
          y,
          angle,
          startTime: now,
          duration,
          size: size * speedMul,
          width,
          radius: radius * speedMul,
          color: colors[i % colors.length],
          glow,
          shape,
        })
      }
      if (!rafRef.current) {
        rafRef.current = requestAnimationFrame(draw)
      }
    }

    globalSparkListener = spawn
    return () => {
      globalSparkListener = null
      cancelAnimationFrame(rafRef.current)
      window.removeEventListener('resize', resize)
    }
  }, [])

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-[90]"
    />
  )
}

export interface ClickSparkProps extends SparkOptions {
  children: ReactNode
  className?: string
  style?: CSSProperties
  disabled?: boolean
}

/**
 * Local inline-flex ClickSpark wrapper with imperative ref.spark(x, y).
 * Never forces width:100%/height:100% unless requested via className/style.
 */
export const ClickSpark = forwardRef<ClickSparkHandle, ClickSparkProps>(
  (
    {
      children,
      className,
      style,
      disabled = false,
      colors = SPARK_COLORS_LIGHT,
      sparkCount = 6,
      sparkSize = 10,
      sparkWidth = 1.6,
      sparkRadius = 24,
      duration = 420,
      randomness = 0.18,
      glow = 0.12,
      shape = 'line',
    },
    ref,
  ) => {
    const wrapRef = useRef<HTMLSpanElement | null>(null)

    useImperativeHandle(ref, () => ({
      spark: (x?: number, y?: number, override?: SparkOptions) => {
        if (disabled || prefersReducedMotion()) return
        let tx = x
        let ty = y
        if ((tx === undefined || ty === undefined) && wrapRef.current) {
          const rect = wrapRef.current.getBoundingClientRect()
          tx = rect.left + rect.width / 2
          ty = rect.top + rect.height / 2
        }
        if (tx !== undefined && ty !== undefined) {
          triggerClickSpark(tx, ty, {
            colors,
            sparkCount,
            sparkSize,
            sparkWidth,
            sparkRadius,
            duration,
            randomness,
            glow,
            shape,
            ...override,
          })
        }
      },
    }))

    return (
      <span
        ref={wrapRef}
        className={cn('relative inline-flex', className)}
        style={style}
        onClick={(e) => {
          if (disabled) return
          const target = e.target as Element | null
          if (target?.closest('input, textarea, select, [contenteditable="true"]')) return
          const rect = e.currentTarget.getBoundingClientRect()
          const isKeyboard = e.detail === 0
          const sx = isKeyboard ? rect.left + rect.width / 2 : e.clientX
          const sy = isKeyboard ? rect.top + rect.height / 2 : e.clientY
          triggerClickSpark(sx, sy, {
            colors,
            sparkCount,
            sparkSize,
            sparkWidth,
            sparkRadius,
            duration,
            randomness,
            glow,
            shape,
          })
        }}
      >
        {children}
      </span>
    )
  },
)
ClickSpark.displayName = 'ClickSpark'
