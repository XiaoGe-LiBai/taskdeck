import { createPortal } from 'react-dom'
import type {
  YybQrStartResponse,
  YybQrStatusResponse,
} from '@/lib/api/types.gen'
import type { SseQrStatusEvent } from '@/lib/sseTypes'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircle2,
  QrCode,
  RefreshCw,
  WifiOff,
  X,
  XCircle,
} from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  cancelYybQr,
  getYybQrStatus,
  startYybQr,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { ApiError, parseApiError, unwrapOrThrow } from '@/lib/apiClient'
import { useEventSource } from '@/lib/sse'
import { useDialogA11y } from '@/lib/useDialogA11y'

export type YybScanChannel = 'pcmgr' | 'yyb' | 'gameassist'

export const YYB_CHANNEL_OPTIONS: { value: YybScanChannel; label: string }[] = [
  { value: 'pcmgr', label: 'PCMgr' },
  { value: 'yyb', label: 'YYB' },
  { value: 'gameassist', label: 'GameAssist' },
]

export function formatScanChannelLabel(ch?: string | null): string {
  const key = (ch || '').trim().toLowerCase()
  if (key === 'pcmgr') return 'PCMgr'
  if (key === 'yyb' || key === 'appstore') return 'YYB'
  if (key === 'gameassist') return 'GameAssist'
  return ch ? ch.toUpperCase() : 'PCMgr'
}

type QrStatus = YybQrStatusResponse['status']

const TERMINAL_QR_STATUSES = new Set<QrStatus>(['confirmed', 'expired', 'cancelled', 'failed'])

const QR_STATUS_META: Record<
  QrStatus,
  { label: string; tone: 'amber' | 'violet' | 'sage' | 'rose' | 'neutral'; hint: string }
> = {
  waiting: { label: 'WAITING SCAN', tone: 'amber', hint: '请使用手机微信扫码授权应用宝账号' },
  scanned: { label: 'SCANNED · CONFIRM', tone: 'violet', hint: '已扫码，请在手机端点击确认授权' },
  confirmed: { label: 'BOUND', tone: 'sage', hint: '应用宝账号绑定成功' },
  expired: { label: 'EXPIRED', tone: 'rose', hint: '二维码已过期，请点击重新生成' },
  cancelled: { label: 'CANCELLED', tone: 'neutral', hint: '已取消本次扫码绑定' },
  failed: { label: 'FAILED', tone: 'rose', hint: '扫码绑定失败，请查看提示或重试' },
}

export interface YybQrBindModalProps {
  open: boolean
  title?: string
  subtitle?: string
  projectId?: number | null
  endpointId?: number | null
  rebindAccountId?: number | null
  initialChannel?: YybScanChannel
  onClose: () => void
  onConfirmed?: (result: {
    bound_account_id?: number | null
    external_ref?: string | null
    nickname?: string | null
    scan_channel: YybScanChannel
  }) => void
}

export function YybQrBindModal({
  open,
  title,
  subtitle,
  projectId = null,
  endpointId = null,
  rebindAccountId = null,
  initialChannel = 'pcmgr',
  onClose,
  onConfirmed,
}: YybQrBindModalProps) {
  const qc = useQueryClient()
  const { push } = useToast()

  const [scanChannel, setScanChannel] = useState<YybScanChannel>(initialChannel)
  const [qrSession, setQrSession] = useState<YybQrStartResponse | null>(null)
  const [qrStatus, setQrStatus] = useState<QrStatus>('waiting')
  const [qrMeta, setQrMeta] = useState<{
    external_ref?: string | null
    nickname?: string | null
    bound_account_id?: number | null
    error_message?: string | null
    expires_at?: string
  }>({})
  const [qrStartError, setQrStartError] = useState<ApiError | null>(null)
  const [qrCacheBust, setQrCacheBust] = useState<number>(() => Date.now())
  const [qrCountdown, setQrCountdown] = useState(0)

  const openRef = useRef(false)
  const seqRef = useRef(0)
  const sessionIdRef = useRef<string | null>(null)
  const notifiedConfirmedRef = useRef<string | null>(null)

  const invalidateAll = useCallback(() => {
    qc.invalidateQueries({ queryKey: ['my-accounts'] })
    qc.invalidateQueries({ queryKey: ['activities'] })
    qc.invalidateQueries({ queryKey: ['me'] })
    qc.invalidateQueries({ queryKey: ['dashboard'], refetchType: 'inactive' })
  }, [qc])

  const isTerminal = TERMINAL_QR_STATUSES.has(qrStatus)

  const applySnapshot = useCallback(
    (payload: {
      session_id?: string
      status: QrStatus
      external_ref?: string | null
      nickname?: string | null
      bound_account_id?: number | null
      error_message?: string | null
      expires_at?: string
    }) => {
      if (!openRef.current) return
      if (payload.session_id && sessionIdRef.current && payload.session_id !== sessionIdRef.current) {
        return
      }
      setQrStatus(payload.status)
      setQrMeta((prev) => ({
        external_ref: payload.external_ref ?? prev.external_ref,
        nickname: payload.nickname ?? prev.nickname,
        bound_account_id: payload.bound_account_id ?? prev.bound_account_id,
        error_message: payload.error_message ?? prev.error_message,
        expires_at: payload.expires_at ?? prev.expires_at,
      }))
      if (payload.status === 'confirmed') {
        const sid = payload.session_id ?? sessionIdRef.current ?? '__confirmed__'
        if (notifiedConfirmedRef.current !== sid) {
          notifiedConfirmedRef.current = sid
          push(
            `${rebindAccountId ? '账号重登成功' : '应用宝账号绑定成功'}${payload.nickname ? `（${payload.nickname}）` : ''}`,
            'sage',
          )
          invalidateAll()
          onConfirmed?.({
            bound_account_id: payload.bound_account_id,
            external_ref: payload.external_ref,
            nickname: payload.nickname,
            scan_channel: scanChannel,
          })
        }
      }
    },
    [invalidateAll, onConfirmed, push, rebindAccountId, scanChannel],
  )

  const startMutation = useMutation({
    mutationFn: async ({ channel }: { channel: YybScanChannel; seq: number }) =>
      unwrapOrThrow(
        await startYybQr({
          body: {
            project_id: projectId ?? null,
            endpoint_id: endpointId ?? null,
            scan_channel: channel,
            rebind_account_id: rebindAccountId ?? null,
          },
        }),
      ),
    onMutate: () => {
      setQrStartError(null)
    },
    onSuccess: (session, variables) => {
      if (!openRef.current || variables.seq !== seqRef.current) return
      sessionIdRef.current = session.session_id
      notifiedConfirmedRef.current = null
      setQrSession(session)
      setQrStatus(session.status)
      setQrMeta({ expires_at: session.expires_at })
      setQrCacheBust(Date.now())
    },
    onError: (rawErr: unknown, variables) => {
      if (!openRef.current || variables.seq !== seqRef.current) return
      const err = parseApiError(rawErr, '创建应用宝扫码会话失败')
      setQrStartError(err)
      sessionIdRef.current = null
      setQrSession(null)
    },
  })

  const refreshStatusMutation = useMutation({
    mutationFn: async (sid: string) => unwrapOrThrow(await getYybQrStatus({ path: { sid } })),
    onSuccess: (res) => applySnapshot(res),
    onError: (err: Error) => push(err.message, 'amber'),
  })

  const cancelMutation = useMutation({
    mutationFn: async (sid: string) => unwrapOrThrow(await cancelYybQr({ path: { sid } })),
    onSuccess: (res) => {
      applySnapshot(res)
      push('已取消扫码', 'neutral')
    },
    onError: (err: Error) => push(err.message, 'rose'),
  })

  const startWithChannel = useCallback(
    (channel: YybScanChannel) => {
      seqRef.current += 1
      const seq = seqRef.current
      sessionIdRef.current = null
      notifiedConfirmedRef.current = null
      setQrSession(null)
      setQrStatus('waiting')
      setQrMeta({})
      setQrStartError(null)
      startMutation.mutate({ channel, seq })
    },
    [startMutation],
  )

  useEffect(() => {
    openRef.current = open
    if (!open) {
      seqRef.current += 1
      sessionIdRef.current = null
      notifiedConfirmedRef.current = null
      setQrSession(null)
      setQrStatus('waiting')
      setQrMeta({})
      setQrStartError(null)
      return
    }
    const ch = initialChannel || 'pcmgr'
    setScanChannel(ch)
    startWithChannel(ch)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, projectId, endpointId, rebindAccountId, initialChannel])

  const handleChannelChange = (next: YybScanChannel) => {
    if (next === scanChannel && (qrSession || startMutation.isPending)) return
    const prevSid = qrSession?.session_id
    if (prevSid && !TERMINAL_QR_STATUSES.has(qrStatus)) {
      cancelYybQr({ path: { sid: prevSid } }).catch(() => {})
    }
    setScanChannel(next)
    startWithChannel(next)
  }

  useEffect(() => {
    if (!open || !qrSession || isTerminal) {
      setQrCountdown(0)
      return
    }
    const updateCountdown = () => {
      const target = Date.parse(qrMeta.expires_at ?? qrSession.expires_at)
      const diff = Math.max(0, Math.ceil((target - Date.now()) / 1000))
      setQrCountdown(diff)
      if (diff === 0 && !TERMINAL_QR_STATUSES.has(qrStatus)) {
        setQrStatus('expired')
      }
    }
    updateCountdown()
    const timer = window.setInterval(updateCountdown, 1000)
    return () => window.clearInterval(timer)
  }, [open, qrSession, qrMeta.expires_at, qrStatus, isTerminal])

  const sseHandlers = useMemo(
    () => ({
      qr_status: (raw: unknown) => {
        applySnapshot(raw as SseQrStatusEvent)
      },
    }),
    [applySnapshot],
  )

  const sse = useEventSource({
    url: open && qrSession ? qrSession.events_url : null,
    enabled: open && Boolean(qrSession) && !isTerminal,
    handlers: sseHandlers,
    useTicket: true,
    maxRetries: 8,
  })

  useEffect(() => {
    if (!open || !qrSession || isTerminal || sse.state === 'open') return
    let cancelled = false
    const timer = window.setInterval(async () => {
      try {
        const res = unwrapOrThrow(await getYybQrStatus({ path: { sid: qrSession.session_id } }))
        if (!cancelled) applySnapshot(res)
      } catch {
        // Ignore transient poll errors
      }
    }, 3000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [open, qrSession, isTerminal, sse.state, applySnapshot])

  const dialogPanelRef = useRef<HTMLDivElement | null>(null)
  useDialogA11y(open, onClose, dialogPanelRef)

  if (!open || typeof document === 'undefined') return null

  const meta = QR_STATUS_META[qrStatus]

  const isForwarded = qrSession?.channel_forwarded === true
  const effectiveLabel = isForwarded
    ? formatScanChannelLabel(qrSession?.effective_channel || scanChannel)
    : '容器默认渠道'

  return createPortal(
    <div
      className="motion-modal-backdrop fixed inset-0 z-[9999] flex items-center justify-center overflow-hidden bg-[#121214]/45 p-4 backdrop-blur-[8px] sm:p-6"
      role="dialog"
      aria-modal="true"
    >
      <div
        ref={dialogPanelRef}
        style={{ backgroundColor: 'var(--color-modal-surface)' }}
        className="motion-modal-panel relative flex max-h-[calc(100dvh-48px)] w-full max-w-md flex-col overflow-y-auto rounded-[24px] border border-line-strong p-6 text-ink shadow-[0_24px_64px_-16px_rgba(24,24,27,0.28),0_4px_16px_-4px_rgba(24,24,27,0.10)]"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <MonoLabel className="text-ink-faint">
              {rebindAccountId ? 'YYB REBIND · IN PLACE' : 'YYB QR BIND'}
            </MonoLabel>
            <h3 className="mt-1 text-lg font-semibold tracking-tight text-ink">
              {title || (rebindAccountId ? '重登应用宝账号' : '绑定应用宝账号')}
            </h3>
            {subtitle && <p className="mt-1 text-xs text-ink-muted">{subtitle}</p>}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex size-9 items-center justify-center rounded-full border border-line bg-surface text-ink-muted hover:text-ink cursor-pointer"
            aria-label="关闭"
          >
            <X className="size-4" />
          </button>
        </div>

        <div className="mt-4">
          <div className="mb-1.5 flex items-center justify-between gap-2">
            <MonoLabel className="text-[10px]">SCAN CHANNEL</MonoLabel>
            <span
              className={`font-mono text-[10px] ${
                qrSession && !isForwarded ? 'text-amber' : 'text-ink-muted'
              }`}
            >
              {qrSession
                ? isForwarded
                  ? `实际生效：${effectiveLabel} (${qrSession.channel_mode})`
                  : '使用容器默认渠道'
                : `请求渠道：${formatScanChannelLabel(scanChannel)}`}
            </span>
          </div>
          <SegmentedControl
            value={scanChannel}
            onChange={handleChannelChange}
            options={YYB_CHANNEL_OPTIONS}
            className="w-full"
          />
          {qrSession?.channel_message && (
            <p
              className={`mt-1.5 text-[11px] ${
                isForwarded ? 'text-ink-faint' : 'text-amber'
              }`}
            >
              {qrSession.channel_message}
            </p>
          )}
        </div>

        <div className="mt-5 flex flex-col items-center rounded-[22px] border border-line bg-bg/65 p-5">
          {startMutation.isPending ? (
            <div className="flex size-52 flex-col items-center justify-center gap-3 rounded-2xl border border-line bg-white">
              <RefreshCw className="size-6 animate-spin text-ink-muted" />
              <span className="text-xs text-ink-muted">正在生成二维码…</span>
            </div>
          ) : qrStartError ? (
            <div className="flex min-h-52 w-full flex-col items-center justify-center gap-2 rounded-2xl border border-rose/25 bg-rose-soft/60 px-4 py-6 text-center">
              <WifiOff className="size-6 text-rose" />
              <div className="text-sm font-semibold text-ink">暂无法发起扫码</div>
              <p className="text-xs leading-relaxed text-ink-muted">{qrStartError.message}</p>
              <PillButton
                size="sm"
                className="mt-2"
                onClick={() => startWithChannel(scanChannel)}
              >
                <RefreshCw className="size-3.5" />
                重新尝试
              </PillButton>
            </div>
          ) : qrStatus === 'confirmed' ? (
            <div className="flex min-h-52 w-full flex-col items-center justify-center gap-2 rounded-2xl border border-sage/25 bg-sage-soft/60 px-4 py-6 text-center">
              <CheckCircle2 className="size-10 text-sage" />
              <div className="text-sm font-semibold text-ink">
                {rebindAccountId ? '账号重登成功' : '绑定成功'}
              </div>
              <p className="font-mono text-xs text-ink-muted">
                {qrMeta.nickname || ''} {qrMeta.external_ref ? `(${qrMeta.external_ref})` : ''}
              </p>
              <Badge tone="violet" className="mt-1">
                渠道：{effectiveLabel}
              </Badge>
            </div>
          ) : qrStatus === 'failed' || qrStatus === 'expired' || qrStatus === 'cancelled' ? (
            <div className="flex min-h-52 w-full flex-col items-center justify-center gap-2 rounded-2xl border border-line bg-white px-4 py-6 text-center">
              <XCircle className="size-8 text-rose" />
              <div className="text-sm font-semibold text-ink">{meta.label}</div>
              <p className="text-xs text-ink-muted">{qrMeta.error_message || meta.hint}</p>
              <PillButton
                size="sm"
                className="mt-2"
                onClick={() => startWithChannel(scanChannel)}
              >
                <QrCode className="size-3.5" />
                重新生成
              </PillButton>
            </div>
          ) : qrSession ? (
            <>
              <div className="overflow-hidden rounded-2xl border border-line bg-white p-2 shadow-sm">
                <img
                  src={`${qrSession.qr_image_url}?t=${qrCacheBust}`}
                  alt="应用宝扫码二维码"
                  className="size-48 object-contain"
                />
              </div>
              <div className="mt-3 flex flex-wrap items-center justify-center gap-2">
                <Badge tone={meta.tone} dot>
                  {meta.label}
                </Badge>
                {qrCountdown > 0 && (
                  <Badge tone="neutral" className="font-mono tabular-nums">
                    {qrCountdown}s
                  </Badge>
                )}
              </div>
              <p className="mt-2 text-center text-xs text-ink-muted">{meta.hint}</p>
            </>
          ) : null}
        </div>

        <div className="mt-4 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {qrSession && !isTerminal && (
              <>
                <PillButton
                  size="sm"
                  variant="secondary"
                  disabled={refreshStatusMutation.isPending}
                  onClick={() => refreshStatusMutation.mutate(qrSession.session_id)}
                >
                  <RefreshCw className="size-3.5" />
                  检查状态
                </PillButton>
                <PillButton
                  size="sm"
                  variant="ghost"
                  disabled={cancelMutation.isPending}
                  onClick={() => cancelMutation.mutate(qrSession.session_id)}
                >
                  取消
                </PillButton>
              </>
            )}
          </div>
          <PillButton size="sm" variant={qrStatus === 'confirmed' ? 'primary' : 'secondary'} onClick={onClose}>
            {qrStatus === 'confirmed' ? '完成' : '关闭'}
          </PillButton>
        </div>
      </div>
    </div>,
    document.body,
  )
}
