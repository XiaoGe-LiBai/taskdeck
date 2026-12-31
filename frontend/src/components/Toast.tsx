import { createContext, useCallback, useContext, useState } from 'react'
import { CheckCircle2, AlertCircle, Info, X } from 'lucide-react'
import { cn } from '@/lib/utils'

export type ToastTone = 'sage' | 'amber' | 'rose' | 'neutral'

interface ToastItem {
  id: number
  tone: ToastTone
  title: string
  description?: string
}

interface ToastContextValue {
  push: (title: string, tone?: ToastTone, description?: string) => void
}

const ToastContext = createContext<ToastContextValue>({ push: () => {} })

export function useToast() {
  return useContext(ToastContext)
}

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])

  const dismiss = useCallback((id: number) => {
    setItems((prev) => prev.filter((item) => item.id !== id))
  }, [])

  const push = useCallback(
    (title: string, tone: ToastTone = 'neutral', description?: string) => {
      const id = Date.now() + Math.floor(Math.random() * 1000)
      setItems((prev) => [...prev.slice(-3), { id, tone, title, description }])
      window.setTimeout(() => dismiss(id), 3400)
    },
    [dismiss],
  )

  return (
    <ToastContext.Provider value={{ push }}>
      {children}
      <div className="pointer-events-none fixed bottom-24 right-4 z-50 flex w-[calc(100vw-2rem)] max-w-sm flex-col gap-2.5 sm:right-6 lg:bottom-6">
        {items.map((item) => {
          const barTone =
            item.tone === 'sage'
              ? 'bg-sage'
              : item.tone === 'amber'
                ? 'bg-amber'
                : item.tone === 'rose'
                  ? 'bg-rose'
                  : 'bg-ink-faint'
          return (
            <div
              key={item.id}
              className={cn(
                'motion-toast-enter pointer-events-auto relative overflow-hidden flex items-start gap-3 rounded-2xl border border-line-strong bg-surface/95 px-4 py-3 shadow-[var(--shadow-soft-hover)] backdrop-blur-xl transition-all duration-200',
              )}
            >
              <span className="mt-0.5 shrink-0">
                {item.tone === 'sage' && <CheckCircle2 className="size-4 text-sage" />}
                {item.tone === 'amber' && <AlertCircle className="size-4 text-amber" />}
                {item.tone === 'rose' && <AlertCircle className="size-4 text-rose" />}
                {item.tone === 'neutral' && <Info className="size-4 text-ink-muted" />}
              </span>
              <div className="min-w-0 flex-1">
                <div className="text-sm font-medium text-ink">{item.title}</div>
                {item.description && (
                  <div className="mt-0.5 text-xs text-ink-muted">{item.description}</div>
                )}
              </div>
              <button
                type="button"
                onClick={() => dismiss(item.id)}
                className="rounded-full p-0.5 text-ink-faint transition-colors hover:bg-black/5 hover:text-ink cursor-pointer"
                aria-label="关闭提示"
              >
                <X className="size-3.5" />
              </button>
              <span
                aria-hidden="true"
                className={cn(
                  'toast-progress-bar pointer-events-none absolute bottom-0 left-0 right-0 h-[2px] opacity-65',
                  barTone,
                )}
              />
            </div>
          )
        })}
      </div>
    </ToastContext.Provider>
  )
}
