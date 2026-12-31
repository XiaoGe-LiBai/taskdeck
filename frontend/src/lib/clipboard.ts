export interface CopyTextResult {
  ok: boolean
  method: 'clipboard' | 'execCommand' | 'selected' | 'failed'
}

/**
 * Select text inside an element so the user can press Ctrl+C manually
 * when programmatic copy is blocked by browser security policies.
 */
export function selectElementText(
  el: HTMLElement | HTMLInputElement | HTMLTextAreaElement | null | undefined,
): boolean {
  if (!el || typeof window === 'undefined') return false
  try {
    if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
      el.focus()
      el.select()
      return true
    }
    const selection = window.getSelection()
    if (!selection) return false
    const range = document.createRange()
    range.selectNodeContents(el)
    selection.removeAllRanges()
    selection.addRange(range)
    return true
  } catch {
    return false
  }
}

/**
 * Unified 3-tier clipboard helper that works on HTTPS and HTTP LAN origins.
 * 1) navigator.clipboard.writeText (secure context)
 * 2) Hidden temporary <textarea> + select() + document.execCommand('copy')
 * 3) Select fallbackEl contents so the user can press Ctrl+C
 */
export async function copyText(
  text: string,
  fallbackEl?: HTMLElement | HTMLInputElement | HTMLTextAreaElement | null,
): Promise<CopyTextResult> {
  const value = text ?? ''
  if (!value) {
    return { ok: false, method: 'failed' }
  }

  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(value)
      return { ok: true, method: 'clipboard' }
    }
  } catch {
    // Fall through to legacy textarea copy
  }

  try {
    const textarea = document.createElement('textarea')
    textarea.value = value
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.top = '-9999px'
    textarea.style.left = '-9999px'
    textarea.style.opacity = '0'
    document.body.appendChild(textarea)
    textarea.focus()
    textarea.select()
    textarea.setSelectionRange(0, value.length)
    const ok = document.execCommand('copy')
    document.body.removeChild(textarea)
    if (ok) {
      return { ok: true, method: 'execCommand' }
    }
  } catch {
    // Fall through to manual selection
  }

  if (selectElementText(fallbackEl)) {
    return { ok: false, method: 'selected' }
  }

  return { ok: false, method: 'failed' }
}
