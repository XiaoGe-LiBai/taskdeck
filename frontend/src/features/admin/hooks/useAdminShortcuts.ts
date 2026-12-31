import { useEffect, useRef, useState } from 'react'
import { useNavigate } from '@tanstack/react-router'

export const ADMIN_G_SHORTCUTS: ReadonlyArray<{
  key: string
  to: string
  label: string
}> = [
  { key: 'o', to: '/admin', label: '运营概览' },
  { key: 'u', to: '/admin/users', label: '用户与准入' },
  { key: 'c', to: '/admin/cards', label: '卡密批次' },
  { key: 'p', to: '/admin/products', label: '商品与订单' },
  { key: 'a', to: '/admin/activities', label: '活动管理' },
  { key: 's', to: '/admin/settings', label: '系统参数' },
  { key: 'e', to: '/admin/endpoints', label: '服务节点' },
  { key: 'r', to: '/admin/runtime', label: '调度与日志' },
  { key: 'h', to: '/', label: '朋友端总览' },
]

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true
  if (target.isContentEditable) return true
  return Boolean(target.closest('[contenteditable="true"]'))
}

export function useAdminShortcuts({
  enabled,
  onTogglePalette,
}: {
  enabled: boolean
  onTogglePalette: () => void
}) {
  const navigate = useNavigate()
  const [gPending, setGPending] = useState(false)
  const gTimerRef = useRef<number | null>(null)
  const gPendingRef = useRef(false)
  gPendingRef.current = gPending

  useEffect(() => {
    if (!enabled) {
      setGPending(false)
      return
    }

    const clearChord = () => {
      if (gTimerRef.current !== null) {
        window.clearTimeout(gTimerRef.current)
        gTimerRef.current = null
      }
      setGPending(false)
    }

    const onKeyDown = (e: KeyboardEvent) => {
      // Ctrl+K / Cmd+K opens/closes command palette anywhere
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        clearChord()
        onTogglePalette()
        return
      }

      if (e.ctrlKey || e.metaKey || e.altKey) return
      if (isEditableTarget(e.target)) return

      const k = e.key.toLowerCase()
      if (gPendingRef.current) {
        const match = ADMIN_G_SHORTCUTS.find((item) => item.key === k)
        clearChord()
        if (match) {
          e.preventDefault()
          void navigate({ to: match.to as string })
        }
        return
      }

      if (k === 'g') {
        setGPending(true)
        if (gTimerRef.current !== null) window.clearTimeout(gTimerRef.current)
        gTimerRef.current = window.setTimeout(() => {
          setGPending(false)
          gTimerRef.current = null
        }, 1200)
      }
    }

    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      clearChord()
    }
  }, [enabled, navigate, onTogglePalette])

  return { gPending }
}
