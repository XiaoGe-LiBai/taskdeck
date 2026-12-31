import { useEffect, useRef } from 'react'
import { cn } from '@/lib/utils'

export interface CodeSlotsProps {
  value: string
  onChange: (next: string) => void
  length?: number
  state?: 'idle' | 'success' | 'error'
  /** Increment to trigger an error shake + clear animation */
  errorSignal?: number
  disabled?: boolean
  className?: string
}

/**
 * 6-digit numeric email OTP slots (for register / password reset only).
 * Light-first warm slots, sage-green filled/success border, shake-and-clear on error.
 * Intentionally NEVER auto-submits when filled.
 */
export function CodeSlots({
  value,
  onChange,
  length = 6,
  state = 'idle',
  errorSignal = 0,
  disabled = false,
  className,
}: CodeSlotsProps) {
  const inputRefs = useRef<Array<HTMLInputElement | null>>([])
  const containerRef = useRef<HTMLDivElement | null>(null)
  const digits = Array.from({ length }, (_, idx) => value[idx] ?? '')

  // On errorSignal bump, play shake animation, clear digits, and focus first slot
  useEffect(() => {
    if (errorSignal <= 0) return
    const el = containerRef.current
    if (el) {
      el.classList.remove('motion-shake')
      void el.offsetWidth
      el.classList.add('motion-shake')
    }
    const timer = window.setTimeout(() => {
      onChange('')
      inputRefs.current[0]?.focus()
    }, 260)
    return () => window.clearTimeout(timer)
  }, [errorSignal]) // eslint-disable-line react-hooks/exhaustive-deps

  const focusSlot = (idx: number) => {
    const clamped = Math.max(0, Math.min(length - 1, idx))
    inputRefs.current[clamped]?.focus()
    inputRefs.current[clamped]?.select()
  }

  const updateAt = (idx: number, raw: string) => {
    const clean = raw.replace(/\D/g, '')
    if (!clean) {
      const next = digits.slice()
      next[idx] = ''
      onChange(next.join(''))
      return
    }
    // Handle multi-char paste / autofill
    if (clean.length > 1) {
      const next = digits.slice()
      for (let i = 0; i < clean.length && idx + i < length; i++) {
        next[idx + i] = clean[i]
      }
      const joined = next.join('').slice(0, length)
      onChange(joined)
      focusSlot(Math.min(length - 1, idx + clean.length))
      return
    }
    const next = digits.slice()
    next[idx] = clean
    onChange(next.join('').slice(0, length))
    if (idx < length - 1) {
      focusSlot(idx + 1)
    }
  }

  const handleKeyDown = (idx: number, e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Backspace') {
      if (digits[idx]) {
        e.preventDefault()
        const next = digits.slice()
        next[idx] = ''
        onChange(next.join(''))
      } else if (idx > 0) {
        e.preventDefault()
        const next = digits.slice()
        next[idx - 1] = ''
        onChange(next.join(''))
        focusSlot(idx - 1)
      }
    } else if (e.key === 'ArrowLeft' && idx > 0) {
      e.preventDefault()
      focusSlot(idx - 1)
    } else if (e.key === 'ArrowRight' && idx < length - 1) {
      e.preventDefault()
      focusSlot(idx + 1)
    }
  }

  const handlePaste = (idx: number, e: React.ClipboardEvent<HTMLInputElement>) => {
    const text = e.clipboardData.getData('text').replace(/\D/g, '')
    if (!text) return
    e.preventDefault()
    updateAt(idx, text)
  }

  const isFilled = value.length === length && /^\d+$/.test(value)
  const effectiveState = state !== 'idle' ? state : isFilled ? 'success' : 'idle'

  return (
    <div
      ref={containerRef}
      className={cn('grid grid-cols-6 gap-2', className)}
      role="group"
      aria-label="6 位数字邮箱验证码"
    >
      {digits.map((digit, idx) => (
        <input
          key={idx}
          ref={(node) => {
            inputRefs.current[idx] = node
          }}
          type="text"
          inputMode="numeric"
          pattern="[0-9]*"
          autoComplete={idx === 0 ? 'one-time-code' : 'off'}
          maxLength={length}
          disabled={disabled}
          value={digit}
          aria-label={`验证码第 ${idx + 1} 位`}
          onChange={(e) => updateAt(idx, e.target.value)}
          onKeyDown={(e) => handleKeyDown(idx, e)}
          onPaste={(e) => handlePaste(idx, e)}
          onFocus={(e) => e.currentTarget.select()}
          className={cn(
            'h-12 w-full rounded-2xl border bg-surface text-center font-mono text-lg font-semibold tabular-nums text-ink outline-none transition-[border-color,box-shadow,transform,background-color] duration-200',
            'focus:scale-[1.03] focus:border-pill focus:ring-4 focus:ring-pill/10',
            'disabled:cursor-not-allowed disabled:opacity-50',
            effectiveState === 'error'
              ? 'border-rose bg-rose-soft/40 text-rose focus:border-rose focus:ring-rose/15'
              : effectiveState === 'success'
                ? 'border-sage/70 bg-sage-soft/35 text-ink focus:border-sage focus:ring-sage/15'
                : digit
                  ? 'border-pill/40 bg-surface'
                  : 'border-line-strong bg-bg/60',
          )}
        />
      ))}
    </div>
  )
}
