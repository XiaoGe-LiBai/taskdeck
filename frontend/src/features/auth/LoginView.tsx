import type { TokenResponse } from '@/lib/api/types.gen'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  Activity,
  AlertCircle,
  ArrowRight,
  Clock,
  Eye,
  EyeOff,
  HelpCircle,
  KeyRound,
  Mail,
  Monitor,
  Moon,
  Send,
  ShieldCheck,
  Sparkles,
  Sun,
  UserPlus,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  authLogin,
  authPublicConfig,
  authRegister,
  authResetPassword,
  authSendEmailCode,
  getSiteInfo,
} from '@/lib/api/sdk.gen'
import { BlurText } from '@/components/animations/BlurText'
import { CodeSlots } from '@/components/animations/CodeSlots'
import { useToast } from '@/components/Toast'
import { Card } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { ApiError, parseApiError, unwrapOrThrow } from '@/lib/apiClient'
import { setStoredToken } from '@/lib/auth'
import { useTheme } from '@/lib/theme'

type AuthMode = 'login' | 'register' | 'reset'

const ADMISSION_ERROR_CODES = new Set([
  'AUTH_ADMISSION_REQUIRED',
  'AUTH_INVITE_INVALID',
  'AUTH_INVITE_DISABLED',
  'AUTH_INVITE_EXPIRED',
  'AUTH_INVITE_EXHAUSTED',
  'WHITELIST_ALREADY_USED',
  'AUTH_EMAIL_EXISTS',
  'EMAIL_DOMAIN_NOT_ALLOWED',
])

export function LoginView({ onSuccess }: { onSuccess: (res: TokenResponse) => void }) {
  const { push } = useToast()
  const { preference, cycleTheme } = useTheme()
  const themeLabel =
    preference === 'light'
      ? '亮色模式（点击切换暗色）'
      : preference === 'dark'
        ? '暗色模式（点击切换跟随系统）'
        : '跟随系统（点击切换亮色）'
  const [mode, setMode] = useState<AuthMode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [verificationCode, setVerificationCode] = useState('')
  const [otpErrorSignal, setOtpErrorSignal] = useState(0)
  const [nickname, setNickname] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirmPassword, setShowConfirmPassword] = useState(false)
  const [showForgotHint, setShowForgotHint] = useState(false)
  const [formError, setFormError] = useState<ApiError | null>(null)
  const [lockoutSeconds, setLockoutSeconds] = useState(0)
  const [otpCountdown, setOtpCountdown] = useState(0)
  const [devOtpHint, setDevOtpHint] = useState<string | null>(null)

  const siteQuery = useQuery({
    queryKey: ['site-info'],
    queryFn: async () => unwrapOrThrow(await getSiteInfo()),
    staleTime: 60_000,
  })

  const publicConfigQuery = useQuery({
    queryKey: ['auth-public-config'],
    queryFn: async () => unwrapOrThrow(await authPublicConfig()),
    staleTime: 30_000,
  })

  const inviteRequired = publicConfigQuery.data?.invite_code_required ?? false
  const smtpConfigured = publicConfigQuery.data?.smtp_configured ?? false
  const passwordMinLen = publicConfigQuery.data?.password_min_length ?? 8
  const registerBonusEnabled = publicConfigQuery.data?.register_bonus_enabled ?? false
  const registerBonusPoints = publicConfigQuery.data?.register_bonus_points ?? 0

  useEffect(() => {
    if (lockoutSeconds <= 0) return
    const timer = window.setInterval(() => {
      setLockoutSeconds((prev) => (prev > 1 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [lockoutSeconds])

  useEffect(() => {
    if (otpCountdown <= 0) return
    const timer = window.setInterval(() => {
      setOtpCountdown((prev) => (prev > 1 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [otpCountdown])

  const handleSuccess = (res: TokenResponse, welcomeText: string) => {
    setStoredToken(res.access_token)
    setFormError(null)
    setLockoutSeconds(0)
    setDevOtpHint(null)
    push(welcomeText, 'sage')
    onSuccess(res)
  }

  const handleAuthError = (rawErr: unknown) => {
    const err = parseApiError(rawErr, '操作失败，请检查输入信息')
    setFormError(err)
    if (
      err.code === 'OTP_INVALID' ||
      err.code === 'OTP_EXPIRED' ||
      err.code === 'EMAIL_CODE_INVALID' ||
      err.code === 'EMAIL_CODE_EXPIRED'
    ) {
      setOtpErrorSignal((n) => n + 1)
    }
    if (err.status === 429) {
      const matched = err.message.match(/(\d+)\s*秒/)
      const seconds = err.retryAfter ?? (matched ? Number(matched[1]) : 60)
      if (err.code === 'OTP_RATE_LIMITED' && seconds > 0) {
        setOtpCountdown(seconds)
      } else if (seconds > 0) {
        setLockoutSeconds(seconds)
      }
    }
  }

  const loginMutation = useMutation({
    mutationFn: async (): Promise<TokenResponse> =>
      unwrapOrThrow(
        await authLogin({
          body: { email: email.trim(), password },
        }),
      ),
    onMutate: () => setFormError(null),
    onSuccess: (res) => {
      const displayName = res.user.nickname || res.user.email
      handleSuccess(res, `欢迎回来，${displayName}`)
    },
    onError: handleAuthError,
  })

  const sendOtpMutation = useMutation({
    mutationFn: async (purpose: 'register' | 'reset_password') =>
      unwrapOrThrow(
        await authSendEmailCode({
          body: {
            email: email.trim(),
            purpose,
            invite_code: purpose === 'register' ? inviteCode.trim() || null : null,
          },
        }),
      ),
    onMutate: () => {
      setFormError(null)
      setDevOtpHint(null)
    },
    onSuccess: (res) => {
      setOtpCountdown(res.cooldown_seconds || 60)
      if (res.delivery_mode === 'dev_fallback' && res.dev_code) {
        setDevOtpHint(res.dev_code)
        push('当前未配置 SMTP，已返回开发测试验证码', 'amber')
      } else {
        push(res.message || '验证码已发送至邮箱', 'sage')
      }
    },
    onError: handleAuthError,
  })

  const resetPasswordMutation = useMutation({
    mutationFn: async () =>
      unwrapOrThrow(
        await authResetPassword({
          body: {
            email: email.trim(),
            verification_code: verificationCode.trim(),
            new_password: password,
          },
        }),
      ),
    onMutate: () => setFormError(null),
    onSuccess: (res) => {
      push(res.message || '密码已重置，请使用新密码登录', 'sage')
      setPassword('')
      setConfirmPassword('')
      setVerificationCode('')
      setDevOtpHint(null)
      setMode('login')
    },
    onError: handleAuthError,
  })

  const registerMutation = useMutation({
    mutationFn: async (): Promise<TokenResponse> =>
      unwrapOrThrow(
        await authRegister({
          body: {
            email: email.trim(),
            password,
            verification_code: verificationCode.trim(),
            nickname: nickname.trim() || undefined,
            invite_code: inviteCode.trim() || null,
          },
        }),
      ),
    onMutate: () => setFormError(null),
    onSuccess: (res) => {
      const displayName = res.user.nickname || res.user.email
      handleSuccess(res, `注册成功，欢迎加入 ${displayName}`)
    },
    onError: handleAuthError,
  })

  const switchMode = (next: AuthMode) => {
    setMode(next)
    setFormError(null)
    setShowForgotHint(false)
    setDevOtpHint(null)
  }

  const handleSendOtp = (purpose: 'register' | 'reset_password' = 'register') => {
    const cleanEmail = email.trim()
    if (!cleanEmail || !cleanEmail.includes('@')) {
      setFormError(new ApiError('请先输入有效的邮箱地址', { status: 400, code: 'INVALID_EMAIL' }))
      return
    }
    if (otpCountdown > 0 || sendOtpMutation.isPending) return
    sendOtpMutation.mutate(purpose)
  }

  const handleResetSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (resetPasswordMutation.isPending) return
    if (password.length < passwordMinLen) {
      setFormError(
        new ApiError(`新密码至少需要 ${passwordMinLen} 位`, {
          status: 400,
          code: 'PASSWORD_TOO_SHORT',
        }),
      )
      return
    }
    if (password !== confirmPassword) {
      setFormError(new ApiError('两次输入的密码不一致', { status: 400, code: 'PASSWORD_MISMATCH' }))
      return
    }
    if (!/^\d{6}$/.test(verificationCode.trim())) {
      setFormError(new ApiError('请输入 6 位数字邮箱验证码', { status: 400, code: 'OTP_INVALID' }))
      setOtpErrorSignal((n) => n + 1)
      return
    }
    resetPasswordMutation.mutate()
  }

  const handleRegisterSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    if (registerMutation.isPending) return
    if (password.length < passwordMinLen) {
      setFormError(
        new ApiError(`密码至少需要 ${passwordMinLen} 位`, {
          status: 400,
          code: 'PASSWORD_TOO_SHORT',
        }),
      )
      return
    }
    if (password !== confirmPassword) {
      setFormError(new ApiError('两次输入的密码不一致', { status: 400, code: 'PASSWORD_MISMATCH' }))
      return
    }
    if (!/^\d{6}$/.test(verificationCode.trim())) {
      setFormError(new ApiError('请输入 6 位数字邮箱验证码', { status: 400, code: 'OTP_INVALID' }))
      setOtpErrorSignal((n) => n + 1)
      return
    }
    if (inviteRequired && !inviteCode.trim()) {
      setFormError(
        new ApiError('当前站点开启了邀请码准入，请填写邀请码', {
          status: 400,
          code: 'AUTH_ADMISSION_REQUIRED',
        }),
      )
      return
    }
    registerMutation.mutate()
  }

  const isAdmissionError = Boolean(formError && ADMISSION_ERROR_CODES.has(formError.code))
  const isRateLimited =
    mode === 'login' &&
    (lockoutSeconds > 0 ||
      formError?.status === 429 ||
      formError?.code === 'AUTH_RATE_LIMITED')

  return (
    <div className="relative flex min-h-dvh flex-col items-center justify-center px-4 py-10">
      <div className="ambient-aura-layer" aria-hidden="true">
        <span className="ambient-orb ambient-orb--1" />
        <span className="ambient-orb ambient-orb--2" />
        <span className="ambient-orb ambient-orb--3" />
      </div>

      <button
        type="button"
        onClick={cycleTheme}
        className="fixed right-4 top-4 z-20 flex size-9 items-center justify-center rounded-full border border-line bg-surface-soft text-ink-muted shadow-[var(--shadow-soft)] backdrop-blur-md transition-colors hover:bg-surface hover:text-ink active:scale-95 cursor-pointer sm:right-6 sm:top-6"
        title={themeLabel}
        aria-label={themeLabel}
      >
        <span key={preference} className="theme-icon-pop inline-flex items-center justify-center">
          {preference === 'light' ? (
            <Sun className="size-4" />
          ) : preference === 'dark' ? (
            <Moon className="size-4" />
          ) : (
            <Monitor className="size-4" />
          )}
        </span>
      </button>

      <div className="group mb-6 flex items-center gap-2.5">
        <span className="brand-logo-mark pill-primary flex size-9 items-center justify-center rounded-2xl">
          <Activity className="size-4.5" />
        </span>
        <div>
          <div className="min-h-[20px] text-sm font-semibold tracking-tight text-ink">
            <BlurText
              text={siteQuery.data?.site_name ?? '托管鸭'}
              delay={24}
              stepDuration={0.32}
              blur={5}
              distance={8}
              trigger="load"
            />
          </div>
          <MonoLabel className="text-[10px]">
            TASKDECK V2 · {siteQuery.data?.arch ?? 'AMD64'}
          </MonoLabel>
        </div>
      </div>

      <Card className="motion-card-enter w-full max-w-[440px] p-7 sm:p-8">
        <div className="mb-5">
          <MonoLabel className="text-ink-faint">EMAIL IDENTITY</MonoLabel>
          <h1 className="mt-1.5 min-h-[28px] text-xl font-semibold tracking-tight text-ink">
            <BlurText
              key={mode}
              text={mode === 'login' ? '登录控制台' : mode === 'register' ? '创建账号' : '重置密码'}
              delay={22}
              stepDuration={0.3}
              blur={4}
              distance={10}
              trigger="load"
            />
          </h1>
          <p className="mt-1 text-xs leading-relaxed text-ink-muted">
            {mode === 'login'
              ? '使用已注册的邮箱与密码登录，统一管理积分、签到与活动。'
              : mode === 'register'
                ? '使用邮箱验证码创建账号并安全登录。'
                : '通过邮箱验证码自助重置登录密码，重置后旧会话将自动失效。'}
          </p>
        </div>

        <SegmentedControl
          className="mb-6 w-full"
          value={mode === 'reset' ? 'login' : mode}
          onChange={switchMode}
          options={[
            { value: 'login', label: '邮箱登录', icon: <KeyRound className="size-3.5" /> },
            { value: 'register', label: '注册账号', icon: <UserPlus className="size-3.5" /> },
          ]}
        />

        {mode === 'login' ? (
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault()
              if (lockoutSeconds > 0 || loginMutation.isPending) return
              loginMutation.mutate()
            }}
          >
            <div>
              <MonoLabel className="mb-1.5 block">EMAIL</MonoLabel>
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
                <Input
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@example.com"
                  className="pl-10"
                />
              </div>
            </div>

            <div>
              <div className="mb-1.5 flex items-center justify-between">
                <MonoLabel>PASSWORD</MonoLabel>
                <button
                  type="button"
                  onClick={() => {
                    if (smtpConfigured) {
                      switchMode('reset')
                    } else {
                      setShowForgotHint((prev) => !prev)
                    }
                  }}
                  className="inline-flex items-center gap-1 text-[11px] text-ink-muted transition-colors hover:text-ink cursor-pointer"
                >
                  <HelpCircle className="size-3" />
                  忘记密码？
                </button>
              </div>
              <div className="relative">
                <Input
                  type={showPassword ? 'text' : 'password'}
                  required
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="请输入登录密码"
                  className="pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink cursor-pointer"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                >
                  {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            {showForgotHint && (
              <div className="flex items-start gap-2.5 rounded-2xl border border-line bg-bg/80 px-3.5 py-3 text-xs leading-relaxed text-ink-muted">
                <ShieldCheck className="mt-0.5 size-4 shrink-0 text-violet" />
                <div className="flex-1">
                  <div className="font-medium text-ink">重置密码说明</div>
                  <p className="mt-0.5">
                    当前站点未配置 SMTP 邮件服务，您可联系管理员在运营后台重置临时密码，或在开发环境下使用自助重置。
                  </p>
                  <button
                    type="button"
                    onClick={() => switchMode('reset')}
                    className="mt-1.5 text-[11px] font-medium text-ink underline cursor-pointer"
                  >
                    前往邮箱验证码重置 →
                  </button>
                </div>
              </div>
            )}

            {isRateLimited && (
              <div className="flex items-start gap-2.5 rounded-2xl border border-amber/25 bg-amber-soft px-3.5 py-3 text-xs text-amber">
                <Clock className="mt-0.5 size-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="font-medium">安全冷却中</div>
                  <div className="mt-0.5 text-ink-muted">
                    {lockoutSeconds > 0
                      ? `登录失败次数过多，请在 ${lockoutSeconds} 秒后重试。`
                      : formError?.message}
                  </div>
                </div>
              </div>
            )}

            {formError && !isRateLimited && (
              <div className="flex items-start gap-2.5 rounded-2xl border border-rose/20 bg-rose-soft px-3.5 py-3 text-xs text-rose">
                <AlertCircle className="mt-0.5 size-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{formError.message}</div>
                  {formError.code !== 'API_ERROR' && (
                    <div className="mt-0.5 font-mono text-[10px] opacity-80">
                      {formError.code}
                    </div>
                  )}
                </div>
              </div>
            )}

            <PillButton
              type="submit"
              className="mt-1 w-full"
              disabled={loginMutation.isPending || lockoutSeconds > 0}
            >
              {lockoutSeconds > 0
                ? `请 ${lockoutSeconds}s 后重试`
                : loginMutation.isPending
                  ? '登录中…'
                  : '进入控制台'}
              <ArrowRight className="size-4" />
            </PillButton>
          </form>
        ) : mode === 'reset' ? (
          <form className="flex flex-col gap-4" onSubmit={handleResetSubmit}>
            <div>
              <MonoLabel className="mb-1.5 block">EMAIL</MonoLabel>
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
                <Input
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@example.com"
                  className="pl-10"
                />
              </div>
            </div>

            <div>
              <div className="mb-2 flex items-center justify-between gap-2">
                <MonoLabel>EMAIL OTP (6 DIGITS)</MonoLabel>
                <PillButton
                  type="button"
                  variant="secondary"
                  size="sm"
                  className="h-7 shrink-0 px-3 text-[11px] whitespace-nowrap"
                  disabled={otpCountdown > 0 || sendOtpMutation.isPending}
                  onClick={() => handleSendOtp('reset_password')}
                >
                  <Send className="size-3" />
                  {otpCountdown > 0
                    ? `${otpCountdown}s 后重发`
                    : sendOtpMutation.isPending
                      ? '发送中…'
                      : '发送重置码'}
                </PillButton>
              </div>
              <CodeSlots
                value={verificationCode}
                onChange={(next) => {
                  setVerificationCode(next)
                  if (formError?.code === 'OTP_INVALID' || formError?.code === 'OTP_EXPIRED') {
                    setFormError(null)
                  }
                }}
                state={
                  formError?.code === 'OTP_INVALID' || formError?.code === 'OTP_EXPIRED'
                    ? 'error'
                    : /^\d{6}$/.test(verificationCode)
                      ? 'success'
                      : 'idle'
                }
                errorSignal={otpErrorSignal}
                disabled={resetPasswordMutation.isPending}
              />
            </div>

            {devOtpHint && (
              <div className="flex items-center justify-between rounded-2xl border border-amber/30 bg-amber-soft px-3.5 py-2.5 text-xs text-amber">
                <span>开发降级重置码（未配置 SMTP）</span>
                <span className="font-mono text-sm font-semibold tracking-widest">{devOtpHint}</span>
              </div>
            )}

            <div>
              <MonoLabel className="mb-1.5 block">
                NEW PASSWORD (AT LEAST {passwordMinLen} CHARS)
              </MonoLabel>
              <div className="relative">
                <Input
                  type={showPassword ? 'text' : 'password'}
                  required
                  minLength={passwordMinLen}
                  maxLength={128}
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={`设置至少 ${passwordMinLen} 位新密码`}
                  className="pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink cursor-pointer"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                >
                  {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            <div>
              <MonoLabel className="mb-1.5 block">CONFIRM NEW PASSWORD</MonoLabel>
              <div className="relative">
                <Input
                  type={showConfirmPassword ? 'text' : 'password'}
                  required
                  minLength={passwordMinLen}
                  maxLength={128}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="再次输入新密码"
                  className="pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShowConfirmPassword((prev) => !prev)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink cursor-pointer"
                  aria-label={showConfirmPassword ? '隐藏确认密码' : '显示确认密码'}
                >
                  {showConfirmPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            {formError && (
              <div className="flex items-start gap-2.5 rounded-2xl border border-rose/20 bg-rose-soft px-3.5 py-3 text-xs text-rose">
                <AlertCircle className="mt-0.5 size-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{formError.message}</div>
                  {formError.code !== 'API_ERROR' && (
                    <div className="mt-0.5 font-mono text-[10px] opacity-80">{formError.code}</div>
                  )}
                </div>
              </div>
            )}

            <div className="mt-1 flex items-center gap-2">
              <PillButton
                type="button"
                variant="secondary"
                onClick={() => switchMode('login')}
              >
                返回登录
              </PillButton>
              <PillButton
                type="submit"
                className="flex-1"
                disabled={resetPasswordMutation.isPending}
              >
                {resetPasswordMutation.isPending ? '重置中…' : '确认重置密码'}
                <ArrowRight className="size-4" />
              </PillButton>
            </div>
          </form>
        ) : (
          <form className="flex flex-col gap-4" onSubmit={handleRegisterSubmit}>
            {registerBonusEnabled && registerBonusPoints > 0 && (
              <div className="flex items-center gap-2 rounded-2xl border border-sage/30 bg-sage-soft px-3.5 py-2.5 text-xs font-medium text-sage">
                <Sparkles className="size-4 shrink-0" />
                <span>
                  新用户注册送{' '}
                  <span className="font-mono font-semibold tabular-nums">
                    {(registerBonusPoints / 100).toFixed(2)} PTS
                  </span>
                </span>
              </div>
            )}
            <div>
              <MonoLabel className="mb-1.5 block">EMAIL</MonoLabel>
              <div className="relative">
                <Mail className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
                <Input
                  type="email"
                  required
                  autoComplete="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@example.com"
                  className="pl-10"
                />
              </div>
            </div>

            <div>
              <div className="mb-2 flex items-center justify-between gap-2">
                <MonoLabel>EMAIL OTP (6 DIGITS)</MonoLabel>
                <PillButton
                  type="button"
                  variant="secondary"
                  size="sm"
                  className="h-7 shrink-0 px-3 text-[11px] whitespace-nowrap"
                  disabled={otpCountdown > 0 || sendOtpMutation.isPending}
                  onClick={() => handleSendOtp('register')}
                >
                  <Send className="size-3" />
                  {otpCountdown > 0
                    ? `${otpCountdown}s 后重发`
                    : sendOtpMutation.isPending
                      ? '发送中…'
                      : '发送验证码'}
                </PillButton>
              </div>
              <CodeSlots
                value={verificationCode}
                onChange={(next) => {
                  setVerificationCode(next)
                  if (formError?.code === 'OTP_INVALID' || formError?.code === 'OTP_EXPIRED') {
                    setFormError(null)
                  }
                }}
                state={
                  formError?.code === 'OTP_INVALID' || formError?.code === 'OTP_EXPIRED'
                    ? 'error'
                    : /^\d{6}$/.test(verificationCode)
                      ? 'success'
                      : 'idle'
                }
                errorSignal={otpErrorSignal}
                disabled={registerMutation.isPending}
              />
            </div>

            {devOtpHint && (
              <div className="flex items-center justify-between rounded-2xl border border-amber/30 bg-amber-soft px-3.5 py-2.5 text-xs text-amber">
                <span>开发降级测试码（未配置 SMTP）</span>
                <span className="font-mono text-sm font-semibold tracking-widest">{devOtpHint}</span>
              </div>
            )}

            <div>
              <MonoLabel className="mb-1.5 block">
                PASSWORD (AT LEAST {passwordMinLen} CHARS)
              </MonoLabel>
              <div className="relative">
                <Input
                  type={showPassword ? 'text' : 'password'}
                  required
                  minLength={passwordMinLen}
                  maxLength={128}
                  autoComplete="new-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={`设置至少 ${passwordMinLen} 位登录密码`}
                  className="pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((prev) => !prev)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink cursor-pointer"
                  aria-label={showPassword ? '隐藏密码' : '显示密码'}
                >
                  {showPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            <div>
              <MonoLabel className="mb-1.5 block">CONFIRM PASSWORD</MonoLabel>
              <div className="relative">
                <Input
                  type={showConfirmPassword ? 'text' : 'password'}
                  required
                  minLength={passwordMinLen}
                  maxLength={128}
                  autoComplete="new-password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="再次输入登录密码"
                  className="pr-10"
                />
                <button
                  type="button"
                  onClick={() => setShowConfirmPassword((prev) => !prev)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 text-ink-faint hover:text-ink cursor-pointer"
                  aria-label={showConfirmPassword ? '隐藏确认密码' : '显示确认密码'}
                >
                  {showConfirmPassword ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <MonoLabel className="mb-1.5 block">NICKNAME (选填)</MonoLabel>
                <Input
                  value={nickname}
                  maxLength={60}
                  onChange={(e) => setNickname(e.target.value)}
                  placeholder="显示昵称"
                />
              </div>
              <div>
                <MonoLabel className="mb-1.5 block">
                  INVITE CODE {inviteRequired ? '(必填*)' : '(选填)'}
                </MonoLabel>
                <Input
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder={inviteRequired ? '请输入有效邀请码' : '选填，留空亦可注册'}
                  className="font-mono text-xs uppercase"
                />
              </div>
            </div>

            {formError && (
              <div
                className={
                  isAdmissionError
                    ? 'flex items-start gap-2.5 rounded-2xl border border-amber/25 bg-amber-soft px-3.5 py-3 text-xs text-amber'
                    : 'flex items-start gap-2.5 rounded-2xl border border-rose/20 bg-rose-soft px-3.5 py-3 text-xs text-rose'
                }
              >
                <AlertCircle className="mt-0.5 size-4 shrink-0" />
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{formError.message}</div>
                  {formError.code !== 'API_ERROR' && (
                    <div className="mt-0.5 font-mono text-[10px] opacity-80">
                      {formError.code}
                    </div>
                  )}
                </div>
              </div>
            )}

            <PillButton
              type="submit"
              className="mt-1 w-full"
              disabled={registerMutation.isPending}
            >
              {registerMutation.isPending ? '注册中…' : '创建账号并登录'}
              <ArrowRight className="size-4" />
            </PillButton>
          </form>
        )}
      </Card>

      <MonoLabel className="mt-6 text-[10px] text-ink-faint">
        EMAIL OTP · ARGON2ID · HTTPONLY SESSION
      </MonoLabel>
    </div>
  )
}
