import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Bell, CheckCircle2, Eye, EyeOff, Save, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { getMyAccountPush, updateMyAccountPush } from '@/lib/api/sdk.gen'
import type { BoundAccountOut } from '@/lib/api/types.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { useDialogA11y } from '@/lib/useDialogA11y'
import { cn } from '@/lib/utils'

type PushChannel = 'none' | 'serverchan' | 'pushplus' | 'qywx' | 'webhook'

const PUSH_CHANNELS: ReadonlyArray<{
  value: PushChannel
  label: string
  tokenLabel: string
  placeholder: string
}> = [
  { value: 'none', label: '关闭推送', tokenLabel: '', placeholder: '' },
  {
    value: 'serverchan',
    label: 'Server酱',
    tokenLabel: 'SendKey',
    placeholder: 'SCT... 或 sctp...',
  },
  {
    value: 'pushplus',
    label: 'PushPlus',
    tokenLabel: 'PushPlus Token',
    placeholder: '输入 PushPlus Token',
  },
  {
    value: 'qywx',
    label: '企业微信',
    tokenLabel: '群机器人 Key',
    placeholder: '输入企业微信群机器人 Webhook Key',
  },
  {
    value: 'webhook',
    label: 'Webhook',
    tokenLabel: 'Webhook URL',
    placeholder: 'https://example.com/hook',
  },
]

export function YybAccountPushModal({
  open,
  account,
  onClose,
}: {
  open: boolean
  account: BoundAccountOut | null
  onClose: () => void
}) {
  const qc = useQueryClient()
  const { push } = useToast()
  const panelRef = useRef<HTMLDivElement | null>(null)
  useDialogA11y(open && Boolean(account), onClose, panelRef)

  const [channel, setChannel] = useState<PushChannel>('none')
  const [token, setToken] = useState('')
  const [topic, setTopic] = useState('')
  const [showToken, setShowToken] = useState(false)

  const pushQuery = useQuery({
    queryKey: ['my-account-push', account?.id],
    enabled: open && Boolean(account),
    queryFn: async () =>
      unwrapOrThrow(
        await getMyAccountPush({
          path: { account_id: account!.id },
        }),
      ),
    retry: false,
  })

  useEffect(() => {
    if (!open) return
    setToken('')
    setTopic('')
    setShowToken(false)
  }, [open, account?.id])

  useEffect(() => {
    if (pushQuery.data) {
      setChannel((pushQuery.data.channel as PushChannel) || 'none')
    }
  }, [pushQuery.data])

  const saveMutation = useMutation({
    mutationFn: async () => {
      if (!account) throw new Error('未选择账号')
      const cleanToken = token.trim()
      const cleanTopic = topic.trim()
      return unwrapOrThrow(
        await updateMyAccountPush({
          path: { account_id: account.id },
          body: {
            channel,
            token: channel === 'none' ? '' : cleanToken,
            topic: channel === 'pushplus' && cleanTopic ? cleanTopic : null,
          },
        }),
      )
    },
    onSuccess: (res) => {
      setToken('')
      setTopic('')
      push(
        res.channel === 'none' ? '已关闭该账号独立推送' : `已保存独立推送配置 (${res.channel})`,
        'sage',
      )
      void qc.invalidateQueries({ queryKey: ['my-account-push', account?.id] })
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  if (!open || !account || typeof document === 'undefined') return null

  const activeMeta = PUSH_CHANNELS.find((c) => c.value === channel) ?? PUSH_CHANNELS[0]
  const currentServerCh = (pushQuery.data?.channel as PushChannel | undefined) ?? 'none'
  const tokenConfigured = Boolean(pushQuery.data?.token_configured) && currentServerCh === channel
  const topicConfigured = Boolean(pushQuery.data?.topic_configured) && currentServerCh === 'pushplus'

  return createPortal(
    <div
      className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label="账号独立推送设置"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose()
      }}
    >
      <div
        ref={panelRef}
        style={{ backgroundColor: 'var(--color-modal-surface)' }}
        className="motion-modal-panel relative flex max-h-[calc(100dvh-48px)] w-full max-w-lg flex-col overflow-hidden rounded-[24px] border border-line-strong text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
      >
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-line px-5 py-4 sm:px-6">
          <div className="min-w-0">
            <MonoLabel className="text-ink-faint">INDEPENDENT PUSH</MonoLabel>
            <h3 className="mt-1 truncate text-base font-semibold text-ink sm:text-lg">
              独立推送 · {account.nickname || account.external_ref}
            </h3>
            <p className="mt-0.5 truncate font-mono text-[11px] text-ink-muted">
              {account.external_ref}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex size-9 shrink-0 items-center justify-center rounded-full border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
            aria-label="关闭"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-6">
          {pushQuery.isLoading ? (
            <div className="space-y-3">
              <div className="skeleton-block h-10" />
              <div className="skeleton-block h-20" />
            </div>
          ) : pushQuery.isError ? (
            <div className="flex items-start gap-2.5 rounded-2xl border border-amber/30 bg-amber-soft p-3.5 text-xs text-amber">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <div className="min-w-0 flex-1">
                <div className="font-medium">暂时无法读取容器推送配置</div>
                <p className="mt-1 leading-relaxed">{extractApiError(pushQuery.error)}</p>
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-4">
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/60 px-3.5 py-2.5 text-xs">
                <span className="inline-flex items-center gap-1.5 text-ink-muted">
                  <Bell className="size-3.5" />
                  当前状态
                </span>
                {currentServerCh === 'none' ? (
                  <Badge tone="neutral">未开启</Badge>
                ) : (
                  <Badge tone="sage" dot>
                    <CheckCircle2 className="size-3" />
                    已开启 · {PUSH_CHANNELS.find((c) => c.value === currentServerCh)?.label ?? currentServerCh}
                  </Badge>
                )}
              </div>

              <div>
                <MonoLabel className="mb-2 block text-[10px]">PUSH CHANNEL</MonoLabel>
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {PUSH_CHANNELS.map((opt) => {
                    const active = channel === opt.value
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setChannel(opt.value)}
                        className={cn(
                          'rounded-2xl border px-3 py-2 text-xs font-medium transition-colors cursor-pointer',
                          active
                            ? 'border-pill bg-pill text-white dark:text-[#141416]'
                            : 'border-line bg-surface text-ink-muted hover:text-ink',
                        )}
                      >
                        {opt.label}
                      </button>
                    )
                  })}
                </div>
              </div>

              {channel !== 'none' && (
                <div className="flex flex-col gap-3 rounded-2xl border border-line bg-bg/50 p-4">
                  <div>
                    <div className="mb-1.5 flex items-center justify-between gap-2">
                      <label className="text-xs font-medium text-ink">{activeMeta.tokenLabel}</label>
                      {tokenConfigured && (
                        <span className="font-mono text-[10px] text-sage">已配置（留空保持原值）</span>
                      )}
                    </div>
                    <div className="relative">
                      <Input
                        type={showToken ? 'text' : 'password'}
                        autoComplete="new-password"
                        value={token}
                        onChange={(e) => setToken(e.target.value)}
                        placeholder={
                          tokenConfigured
                            ? '已加密保存，留空则保持原凭证'
                            : activeMeta.placeholder
                        }
                        className="pr-10 font-mono text-xs"
                      />
                      <button
                        type="button"
                        onClick={() => setShowToken((v) => !v)}
                        className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink cursor-pointer"
                        aria-label={showToken ? '隐藏凭证' : '显示凭证'}
                      >
                        {showToken ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                      </button>
                    </div>
                  </div>

                  {channel === 'pushplus' && (
                    <div>
                      <div className="mb-1.5 flex items-center justify-between gap-2">
                        <label className="text-xs font-medium text-ink">群组编码 Topic（可选）</label>
                        {topicConfigured && (
                          <span className="font-mono text-[10px] text-sage">已配置（留空保持）</span>
                        )}
                      </div>
                      <Input
                        value={topic}
                        onChange={(e) => setTopic(e.target.value)}
                        placeholder="留空为一对一推送，填群组编码可群发"
                        className="font-mono text-xs"
                      />
                    </div>
                  )}

                  <p className="text-[11px] leading-relaxed text-ink-faint">
                    推送凭证直接交由应用宝容器加密保存，TaskDeck 仅转发配置、不存储明文密钥。
                  </p>
                </div>
              )}
            </div>
          )}
        </div>

        <div
          style={{ backgroundColor: 'var(--color-modal-footer)' }}
          className="flex shrink-0 items-center justify-end gap-2 border-t border-line px-5 py-3.5 sm:px-6"
        >
          <PillButton size="sm" variant="secondary" onClick={onClose}>
            取消
          </PillButton>
          <PillButton
            size="sm"
            disabled={pushQuery.isLoading || pushQuery.isError || saveMutation.isPending}
            onClick={() => saveMutation.mutate()}
          >
            <Save className="size-3.5" />
            {saveMutation.isPending ? '保存中…' : '保存推送配置'}
          </PillButton>
        </div>
      </div>
    </div>,
    document.body,
  )
}
