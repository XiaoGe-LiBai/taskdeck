import { useCallback, useEffect, useRef, useState } from 'react'
import { Check, Copy, Eye, EyeOff, Lock, ShieldCheck } from 'lucide-react'
import { useToast } from '@/components/Toast'
import { PillButton } from '@/components/ui/PillButton'
import { copyText } from '@/lib/clipboard'
import { cn } from '@/lib/utils'

function maskCardCode(code: string): string {
  const trimmed = code.trim()
  if (trimmed.length <= 6) return '••••••'
  const prefix = trimmed.slice(0, Math.min(4, trimmed.length - 4))
  const suffix = trimmed.slice(-2)
  return `${prefix}${'•'.repeat(Math.max(6, Math.min(12, trimmed.length - prefix.length - suffix.length)))}${suffix}`
}

export interface KeyRevealProps {
  codes: string[]
  /** Auto-hide timeout in seconds after revealing (default 15s) */
  autoHideSeconds?: number
  onCopied?: () => void
  className?: string
}

/**
 * One-time plaintext anti-shoulder-surfing reveal for newly generated card batches.
 * Masked by default; hold-to-peek or click toggle to reveal; auto-hides after timeout.
 * Copy uses the 3-tier reliable fallback (HTTPS + HTTP LAN).
 */
export function KeyReveal({
  codes,
  autoHideSeconds = 15,
  onCopied,
  className,
}: KeyRevealProps) {
  const { push } = useToast()
  const [revealed, setRevealed] = useState(false)
  const [holding, setHolding] = useState(false)
  const [secondsLeft, setSecondsLeft] = useState(0)
  const [copiedAll, setCopiedAll] = useState(false)
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null)
  const textareaRef = useRef<HTMLTextAreaElement | null>(null)

  const isVisible = revealed || holding

  useEffect(() => {
    if (!revealed) {
      setSecondsLeft(0)
      return
    }
    setSecondsLeft(autoHideSeconds)
    const timer = window.setInterval(() => {
      setSecondsLeft((prev) => {
        if (prev <= 1) {
          setRevealed(false)
          return 0
        }
        return prev - 1
      })
    }, 1000)
    return () => window.clearInterval(timer)
  }, [revealed, autoHideSeconds])

  const handleToggleReveal = useCallback(() => {
    setRevealed((prev) => !prev)
  }, [])

  const handleCopyAll = useCallback(async () => {
    const text = codes.join('\n')
    if (!text) {
      push('没有可复制的卡密内容', 'amber')
      return
    }
    const res = await copyText(text, textareaRef.current)
    if (res.ok) {
      setCopiedAll(true)
      onCopied?.()
      push(`已复制全部 ${codes.length} 张卡密`, 'sage')
      window.setTimeout(() => setCopiedAll(false), 1800)
      return
    }
    if (res.method === 'selected') {
      setRevealed(true)
      push('已选中明文，请按 Ctrl+C 复制', 'amber')
      return
    }
    push('复制失败，请先点击显示明文后手动复制', 'amber')
  }, [codes, onCopied, push])

  const handleCopyOne = useCallback(
    async (code: string, idx: number) => {
      const res = await copyText(code)
      if (res.ok) {
        setCopiedIdx(idx)
        onCopied?.()
        push('已复制单张卡密', 'sage')
        window.setTimeout(() => setCopiedIdx((cur) => (cur === idx ? null : cur)), 1600)
      } else {
        setRevealed(true)
        push('当前环境限制自动复制，已展开明文请手动复制', 'amber')
      }
    },
    [onCopied, push],
  )

  return (
    <div className={cn('space-y-2.5', className)}>
      {/* Anti-peek toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/70 px-3.5 py-2">
        <div className="flex items-center gap-2 text-xs text-ink-muted">
          {isVisible ? (
            <ShieldCheck className="size-3.5 text-sage" />
          ) : (
            <Lock className="size-3.5 text-amber" />
          )}
          <span>
            {holding
              ? '按住预览中（松开即掩码）'
              : revealed
                ? `明文已揭示 · ${secondsLeft}s 后自动隐藏`
                : '防窥保护已开启（默认打码）'}
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {!revealed && (
            <button
              type="button"
              onPointerDown={() => setHolding(true)}
              onPointerUp={() => setHolding(false)}
              onPointerLeave={() => setHolding(false)}
              onPointerCancel={() => setHolding(false)}
              className="inline-flex h-7 items-center gap-1 rounded-full border border-line-strong bg-surface px-2.5 text-[11px] font-medium text-ink transition-colors hover:bg-bg cursor-pointer select-none"
            >
              <Eye className="size-3" />
              按住预览
            </button>
          )}
          <button
            type="button"
            onClick={handleToggleReveal}
            className="inline-flex h-7 items-center gap-1 rounded-full border border-line-strong bg-surface px-2.5 text-[11px] font-medium text-ink transition-colors hover:bg-bg cursor-pointer"
          >
            {revealed ? <EyeOff className="size-3" /> : <Eye className="size-3" />}
            {revealed ? '立即隐藏' : '点击显示'}
          </button>
        </div>
      </div>

      {/* Reveal surface */}
      {codes.length <= 20 ? (
        <div className="log-scroll max-h-60 space-y-1.5 overflow-y-auto rounded-2xl border border-white/10 bg-[#141416] p-3 font-mono text-xs text-white">
          {codes.map((code, idx) => (
            <div
              key={`${idx}-${code.slice(0, 6)}`}
              className="flex items-center justify-between gap-2 rounded-xl bg-white/[0.04] px-3 py-1.5 transition-colors hover:bg-white/[0.07]"
            >
              <span
                className={cn(
                  'select-text truncate tracking-wider transition-[filter,opacity] duration-200',
                  !isVisible && 'select-none text-white/60',
                )}
              >
                {isVisible ? code : maskCardCode(code)}
              </span>
              <button
                type="button"
                onClick={() => void handleCopyOne(code, idx)}
                className="inline-flex shrink-0 items-center gap-1 rounded-full bg-white/10 px-2 py-0.5 text-[10px] text-white/85 transition-colors hover:bg-white/20 cursor-pointer"
                aria-label={`复制第 ${idx + 1} 张卡密`}
              >
                {copiedIdx === idx ? (
                  <>
                    <Check className="size-3 text-emerald-400" />
                    已复制
                  </>
                ) : (
                  <>
                    <Copy className="size-3" />
                    复制
                  </>
                )}
              </button>
            </div>
          ))}
        </div>
      ) : (
        <div className="relative">
          <textarea
            ref={textareaRef}
            readOnly
            rows={9}
            value={isVisible ? codes.join('\n') : codes.map(maskCardCode).join('\n')}
            onClick={(e) => {
              if (!isVisible) return
              e.currentTarget.select()
              e.currentTarget.setSelectionRange(0, e.currentTarget.value.length)
            }}
            style={{ userSelect: isVisible ? 'text' : 'none', WebkitUserSelect: isVisible ? 'text' : 'none' }}
            className={cn(
              'log-scroll w-full overflow-y-auto rounded-2xl border border-white/10 bg-[#141416] p-3.5 font-mono text-xs leading-relaxed text-white outline-none transition-[filter] duration-200 focus:ring-2 focus:ring-violet/40',
              isVisible ? 'cursor-text' : 'cursor-default text-white/55',
            )}
          />
        </div>
      )}

      {/* Hidden selectable fallback for small lists */}
      {codes.length <= 20 && (
        <textarea
          ref={textareaRef}
          readOnly
          tabIndex={-1}
          aria-hidden="true"
          value={codes.join('\n')}
          className="sr-only"
        />
      )}

      {/* Quick Copy All action */}
      <div className="flex items-center justify-between gap-2 pt-0.5">
        <span className="font-mono text-[10px] text-ink-faint">
          共 {codes.length} 张 · 复制无需展开明文
        </span>
        <PillButton size="sm" variant="secondary" onClick={() => void handleCopyAll()}>
          {copiedAll ? <Check className="size-3.5 text-sage" /> : <Copy className="size-3.5" />}
          {copiedAll ? '已复制全部' : '复制全部'}
        </PillButton>
      </div>
    </div>
  )
}
