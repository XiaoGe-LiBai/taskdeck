import {
  Children,
  isValidElement,
  useEffect,
  useRef,
  type CSSProperties,
  type ReactElement,
  type ReactNode,
} from 'react'
import { Check } from 'lucide-react'
import { cn } from '@/lib/utils'
import './Stepper.css'

export interface StepProps {
  title: string
  description?: string
  children: ReactNode
}

export function Step({ children }: StepProps) {
  return <>{children}</>
}

export interface StepperProps {
  step: number
  onStepChange: (nextStep: number) => void
  allowJump?: boolean
  theme?: 'light' | 'dark'
  frame?: boolean
  width?: string | number
  radius?: number
  transition?: 'slide' | 'fade' | 'none'
  className?: string
  style?: CSSProperties
  children: ReactNode
}

/**
 * Controlled light-theme Stepper without heavy external animation dependencies.
 * All form state remains in the parent component so switching steps never loses values.
 */
export function Stepper({
  step,
  onStepChange,
  allowJump = true,
  theme = 'light',
  frame = false,
  width = '100%',
  radius = 16,
  transition = 'slide',
  className,
  style,
  children,
}: StepperProps) {
  const prevStepRef = useRef(step)
  const dir = step >= prevStepRef.current ? 'next' : 'prev'
  useEffect(() => {
    prevStepRef.current = step
  }, [step])

  const steps = Children.toArray(children).filter(
    (child): child is ReactElement<StepProps> =>
      isValidElement(child) && (child.props as StepProps).title !== undefined,
  )

  const safeIdx = Math.max(0, Math.min(steps.length - 1, step))
  const current = steps[safeIdx]

  const animClass =
    transition === 'none'
      ? ''
      : transition === 'fade'
        ? 'td-step-panel--fade'
        : dir === 'next'
          ? 'td-step-panel--next'
          : 'td-step-panel--prev'

  return (
    <div
      className={cn(
        'td-stepper',
        'stepper',
        theme === 'dark' ? 'td-stepper--dark' : 'td-stepper--light',
        frame && 'td-stepper--framed stepper--framed',
        className,
      )}
      style={{
        width: typeof width === 'number' ? `${width}px` : width,
        ['--st-radius' as string]: `${radius}px`,
        ...style,
      }}
    >
      <div className="td-stepper__track stepper__track" role="tablist" aria-label="配置步骤">
        {steps.map((el, idx) => {
          const state = idx < safeIdx ? 'done' : idx === safeIdx ? 'active' : 'pending'
          const canClick = allowJump && idx <= safeIdx
          return (
            <div key={el.props.title} className="td-stepper__item">
              <button
                type="button"
                role="tab"
                aria-selected={idx === safeIdx}
                data-state={state}
                disabled={!canClick && idx !== safeIdx}
                onClick={() => {
                  if (canClick) onStepChange(idx)
                }}
                className="td-stepper__node"
              >
                <span className="td-stepper__indicator">
                  {state === 'done' ? <Check className="size-3.5" strokeWidth={2.6} /> : idx + 1}
                </span>
                <span className="td-stepper__meta">
                  <span className="td-stepper__title">{el.props.title}</span>
                </span>
              </button>
              {idx < steps.length - 1 && (
                <div className="td-stepper__line" data-done={idx < safeIdx ? 'true' : 'false'}>
                  <div className="td-stepper__line-fill" />
                </div>
              )}
            </div>
          )
        })}
      </div>

      {/* Mobile current step caption */}
      <div className="flex items-center justify-between border-b border-black/[0.06] pb-2 text-xs sm:hidden">
        <span className="font-semibold text-ink">
          步骤 {safeIdx + 1}/{steps.length} · {current?.props.title}
        </span>
        {current?.props.description && (
          <span className="truncate text-[11px] text-ink-faint">{current.props.description}</span>
        )}
      </div>

      <div key={safeIdx} className={cn('td-stepper__body stepper__body', animClass)}>
        {current}
      </div>
    </div>
  )
}
