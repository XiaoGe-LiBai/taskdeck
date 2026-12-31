import { useEffect, useRef, useState } from 'react'

/**
 * Smoothly animates numeric balance changes using requestAnimationFrame.
 * Respects prefers-reduced-motion and uses tabular-nums on caller.
 */
export function AnimatedNumber({
  value,
  formatter,
  duration = 280,
}: {
  value: number
  formatter: (v: number) => string
  duration?: number
}) {
  const [display, setDisplay] = useState(value)
  const prevRef = useRef(value)

  useEffect(() => {
    const startVal = prevRef.current
    const endVal = value
    if (startVal === endVal) return
    prevRef.current = endVal

    if (
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    ) {
      setDisplay(endVal)
      return
    }

    let rafId = 0
    const startTime = performance.now()
    const step = (now: number) => {
      const t = Math.min(1, (now - startTime) / duration)
      // ease-out cubic
      const eased = 1 - Math.pow(1 - t, 3)
      const current = startVal + (endVal - startVal) * eased
      setDisplay(t >= 1 ? endVal : Math.round(current))
      if (t < 1) {
        rafId = requestAnimationFrame(step)
      }
    }
    rafId = requestAnimationFrame(step)
    return () => cancelAnimationFrame(rafId)
  }, [value, duration])

  return <>{formatter(display)}</>
}
