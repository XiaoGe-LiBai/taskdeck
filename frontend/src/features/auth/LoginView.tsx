import type { TokenResponse } from '@/lib/api/types.gen'
import { useMutation, useQuery } from '@tanstack/react-query'
import {
  Activity,
  AlertCircle,
  ArrowRight,
  Clock,
  KeyRound,
  Mail,
  ShieldCheck,
  UserPlus,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { authLogin, authRegister, getSiteInfo } from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Card } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { ApiError, parseApiError, unwrapOrThrow } from '@/lib/apiClient'
import { setStoredToken } from '@/lib/auth'

type AuthMode = 'login' | 'register'

const ADMISSION_ERROR_CODES = new Set([
  'AUTH_ADMISSION_REQUIRED',
  'AUTH_INVITE_INVALID',
  'AUTH_INVITE_DISABLED',
  'AUTH_INVITE_EXPIRED',
  'AUTH_INVITE_EXHAUSTED',
  'WHITELIST_ALREADY_USED',
  'AUTH_EMAIL_EXISTS',
])

export function LoginView({ onSuccess }: { onSuccess: (res: TokenResponse) => void }) {
  const { push } = useToast()
  const [mode, setMode] = useState<AuthMode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [nickname, setNickname] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  const [formError, setFormError] = useState<ApiError | null>(null)
  const [lockoutSeconds, setLockoutSeconds] = useState(0)

  const siteQuery = useQuery({
    queryKey: ['site-info'],
    queryFn: async () => unwrapOrThrow(await getSiteInfo()),
    staleTime: 60_000,
  })

  useEffect(() => {
    if (lockoutSeconds <= 0) return
    const timer = window.setInterval(() => {
      setLockoutSeconds((prev) => (prev > 1 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [lockoutSeconds])

  const handleSuccess = (res: TokenResponse, welcomeText: string) => {
    setStoredToken(res.access_token)
    setFormError(null)
    setLockoutSeconds(0)
    push(welcomeText, 'sage')
    onSuccess(res)
  }

  const handleAuthError = (rawErr: unknown) => {
    const err = parseApiError(rawErr, '认证失败，请检查输入信息')
    setFormError(err)
    if (err.status === 429 || err.code === 'AUTH_RATE_LIMITED') {
      const matched = err.message.match(/(\d+)\s*秒/)
      const seconds = err.retryAfter ?? (matched ? Number(matched[1]) : 60)
      if (seconds > 0) {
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

  const registerMutation = useMutation({
    mutationFn: async (): Promise<TokenResponse> =>
      unwrapOrThrow(
        await authRegister({
          body: {
            email: email.trim(),
            password,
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
  }

  const isAdmissionError = Boolean(formError && ADMISSION_ERROR_CODES.has(formError.code))
  const isRateLimited =
    lockoutSeconds > 0 ||
    formError?.status === 429 ||
    formError?.code === 'AUTH_RATE_LIMITED'

  return (
    <div className="flex min-h-dvh flex-col items-center justify-center px-4 py-10">
      <div className="mb-6 flex items-center gap-2.5">
        <span className="pill-primary flex size-9 items-center justify-center rounded-2xl">
          <Activity className="size-4.5" />
        </span>
        <div>
          <div className="text-sm font-semibold tracking-tight text-ink">
            {siteQuery.data?.site_name ?? '托管鸭'}
          </div>
          <MonoLabel className="text-[10px]">
            TASKDECK V2 · {siteQuery.data?.arch ?? 'AMD64'}
          </MonoLabel>
        </div>
      </div>

      <Card className="w-full max-w-[430px] p-7 sm:p-8">
        <div className="mb-5">
          <MonoLabel className="text-ink-faint">EMAIL IDENTITY</MonoLabel>
          <h1 className="mt-1.5 text-xl font-semibold tracking-tight text-ink">
            {mode === 'login' ? '登录控制台' : '受邀注册账号'}
          </h1>
          <p className="mt-1 text-xs leading-relaxed text-ink-muted">
            {mode === 'login'
              ? '使用已注册的邮箱与密码登录，统一管理积分、签到与活动。'
              : '仅限持有有效邀请码或已在管理员白名单内的邮箱注册。'}
          </p>
        </div>

        <SegmentedControl
          className="mb-6 w-full"
          value={mode}
          onChange={switchMode}
          options={[
            { value: 'login', label: '邮箱登录', icon: <KeyRound className="size-3.5" /> },
            { value: 'register', label: '受邀注册', icon: <UserPlus className="size-3.5" /> },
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
              <MonoLabel className="mb-1.5 block">PASSWORD</MonoLabel>
              <Input
                type="password"
                required
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="请输入登录密码"
              />
            </div>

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
        ) : (
          <form
            className="flex flex-col gap-4"
            onSubmit={(e) => {
              e.preventDefault()
              if (registerMutation.isPending) return
              registerMutation.mutate()
            }}
          >
            <div>
              <MonoLabel className="mb-1.5 block">EMAIL</MonoLabel>
              <Input
                type="email"
                required
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="输入受邀或白名单邮箱"
              />
            </div>

            <div>
              <MonoLabel className="mb-1.5 block">PASSWORD (AT LEAST 6 CHARS)</MonoLabel>
              <Input
                type="password"
                required
                minLength={6}
                maxLength={128}
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="设置至少 6 位登录密码"
              />
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <MonoLabel className="mb-1.5 block">NICKNAME (OPTIONAL)</MonoLabel>
                <Input
                  value={nickname}
                  maxLength={60}
                  onChange={(e) => setNickname(e.target.value)}
                  placeholder="显示昵称"
                />
              </div>
              <div>
                <MonoLabel className="mb-1.5 block">INVITE CODE</MonoLabel>
                <Input
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder="白名单邮箱可留空"
                  className="font-mono text-xs uppercase"
                />
              </div>
            </div>

            <div className="flex items-start gap-2 rounded-2xl border border-line bg-bg/70 px-3.5 py-2.5 text-[11px] leading-relaxed text-ink-muted">
              <ShieldCheck className="mt-0.5 size-3.5 shrink-0 text-sage" />
              <span>输入邀请码，或直接使用管理员已加入白名单的邮箱完成注册。</span>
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
        INVITE / WHITELIST ADMISSION · ARGON2ID · HTTPONLY SESSION
      </MonoLabel>
    </div>
  )
}
