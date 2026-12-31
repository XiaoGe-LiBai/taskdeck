import type { CSSProperties, HTMLAttributes, ReactNode } from 'react'
import { useEffect, useLayoutEffect, useRef } from 'react'
import { cn } from '@/lib/utils'
import './MagicBento.css'

const useIsomorphicLayoutEffect = typeof window === 'undefined' ? useEffect : useLayoutEffect

function parseGlowRgb(value?: string): string {
  if (!value) return '24, 24, 27'
  const text = value.trim()
  const hex = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(text)
  if (hex) {
    const full = hex[1].length === 3 ? hex[1].replace(/./g, (d) => d + d) : hex[1]
    const r = parseInt(full.slice(0, 2), 16)
    const g = parseInt(full.slice(2, 4), 16)
    const b = parseInt(full.slice(4, 6), 16)
    return `${r}, ${g}, ${b}`
  }
  const nums = text.match(/[\d.]+/g)
  if (nums && nums.length >= 3) {
    return nums
      .slice(0, 3)
      .map((n) => Math.min(255, Math.max(0, Math.round(parseFloat(n)))))
      .join(', ')
  }
  return '24, 24, 27'
}

export interface MagicBentoGridProps extends HTMLAttributes<HTMLDivElement> {
  /** Glow color as hex (e.g. '#18181B', '#4F9A7A', '#C57B38', '#7C6FD6') or 'r, g, b' */
  glowColor?: string
  /** Spotlight diameter in px */
  spotlightRadius?: number
  enableBorderGlow?: boolean
  enableSpotlight?: boolean
  clickEffect?: boolean
  intro?: boolean
  disableAnimations?: boolean
  children: ReactNode
}

/**
 * Shared lightweight pointer engine adapted from React Bits MagicBento.
 * Attaches to real TaskDeck v2 Tailwind grids without altering layout, row heights,
 * or text selection inside inputs/calendars/tables/logs.
 */
export function MagicBentoGrid({
  glowColor = '#18181B',
  spotlightRadius = 280,
  enableBorderGlow = true,
  enableSpotlight = true,
  clickEffect = true,
  intro = true,
  disableAnimations = false,
  className,
  style,
  children,
  ...rest
}: MagicBentoGridProps) {
  const rootRef = useRef<HTMLDivElement | null>(null)
  const optsRef = useRef({
    enableBorderGlow,
    enableSpotlight,
    spotlightRadius,
    clickEffect,
    intro,
    disableAnimations,
  })
  optsRef.current = {
    enableBorderGlow,
    enableSpotlight,
    spotlightRadius,
    clickEffect,
    intro,
    disableAnimations,
  }

  useIsomorphicLayoutEffect(() => {
    const root = rootRef.current
    if (!root) return

    const reduced =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const coarsePointer =
      typeof window !== 'undefined' &&
      window.matchMedia('(hover: none), (pointer: coarse)').matches
    const motion = !optsRef.current.disableAnimations && !reduced
    const enablePointer = motion && !coarsePointer

    const getCards = (): HTMLElement[] =>
      Array.from(root.querySelectorAll<HTMLElement>('[data-mb-card]'))

    if (motion && optsRef.current.intro) {
      root.dataset.intro = ''
      const cards = getCards()
      cards.forEach((card, idx) => {
        card.style.setProperty('--mb-delay', `${Math.min(idx, 8) * 45}ms`)
        card.dataset.state = 'in'
      })
      const settle = window.setTimeout(() => {
        getCards().forEach((c) => c.style.setProperty('--mb-delay', '0ms'))
      }, 900)
      if (!enablePointer) {
        return () => window.clearTimeout(settle)
      }
    } else {
      delete root.dataset.intro
      getCards().forEach((card) => {
        card.style.setProperty('--mb-delay', '0ms')
        card.dataset.state = 'in'
      })
      if (!enablePointer) return
    }

    const pointer = { x: -1e5, y: -1e5, inside: false, downEl: null as HTMLElement | null }
    const light = { x: -1e5, y: -1e5, near: 0, ready: false }
    const wave = { x: 0, y: 0, t: -1, duration: 0.9, reach: 700 }
    const cardState = new WeakMap<
      HTMLElement,
      { hot: number; press: number; vpress: number; rx: number; ry: number }
    >()

    let bounds: DOMRect | null = null
    let cardRects = new Map<HTMLElement, DOMRect>()
    let dirty = true
    let raf = 0
    let last = 0
    let visible = true

    const measure = () => {
      dirty = false
      bounds = root.getBoundingClientRect()
      cardRects = new Map()
      for (const card of getCards()) {
        cardRects.set(card, card.getBoundingClientRect())
      }
    }

    const getState = (card: HTMLElement) => {
      let st = cardState.get(card)
      if (!st) {
        st = { hot: 0, press: 1, vpress: 0, rx: 0, ry: 0 }
        cardState.set(card, st)
      }
      return st
    }

    const startWave = (x: number, y: number) => {
      if (!bounds) measure()
      if (!bounds) return
      wave.x = x
      wave.y = y
      wave.t = 0
      wave.reach =
        Math.max(
          Math.hypot(x - bounds.left, y - bounds.top),
          Math.hypot(x - bounds.right, y - bounds.top),
          Math.hypot(x - bounds.left, y - bounds.bottom),
          Math.hypot(x - bounds.right, y - bounds.bottom),
        ) + 120
    }

    const frame = (now: number) => {
      raf = 0
      const dt = Math.min(0.05, (now - last) / 1000 || 0)
      last = now
      if (dirty) measure()

      const s = optsRef.current
      const margin = s.spotlightRadius * 0.5
      const near =
        pointer.inside &&
        bounds &&
        pointer.x > bounds.left - margin &&
        pointer.x < bounds.right + margin &&
        pointer.y > bounds.top - margin &&
        pointer.y < bounds.bottom + margin
          ? 1
          : 0

      if (!light.ready && near) {
        light.x = pointer.x
        light.y = pointer.y
        light.ready = true
      }

      const follow = 1 - Math.exp(-dt / 0.05)
      light.x += (pointer.x - light.x) * follow
      light.y += (pointer.y - light.y) * follow
      const fade = 1 - Math.exp(-dt / (near > light.near ? 0.12 : 0.35))
      light.near += (near - light.near) * fade

      let busy = false
      if (Math.abs(near - light.near) < 0.002) light.near = near
      else busy = true
      if (Math.abs(pointer.x - light.x) + Math.abs(pointer.y - light.y) > 0.35) busy = true

      let waveRadius = 0
      let waveAlpha = 0
      if (wave.t >= 0) {
        wave.t += dt
        const p = Math.min(1, wave.t / wave.duration)
        waveRadius = wave.reach * (1 - Math.pow(1 - p, 2.2))
        waveAlpha = Math.pow(1 - p, 1.35)
        if (p >= 1) {
          wave.t = -1
          waveAlpha = 0
        } else {
          busy = true
        }
      }

      for (const [card, rect] of cardRects.entries()) {
        const st = getState(card)
        const lx = light.x - rect.left
        const ly = light.y - rect.top
        const px = pointer.x - rect.left
        const py = pointer.y - rect.top
        const inside =
          pointer.inside && px >= 0 && py >= 0 && px <= rect.width && py <= rect.height

        const hotTarget = inside && s.enableSpotlight ? 1 : 0
        st.hot += (hotTarget - st.hot) * (1 - Math.exp(-dt / (hotTarget > st.hot ? 0.14 : 0.28)))
        if (Math.abs(hotTarget - st.hot) < 0.002) st.hot = hotTarget
        else busy = true

        // Subtle damped 3D micro-tilt on desktop hover (±2.0deg max)
        const tiltMax = 2.0
        const rxTarget =
          inside && rect.height > 0 ? ((0.5 - py / rect.height) * 2 * tiltMax) : 0
        const ryTarget =
          inside && rect.width > 0 ? ((px / rect.width - 0.5) * 2 * tiltMax) : 0
        const tiltLerp = 1 - Math.exp(-dt / (inside ? 0.1 : 0.22))
        st.rx += (rxTarget - st.rx) * tiltLerp
        st.ry += (ryTarget - st.ry) * tiltLerp
        if (Math.abs(rxTarget - st.rx) < 0.01 && Math.abs(ryTarget - st.ry) < 0.01) {
          st.rx = rxTarget
          st.ry = ryTarget
        } else {
          busy = true
        }

        const pressTarget = pointer.downEl === card && s.clickEffect ? 0.988 : 1
        st.vpress += (420 * (pressTarget - st.press) - 28 * st.vpress) * dt
        st.press += st.vpress * dt
        if (Math.abs(pressTarget - st.press) < 0.0004 && Math.abs(st.vpress) < 0.002) {
          st.press = pressTarget
          st.vpress = 0
        } else {
          busy = true
        }

        card.style.setProperty('--mb-x', `${lx.toFixed(1)}px`)
        card.style.setProperty('--mb-y', `${ly.toFixed(1)}px`)
        card.style.setProperty('--mb-near', (s.enableBorderGlow ? light.near : 0).toFixed(3))
        card.style.setProperty('--mb-hot', st.hot.toFixed(3))
        card.style.setProperty('--mb-press', st.press.toFixed(4))
        card.style.setProperty('--mb-rx', `${st.rx.toFixed(2)}deg`)
        card.style.setProperty('--mb-ry', `${st.ry.toFixed(2)}deg`)
        card.style.setProperty('--mb-wx', `${(wave.x - rect.left).toFixed(1)}px`)
        card.style.setProperty('--mb-wy', `${(wave.y - rect.top).toFixed(1)}px`)
        card.style.setProperty('--mb-wr', `${waveRadius.toFixed(1)}px`)
        card.style.setProperty('--mb-wa', waveAlpha.toFixed(3))
      }

      if (busy && visible) {
        raf = requestAnimationFrame(frame)
      }
    }

    const wake = () => {
      if (raf || !visible) return
      last = performance.now()
      raf = requestAnimationFrame(frame)
    }

    const onPointerMove = (e: PointerEvent) => {
      pointer.x = e.clientX
      pointer.y = e.clientY
      pointer.inside = true
      wake()
    }

    const onPointerOut = (e: PointerEvent) => {
      if (e.relatedTarget) return
      pointer.inside = false
      pointer.downEl = null
      wake()
    }

    const onPointerDown = (e: PointerEvent) => {
      const target = e.target
      const card =
        target instanceof Element ? target.closest<HTMLElement>('[data-mb-card]') : null
      // Never press-scale when interacting with form inputs/selects/textareas
      const isFormEl =
        target instanceof Element &&
        Boolean(target.closest('input, textarea, select, option, button, a'))
      pointer.x = e.clientX
      pointer.y = e.clientY
      pointer.inside = true
      pointer.downEl = card && root.contains(card) && !isFormEl ? card : null
      wake()
    }

    const release = () => {
      if (!pointer.downEl) return
      pointer.downEl = null
      wake()
    }

    const onClick = (e: MouseEvent) => {
      if (!optsRef.current.clickEffect) return
      const target = e.target
      // Avoid double-burst when clicking buttons/links (ClickSpark handles CTA buttons)
      if (
        target instanceof Element &&
        target.closest('button, a, input, select, textarea, [contenteditable="true"]')
      ) {
        return
      }
      const card =
        target instanceof Element ? target.closest<HTMLElement>('[data-mb-card]') : null
      if (!card || !root.contains(card)) return
      if (e.detail === 0) {
        const rect = card.getBoundingClientRect()
        startWave(rect.left + rect.width / 2, rect.top + rect.height / 2)
      } else {
        startWave(e.clientX, e.clientY)
      }
      wake()
    }

    const onScrollOrResize = () => {
      dirty = true
      wake()
    }

    const io =
      typeof IntersectionObserver !== 'undefined'
        ? new IntersectionObserver((entries) => {
            visible = entries.some((en) => en.isIntersecting)
            if (visible) {
              dirty = true
              wake()
            }
          })
        : null
    io?.observe(root)

    window.addEventListener('pointermove', onPointerMove, { passive: true })
    window.addEventListener('pointerdown', onPointerDown, { passive: true })
    window.addEventListener('pointerup', release, { passive: true })
    window.addEventListener('pointercancel', release, { passive: true })
    window.addEventListener('scroll', onScrollOrResize, { passive: true, capture: true })
    window.addEventListener('resize', onScrollOrResize, { passive: true })
    document.addEventListener('pointerout', onPointerOut)
    root.addEventListener('click', onClick)

    return () => {
      cancelAnimationFrame(raf)
      io?.disconnect()
      window.removeEventListener('pointermove', onPointerMove)
      window.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('pointerup', release)
      window.removeEventListener('pointercancel', release)
      window.removeEventListener('scroll', onScrollOrResize, { capture: true })
      window.removeEventListener('resize', onScrollOrResize)
      document.removeEventListener('pointerout', onPointerOut)
      root.removeEventListener('click', onClick)
    }
  }, [])

  const glowRgb = parseGlowRgb(glowColor)

  return (
    <div
      ref={rootRef}
      className={cn('mb-grid', className)}
      style={
        {
          '--mb-glow-rgb': glowRgb,
          '--mb-spot-size': `${Math.max(80, spotlightRadius)}px`,
          '--mb-border-size': `${Math.round(Math.max(80, spotlightRadius) * 0.75)}px`,
          ...style,
        } as CSSProperties
      }
      {...rest}
    >
      {children}
    </div>
  )
}

export interface MagicBentoCardProps extends HTMLAttributes<HTMLDivElement> {
  /** Optional per-card glow color override (hex or 'r, g, b') */
  glowColor?: string
  /** Optional hover elevation */
  interactive?: boolean
  children: ReactNode
}

/**
 * Reusable warm-white glass card enhanced with MagicBento spotlight,
 * cross-card border glow, and click wave layers. Text selection stays enabled.
 */
export function MagicBentoCard({
  glowColor,
  interactive = false,
  className,
  style,
  children,
  ...rest
}: MagicBentoCardProps) {
  const customStyle: CSSProperties = glowColor
    ? ({ '--mb-glow-rgb': parseGlowRgb(glowColor), ...style } as CSSProperties)
    : ({ ...style } as CSSProperties)

  return (
    <div
      data-mb-card=""
      className={cn('glass-card mb-card flex flex-col p-6', interactive && 'glass-card-hover', className)}
      style={customStyle}
      {...rest}
    >
      <span className="mb-card__light" aria-hidden="true" />
      <div className="mb-card__content">{children}</div>
      <span className="mb-card__border" aria-hidden="true" />
    </div>
  )
}
