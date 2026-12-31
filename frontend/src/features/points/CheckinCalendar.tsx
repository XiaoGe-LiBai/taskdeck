import type { CheckinDayItem } from '@/lib/api/types.gen'
import { useQuery } from '@tanstack/react-query'
import { ChevronLeft, ChevronRight, RotateCcw } from 'lucide-react'
import { useMemo, useState } from 'react'
import { getCheckinCalendarByMonth } from '@/lib/api/sdk.gen'
import { Badge } from '@/components/ui/Badge'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { unwrapOrThrow } from '@/lib/apiClient'
import { cn, formatPoints } from '@/lib/utils'

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日'] as const

function getShanghaiTodayParts(): { year: number; month: number; day: number; iso: string; ym: string } {
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  })
  const iso = fmt.format(new Date()) // YYYY-MM-DD
  const [y, m, d] = iso.split('-').map(Number)
  return { year: y, month: m, day: d, iso, ym: `${y}-${String(m).padStart(2, '0')}` }
}

function formatYm(year: number, month: number): string {
  return `${year}-${String(month).padStart(2, '0')}`
}

function formatDateIso(year: number, month: number, day: number): string {
  return `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`
}

function daysInMonth(year: number, month: number): number {
  return new Date(Date.UTC(year, month, 0)).getUTCDate()
}

function shiftMonth(year: number, month: number, delta: number): { year: number; month: number } {
  const total = year * 12 + (month - 1) + delta
  return { year: Math.floor(total / 12), month: (total % 12) + 1 }
}

interface CalendarCell {
  iso: string
  year: number
  month: number
  day: number
  inCurrentMonth: boolean
}

function buildMonthGrid(year: number, month: number): CalendarCell[] {
  // Monday-first: JS getUTCDay() returns 0=Sun..6=Sat -> convert to 0=Mon..6=Sun
  const firstDayDow = (new Date(Date.UTC(year, month - 1, 1)).getUTCDay() + 6) % 7
  const currCount = daysInMonth(year, month)
  const prev = shiftMonth(year, month, -1)
  const prevCount = daysInMonth(prev.year, prev.month)
  const next = shiftMonth(year, month, 1)

  const cells: CalendarCell[] = []
  for (let i = firstDayDow - 1; i >= 0; i--) {
    const d = prevCount - i
    cells.push({
      iso: formatDateIso(prev.year, prev.month, d),
      year: prev.year,
      month: prev.month,
      day: d,
      inCurrentMonth: false,
    })
  }
  for (let d = 1; d <= currCount; d++) {
    cells.push({
      iso: formatDateIso(year, month, d),
      year,
      month,
      day: d,
      inCurrentMonth: true,
    })
  }
  const totalRows = Math.ceil(cells.length / 7)
  const targetLen = totalRows * 7
  for (let d = 1; cells.length < targetLen; d++) {
    cells.push({
      iso: formatDateIso(next.year, next.month, d),
      year: next.year,
      month: next.month,
      day: d,
      inCurrentMonth: false,
    })
  }
  return cells
}

export function CheckinCalendar() {
  const today = useMemo(() => getShanghaiTodayParts(), [])
  const [viewYear, setViewYear] = useState(today.year)
  const [viewMonth, setViewMonth] = useState(today.month)
  const [selectedDate, setSelectedDate] = useState(today.iso)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [slideDir, setSlideDir] = useState<'next' | 'prev'>('next')

  const viewYm = formatYm(viewYear, viewMonth)
  const isCurrentMonth = viewYm === today.ym

  const calendarQuery = useQuery({
    queryKey: ['checkin-calendar', viewYm],
    queryFn: async () =>
      unwrapOrThrow(await getCheckinCalendarByMonth({ query: { month: viewYm } })),
  })

  const dayMap = useMemo(() => {
    const m = new Map<string, CheckinDayItem>()
    for (const item of calendarQuery.data?.days ?? []) {
      m.set(item.date, item)
    }
    return m
  }, [calendarQuery.data?.days])

  const cells = useMemo(() => buildMonthGrid(viewYear, viewMonth), [viewYear, viewMonth])

  const handleShift = (delta: number) => {
    setSlideDir(delta >= 0 ? 'next' : 'prev')
    const next = shiftMonth(viewYear, viewMonth, delta)
    setViewYear(next.year)
    setViewMonth(next.month)
    setPickerOpen(false)
  }

  const handleGoToday = () => {
    setViewYear(today.year)
    setViewMonth(today.month)
    setSelectedDate(today.iso)
    setPickerOpen(false)
  }

  const handleCellClick = (cell: CalendarCell) => {
    if (!cell.inCurrentMonth) {
      setViewYear(cell.year)
      setViewMonth(cell.month)
    }
    setSelectedDate(cell.iso)
    setPickerOpen(false)
  }

  const selectedItem = dayMap.get(selectedDate)
  const isSelectedToday = selectedDate === today.iso
  const isSelectedFuture = selectedDate > today.iso
  const yearOptions = useMemo(() => {
    const arr: number[] = []
    for (let y = today.year - 2; y <= today.year + 1; y++) arr.push(y)
    return arr
  }, [today.year])

  return (
    <div className="mt-4">
      {/* Month navigation & picker */}
      <div className="relative flex flex-wrap items-center justify-between gap-2 pb-3">
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => handleShift(-1)}
            aria-label="上个月"
            className="flex size-8 items-center justify-center rounded-full border border-line bg-white/80 text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
          >
            <ChevronLeft className="size-4" />
          </button>

          <button
            type="button"
            onClick={() => setPickerOpen((v) => !v)}
            className="inline-flex h-8 items-center rounded-full border border-line bg-white/85 px-3.5 text-sm font-semibold text-ink transition-colors hover:bg-white cursor-pointer"
          >
            {viewYear}年{viewMonth}月
          </button>

          <button
            type="button"
            onClick={() => handleShift(1)}
            aria-label="下个月"
            className="flex size-8 items-center justify-center rounded-full border border-line bg-white/80 text-ink-muted transition-colors hover:bg-white hover:text-ink cursor-pointer"
          >
            <ChevronRight className="size-4" />
          </button>
        </div>

        <div className="flex items-center gap-2">
          {!isCurrentMonth && (
            <button
              type="button"
              onClick={handleGoToday}
              className="inline-flex h-8 items-center gap-1 rounded-full border border-sage/30 bg-sage-soft px-3 text-xs font-medium text-sage transition-colors hover:bg-sage-soft/80 cursor-pointer"
            >
              <RotateCcw className="size-3" />
              回到本月
            </button>
          )}
          <div className="hidden items-center gap-2.5 text-[10px] text-ink-muted sm:flex">
            <span className="inline-flex items-center gap-1">
              <span className="size-1.5 rounded-full bg-sage" />
              日常
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="size-1.5 rounded-full bg-amber" />
              惊喜
            </span>
          </div>
        </div>

        {/* Inline year/month picker */}
        {pickerOpen && (
          <div className="absolute left-0 top-10 z-20 w-64 rounded-[20px] border border-line bg-white/95 p-3 shadow-[var(--shadow-soft)] backdrop-blur-xl">
            <div className="mb-2 flex items-center justify-between gap-1">
              {yearOptions.map((y) => (
                <button
                  key={y}
                  type="button"
                  onClick={() => setViewYear(y)}
                  className={cn(
                    'flex-1 rounded-full py-1 font-mono text-[11px] font-medium transition-colors cursor-pointer',
                    viewYear === y
                      ? 'bg-pill text-white dark:text-[#141416]'
                      : 'text-ink-muted hover:bg-black/[0.04] hover:text-ink',
                  )}
                >
                  {y}
                </button>
              ))}
            </div>
            <div className="grid grid-cols-4 gap-1.5">
              {Array.from({ length: 12 }, (_, idx) => idx + 1).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => {
                    setViewMonth(m)
                    setPickerOpen(false)
                  }}
                  className={cn(
                    'rounded-xl py-1.5 text-xs font-medium transition-colors cursor-pointer',
                    viewMonth === m
                      ? 'bg-pill text-white dark:text-[#141416]'
                      : 'bg-bg/70 text-ink hover:bg-black/[0.06]',
                  )}
                >
                  {m}月
                </button>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Weekday header (Monday first) */}
      <div className="mb-1.5 grid grid-cols-7 gap-1 text-center">
        {WEEKDAYS.map((w) => (
          <MonoLabel key={w} className="py-1 text-[11px] text-ink-faint">
            {w}
          </MonoLabel>
        ))}
      </div>

      {/* Real 5-6 row calendar grid */}
      <div
        key={viewYm}
        className={cn(
          'grid grid-cols-7 gap-1 sm:gap-1.5',
          slideDir === 'next' ? 'motion-month-next' : 'motion-month-prev',
        )}
      >
        {cells.map((cell) => {
          const item = dayMap.get(cell.iso)
          const isToday = Boolean(item?.is_today) || cell.iso === today.iso
          const isSelected = cell.iso === selectedDate
          const dailyDone = Boolean(item?.daily_done || (item?.checked && item.kind === 'daily'))
          const surpriseDone = Boolean(
            item?.surprise_done || (item?.checked && item.kind === 'gamble'),
          )

          return (
            <button
              key={cell.iso}
              type="button"
              onClick={() => handleCellClick(cell)}
              aria-label={cell.iso}
              className={cn(
                'flex min-h-[46px] flex-col items-center justify-center gap-1 rounded-2xl border transition-all duration-150 cursor-pointer',
                isSelected
                  ? 'pill-primary border-transparent text-white dark:text-[#141416] shadow-sm'
                  : isToday
                    ? 'border-sage ring-1 ring-sage/50 bg-sage-soft/45 font-semibold text-ink hover:bg-sage-soft/70'
                    : cell.inCurrentMonth
                      ? 'border-line bg-white/70 text-ink hover:bg-white'
                      : 'border-transparent bg-transparent text-ink-faint/50 hover:bg-black/[0.03]',
              )}
            >
              <span className="font-mono text-xs tabular-nums leading-none">{cell.day}</span>
              <span className="flex h-1.5 items-center justify-center gap-1">
                {dailyDone && (
                  <span
                    className={cn('size-1.5 rounded-full', isSelected ? 'bg-emerald-300' : 'bg-sage')}
                  />
                )}
                {surpriseDone && (
                  <span
                    className={cn('size-1.5 rounded-full', isSelected ? 'bg-amber-300' : 'bg-amber')}
                  />
                )}
              </span>
            </button>
          )
        })}
      </div>

      {/* Selected date detail card */}
      <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-line bg-bg/70 px-4 py-3 text-xs">
        <div className="flex items-center gap-2">
          <MonoLabel className="text-[11px] text-ink">{selectedDate}</MonoLabel>
          {isSelectedToday && <Badge tone="sage">今天</Badge>}
          {isSelectedFuture && <Badge tone="neutral">未来日期</Badge>}
          {!isSelectedToday && !isSelectedFuture && <Badge tone="neutral">只读</Badge>}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {calendarQuery.isLoading ? (
            <span className="text-ink-faint">加载中…</span>
          ) : selectedItem?.checked ? (
            <>
              {(selectedItem.daily_done || selectedItem.kind === 'daily') && (
                <span className="inline-flex items-center gap-1 font-mono text-[11px] font-medium text-sage">
                  <span className="size-1.5 rounded-full bg-sage" />
                  日常 +{formatPoints(selectedItem.daily_reward ?? selectedItem.reward ?? 0)} PTS
                </span>
              )}
              {(selectedItem.surprise_done || selectedItem.kind === 'gamble') && (
                <span
                  className={cn(
                    'inline-flex items-center gap-1 font-mono text-[11px] font-medium',
                    (selectedItem.surprise_reward ?? selectedItem.reward ?? 0) < 0
                      ? 'text-rose'
                      : 'text-amber',
                  )}
                >
                  <span className="size-1.5 rounded-full bg-amber" />
                  惊喜 {(selectedItem.surprise_reward ?? selectedItem.reward ?? 0) >= 0 ? '+' : ''}
                  {formatPoints(selectedItem.surprise_reward ?? selectedItem.reward ?? 0)} PTS
                </span>
              )}
            </>
          ) : isSelectedFuture ? (
            <span className="text-ink-faint">未来日期不可签到</span>
          ) : isSelectedToday ? (
            <span className="text-ink-muted">今日尚未签到，请在上方二选一</span>
          ) : (
            <span className="text-ink-faint">当日未签到</span>
          )}
        </div>
      </div>
    </div>
  )
}
