export function isoToDatetimeLocal(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function datetimeLocalToIso(localValue: string): string | null {
  const trimmed = localValue.trim()
  if (!trimmed) return null
  const date = new Date(trimmed)
  if (Number.isNaN(date.getTime())) return null
  return date.toISOString()
}

export function formatDurationMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—'
  if (ms < 1000) return `${ms} ms`
  return `${(ms / 1000).toFixed(2)} s`
}

/** Neutralize spreadsheet formula injection (= + - @ tab CR) for CSV/TSV/TXT cells. */
export function sanitizeExportCell(raw: string | number | null | undefined): string {
  const s = String(raw ?? '')
  if (!s) return ''
  if (/^[=+\-@\t\r]/.test(s)) {
    return `'${s}`
  }
  return s
}

export function downloadTextFile(filename: string, content: string): void {
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

import { copyText } from '@/lib/clipboard'

export async function copyToClipboard(text: string): Promise<boolean> {
  const res = await copyText(text)
  return res.ok
}

export function formatJsonSummary(raw: string | null | undefined): string {
  if (!raw) return '—'
  try {
    const parsed = JSON.parse(raw)
    return JSON.stringify(parsed, null, 2)
  } catch {
    return raw
  }
}
