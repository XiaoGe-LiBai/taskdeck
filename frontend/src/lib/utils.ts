import { type ClassValue, clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function formatPoints(cents: number | null | undefined): string {
  return ((cents ?? 0) / 100).toFixed(2)
}

export function formatPointsCompact(cents: number | null | undefined): string {
  const val = (cents ?? 0) / 100
  return Number.isInteger(val) ? String(val) : val.toFixed(2)
}

export function formatTimeShort(raw: string | null | undefined): string {
  if (!raw) return '—'
  return raw.replace('T', ' ').slice(5, 19)
}

export function formatClock(raw: string | null | undefined): string {
  if (!raw) return '--:--:--'
  return raw.replace('T', ' ').slice(11, 19)
}
