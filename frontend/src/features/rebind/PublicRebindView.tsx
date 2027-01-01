import { useQuery } from '@tanstack/react-query'
import { useParams } from '@tanstack/react-router'
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Loader2,
  QrCode,
  RefreshCw,
  ShieldCheck,
  Smartphone,
} from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  getPublicRebindInfo,
  getPublicRebindQrStatus,
  startPublicRebindQr,
} from '@/lib/api/sdk.gen'
import type { PublicRebindStartResponse } from '@/lib/api/types.gen'
import { Badge } from '@/components/ui/Badge'
import { Card } from '@/components/ui/Card'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { unwrapOrThrow } from '@/lib/apiClient'
import { cn } from '@/lib/utils'

type ScanChannel = 'pcmgr' | 'yyb' | 'gameassist'

const CHANNEL_OPTIONS: { value: ScanChannel; label: string; hint: string }[] = [
  { value: 'pcmgr', label: 'PCMgr', hint: '推荐 · 电脑管家渠道' },
  { value: 'yyb', label: '应用宝', hint: '应用宝官方渠道' },
  { value: 'gameassist', label: '手游助手', hint: '腾讯手游助手渠道' },
]

function normalizeChannel(raw?: string | null): ScanChannel {
  const k = (raw || '').trim().toLowerCase()
  if (k === 'yyb' || k === 'appstore') return 'yyb'
  if (k === 'gameassist') return 'gameassist'
  return 'pcmgr'
}

export function PublicRebindView() {
  const params = useParams({ strict: false }) as { token?: string }
  const token = (params.token || '').trim()

  const [channel, setChannel] = useState<ScanChannel>('pcmgr')
  const [channelInited, setChannelInited] = useState(false)
  const [qrSession, setQrSession] = useState<PublicRebindStartResponse | null>(null)
  const [qrStatus, setQrStatus] = useState<
    'idle' | 'starting' | 'waiting' | 'scanned' | 'confirmed' | 'expired' | 'failed'
  >('idle')
  const [errorMsg, setErrorMsg] = useState('')
  const [remainingSec, setRemainingSec] = useState<number>(0)
  const [confirmedNickname, setConfirmedNickname] = useState<string | null>(null)
  const startSeqRef = useRef(0)

  const infoQuery = useQuery({
    queryKey: ['public-rebind-info', token],
    queryFn: async () => unwrapOrThrow(await getPublicRebindInfo({ path: { token } })),
    enabled: Boolean(token),
    retry: false,
    staleTime: 10_000,
  })

  const info = infoQuery.data

  const startQr = useCallback(
    async (targetChannel: ScanChannel) => {
      if (!token) return
      const seq = ++startSeqRef.current
      setQrStatus('starting')
      setErrorMsg('')
      setQrSession(null)
      try {
        const res = unwrapOrThrow(
          await startPublicRebindQr({
            path: { token },
            body: { scan_channel: targetChannel },
          }),
        )
        if (seq !== startSeqRef.current) return
        setQrSession(res)
        setQrStatus('waiting')
        setRemainingSec(res.expires_in_seconds || 180)
      } catch (err) {
        if (seq !== startSeqRef.current) return
        setQrStatus('failed')
        setErrorMsg(err instanceof Error ? err.message : '生成二维码失败，请稍后重试')
      }
    },
    [token],
  )

  useEffect(() => {
    if (!info || info.status !== 'active' || channelInited) return
    const initial = normalizeChannel(info.login_channel)
    setChannel(initial)
    setChannelInited(true)
    void startQr(initial)
  }, [info, channelInited, startQr])

  // Countdown timer for QR code
  useEffect(() => {
    if (!qrSession || (qrStatus !== 'waiting' && qrStatus !== 'scanned')) return
    const timer = window.setInterval(() => {
      setRemainingSec((prev) => {
        if (prev <= 1) {
          setQrStatus('expired')
          return 0
        }
        return prev - 1
      })
    }, 1000)
    return () => window.clearInterval(timer)
  }, [qrSession, qrStatus])

  // Poll QR status every 2 seconds while waiting or scanned
  useEffect(() => {
    if (!token || !qrSession?.session_id) return
    if (qrStatus !== 'waiting' && qrStatus !== 'scanned') return

    let cancelled = false
    const poll = async () => {
      try {
        const res = unwrapOrThrow(
          await getPublicRebindQrStatus({
            path: { token, session_id: qrSession.session_id },
          }),
        )
        if (cancelled) return
        if (res.status === 'confirmed') {
          setQrStatus('confirmed')
          setConfirmedNickname(res.nickname || info?.nickname || null)
        } else if (res.status === 'scanned') {
          setQrStatus('scanned')
        } else if (res.status === 'expired' || res.status === 'cancelled') {
          setQrStatus('expired')
        } else if (res.status === 'failed') {
          setQrStatus('failed')
          setErrorMsg(res.error_message || '扫码确认失败，请重新生成二维码')
        }
      } catch (err) {
        if (cancelled) return
        const msg = err instanceof Error ? err.message : ''
        if (msg.includes('过期') || msg.includes('失效') || msg.includes('已使用')) {
          setQrStatus('expired')
          setErrorMsg(msg)
        }
      }
    }

    const timer = window.setInterval(() => {
      void poll()
    }, 2000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [token, qrSession?.session_id, qrStatus, info?.nickname])

  const handleChannelChange = (next: ScanChannel) => {
    if (next === channel && (qrStatus === 'waiting' || qrStatus === 'starting')) return
    setChannel(next)
    void startQr(next)
  }

  return (
    <div className="flex min-h-dvh flex-col items-center justify-center bg-bg px-4 py-8 text-ink">
      <div className="w-full max-w-[420px]">
        <div className="mb-5 text-center">
          <div className="inline-flex items-center gap-2 rounded-full border border-line bg-surface px-3.5 py-1.5 text-xs font-medium text-ink shadow-sm">
            <ShieldCheck className="size-3.5 text-sage" />
            <span>{info?.site_name || '托管鸭 · TaskDeck'}</span>
          </div>
          <h1 className="mt-3 text-xl font-semibold tracking-tight text-ink">
            应用宝账号自助扫码更新
          </h1>
          <p className="mt-1 text-xs text-ink-muted">
            免登录中转更新 · 仅用于刷新托管登录态，不暴露后台地址
          </p>
        </div>

        <Card className="p-5 sm:p-6">
          {infoQuery.isLoading ? (
            <div className="flex flex-col items-center justify-center py-12 text-ink-muted">
              <Loader2 className="size-6 animate-spin" />
              <span className="mt-3 text-xs">正在校验更新链接…</span>
            </div>
          ) : infoQuery.isError || !info ? (
            <div className="py-8 text-center">
              <div className="mx-auto flex size-12 items-center justify-center rounded-2xl bg-rose-soft text-rose">
                <AlertTriangle className="size-5" />
              </div>
              <MonoLabel className="mt-4 block text-rose">INVALID LINK</MonoLabel>
              <div className="mt-1.5 text-base font-semibold text-ink">更新链接无效或已失效</div>
              <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
                {(infoQuery.error as Error)?.message || '请确认链接完整，或联系账号持有人重新生成。'}
              </p>
            </div>
          ) : info.status !== 'active' ? (
            <div className="py-8 text-center">
              <div
                className={cn(
                  'mx-auto flex size-12 items-center justify-center rounded-2xl',
                  info.status === 'used'
                    ? 'bg-sage-soft text-sage'
                    : 'bg-amber-soft text-amber',
                )}
              >
                {info.status === 'used' ? (
                  <CheckCircle2 className="size-6" />
                ) : (
                  <Clock className="size-5" />
                )}
              </div>
              <MonoLabel
                className={cn(
                  'mt-4 block',
                  info.status === 'used' ? 'text-sage' : 'text-amber',
                )}
              >
                {info.status === 'used'
                  ? 'COMPLETED'
                  : info.status === 'revoked'
                    ? 'REPLACED'
                    : 'EXPIRED'}
              </MonoLabel>
              <div className="mt-1.5 text-base font-semibold text-ink">
                {info.status === 'used'
                  ? '该更新链接已完成扫码'
                  : info.status === 'revoked'
                    ? '该更新链接已被新链接替代'
                    : '该更新链接已过期'}
              </div>
              <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
                {info.status === 'used'
                  ? `账号「${info.nickname}」的登录态已更新完成，可直接关闭本页面。`
                  : '出于安全考虑，每个更新链接仅 30 分钟内单次有效，请联系账号持有人重新生成。'}
              </p>
            </div>
          ) : qrStatus === 'confirmed' ? (
            <div className="py-8 text-center">
              <div className="mx-auto flex size-14 items-center justify-center rounded-2xl bg-sage-soft text-sage">
                <CheckCircle2 className="size-7" />
              </div>
              <MonoLabel className="mt-4 block text-sage">UPDATE SUCCESS</MonoLabel>
              <div className="mt-1.5 text-lg font-semibold text-ink">账号登录态已更新</div>
              <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
                「{confirmedNickname || info.nickname}」已刷新在线，本链接已自动失效，可关闭本页面。
              </p>
            </div>
          ) : (
            <div className="flex flex-col gap-4">
              {/* Target account badge */}
              <div className="flex items-center justify-between gap-3 rounded-2xl border border-line bg-bg/70 px-3.5 py-2.5">
                <div className="flex min-w-0 items-center gap-2.5">
                  <span className="flex size-9 shrink-0 items-center justify-center rounded-xl border border-line bg-surface text-ink">
                    <Smartphone className="size-4" />
                  </span>
                  <div className="min-w-0">
                    <div className="truncate text-sm font-semibold text-ink">{info.nickname}</div>
                    <div className="truncate font-mono text-[11px] text-ink-muted">
                      {info.masked_ref}
                    </div>
                  </div>
                </div>
                <Badge tone="sage" dot>
                  待更新
                </Badge>
              </div>

              {/* Channel selector */}
              <div>
                <div className="mb-1.5 flex items-center justify-between text-[11px] text-ink-muted">
                  <span>扫码登录渠道</span>
                  <span>{CHANNEL_OPTIONS.find((c) => c.value === channel)?.hint}</span>
                </div>
                <div className="grid grid-cols-3 gap-1.5 rounded-2xl border border-line bg-bg/70 p-1">
                  {CHANNEL_OPTIONS.map((opt) => {
                    const active = opt.value === channel
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => handleChannelChange(opt.value)}
                        className={cn(
                          'rounded-xl px-2 py-1.5 text-xs font-medium transition-colors cursor-pointer',
                          active
                            ? 'bg-pill text-white dark:text-[#141416] shadow-sm'
                            : 'text-ink-muted hover:text-ink',
                        )}
                      >
                        {opt.label}
                      </button>
                    )
                  })}
                </div>
              </div>

              {/* QR Display box */}
              <div className="flex flex-col items-center justify-center rounded-2xl border border-line bg-surface-soft p-5">
                {qrStatus === 'starting' ? (
                  <div className="flex size-52 flex-col items-center justify-center text-ink-muted">
                    <Loader2 className="size-7 animate-spin" />
                    <span className="mt-3 text-xs">正在获取二维码…</span>
                  </div>
                ) : qrStatus === 'failed' ? (
                  <div className="flex size-52 flex-col items-center justify-center text-center">
                    <AlertTriangle className="size-7 text-rose" />
                    <p className="mt-2.5 px-2 text-xs text-rose">
                      {errorMsg || '二维码获取失败'}
                    </p>
                    <PillButton
                      size="sm"
                      variant="secondary"
                      className="mt-3"
                      onClick={() => void startQr(channel)}
                    >
                      <RefreshCw className="size-3.5" />
                      重试
                    </PillButton>
                  </div>
                ) : qrStatus === 'expired' ? (
                  <div className="flex size-52 flex-col items-center justify-center text-center">
                    <QrCode className="size-8 text-ink-faint" />
                    <p className="mt-2.5 text-xs text-ink-muted">
                      {errorMsg || '二维码已过期，请刷新重新扫码'}
                    </p>
                    <PillButton
                      size="sm"
                      className="mt-3"
                      onClick={() => void startQr(channel)}
                    >
                      <RefreshCw className="size-3.5" />
                      刷新二维码
                    </PillButton>
                  </div>
                ) : qrSession ? (
                  <>
                    <div className="relative overflow-hidden rounded-2xl border border-line bg-white p-2.5 shadow-sm">
                      <img
                        src={qrSession.qr_image_url}
                        alt="微信扫码更新二维码"
                        className="size-48 object-contain"
                      />
                      {qrStatus === 'scanned' && (
                        <div className="absolute inset-0 flex flex-col items-center justify-center bg-white/90 text-center">
                          <CheckCircle2 className="size-8 text-sage" />
                          <span className="mt-2 text-xs font-semibold text-ink">
                            已扫码，请在微信确认
                          </span>
                        </div>
                      )}
                    </div>
                    <div className="mt-3 flex items-center gap-2 text-xs text-ink-muted">
                      {qrStatus === 'scanned' ? (
                        <Badge tone="sage" dot>
                          请在手机微信点击确认登录
                        </Badge>
                      ) : (
                        <>
                          <span>请使用微信扫一扫</span>
                          <span className="font-mono text-[11px] text-ink-faint">
                            · {remainingSec}s
                          </span>
                        </>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => void startQr(channel)}
                      className="mt-2 inline-flex items-center gap-1 text-[11px] text-ink-muted hover:text-ink cursor-pointer"
                    >
                      <RefreshCw className="size-3" />
                      刷新二维码
                    </button>
                  </>
                ) : null}
              </div>

              <div className="text-center text-[11px] leading-relaxed text-ink-faint">
                扫码成功后会自动刷新当前账号的登录态，本链接仅单次有效。
              </div>
            </div>
          )}
        </Card>
      </div>
    </div>
  )
}
