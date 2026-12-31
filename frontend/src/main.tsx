import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider } from '@tanstack/react-router'
import { Component, type ErrorInfo, type ReactNode, StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { ClickSparkOverlay } from '@/components/animations/ClickSpark'
import { ToastProvider } from '@/components/Toast'
import { initApiClient } from '@/lib/apiClient'
import { router } from '@/routes/router'
import './styles/app.css'

initApiClient()

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
})

class AppErrorBoundary extends Component<
  { children: ReactNode },
  { hasError: boolean; message: string }
> {
  constructor(props: { children: ReactNode }) {
    super(props)
    this.state = { hasError: false, message: '' }
  }

  static getDerivedStateFromError(error: unknown) {
    return {
      hasError: true,
      message: error instanceof Error ? error.message : '页面渲染发生未知错误',
    }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('[TaskDeck] Uncaught render error:', error, info.componentStack)
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="flex min-h-dvh items-center justify-center bg-bg p-6 text-ink">
          <div className="glass-card max-w-md p-6 text-center">
            <div className="font-mono text-[11px] uppercase tracking-[0.12em] text-rose">
              APPLICATION ERROR
            </div>
            <h1 className="mt-2 text-lg font-semibold text-ink">页面遇到了意外问题</h1>
            <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">{this.state.message}</p>
            <div className="mt-5 flex justify-center gap-2.5">
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="pill-primary rounded-full px-4 py-2 text-xs font-medium cursor-pointer"
              >
                刷新页面
              </button>
              <button
                type="button"
                onClick={() => {
                  this.setState({ hasError: false, message: '' })
                  window.location.href = '/'
                }}
                className="rounded-full border border-line bg-surface-soft px-4 py-2 text-xs font-medium text-ink cursor-pointer"
              >
                返回首页
              </button>
            </div>
          </div>
        </div>
      )
    }
    return this.props.children
  }
}

function VersionUpdatePrompt() {
  const [stale, setStale] = useState(false)

  useEffect(() => {
    const onPreloadError = (ev: Event) => {
      ev.preventDefault()
      setStale(true)
    }
    window.addEventListener('vite:preloadError', onPreloadError)
    return () => window.removeEventListener('vite:preloadError', onPreloadError)
  }, [])

  if (!stale) return null
  return (
    <div className="fixed bottom-5 right-5 z-[10000] flex items-center gap-3 rounded-2xl border border-line-strong bg-surface px-4 py-3 text-xs text-ink shadow-xl">
      <span>发现新版本资源，请刷新页面以加载最新界面。</span>
      <button
        type="button"
        onClick={() => window.location.reload()}
        className="pill-primary rounded-full px-3 py-1.5 text-xs font-medium cursor-pointer"
      >
        立即刷新
      </button>
    </div>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AppErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <ClickSparkOverlay />
          <RouterProvider router={router} />
          <VersionUpdatePrompt />
        </ToastProvider>
      </QueryClientProvider>
    </AppErrorBoundary>
  </StrictMode>,
)
