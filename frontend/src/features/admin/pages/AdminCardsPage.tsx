import { useMemo, useState } from 'react'
import type { CardItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Archive,
  ArchiveRestore,
  Ban,
  CreditCard,
  Download,
  Layers,
  Plus,
  Search,
  Trash2,
} from 'lucide-react'
import {
  adminBulkCards,
  adminCreateCardBatch,
  adminListCardBatches,
  adminListCards,
  adminVoidCard,
} from '@/lib/api/sdk.gen'
import { BlurText } from '@/components/animations/BlurText'
import { KeyReveal } from '@/components/animations/KeyReveal'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  ADMIN_SELECT_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  FieldLabel,
  PaginationBar,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'
import { sanitizeExportCell } from '@/features/admin/components/UnitHelpers'

const CHANNEL_PRESETS = [
  { value: '默认渠道', label: '默认渠道' },
  { value: '微信好友', label: '微信好友' },
  { value: '微信群福利', label: '微信群福利' },
  { value: 'QQ群福利', label: 'QQ群福利' },
  { value: '活动奖励', label: '活动奖励' },
  { value: 'VIP专属', label: 'VIP专属' },
  { value: '新人礼遇', label: '新人礼遇' },
  { value: '签到/抽奖', label: '签到 / 抽奖' },
  { value: '节日/推广', label: '节日 / 推广' },
  { value: '补偿发放', label: '补偿发放' },
  { value: '赞助/充值', label: '赞助 / 充值' },
  { value: '内测体验', label: '内测体验' },
] as const

const LEGACY_CHANNEL_LABELS: Record<string, string> = {
  default: '默认渠道',
  wechat: '微信好友',
  group: '微信群福利',
  activity: '活动奖励',
  promo: '节日/推广',
  vip: 'VIP专属',
}

function formatChannelTag(tag?: string | null): string {
  const raw = (tag || '').trim()
  if (!raw) return '默认渠道'
  return LEGACY_CHANNEL_LABELS[raw.toLowerCase()] ?? raw
}
const DENOM_PRESETS = [
  { label: '1.00', value: 100 },
  { label: '5.00', value: 500 },
  { label: '10.00', value: 1000 },
  { label: '20.00', value: 2000 },
  { label: '50.00', value: 5000 },
] as const

type CardsViewTab = 'list' | 'batches'
type ArchiveFilter = 'active' | 'archived' | 'all'

export function AdminCardsPage() {
  return (
    <AdminLayout
      title="卡密批次"
      description="保留 HMAC 仅存哈希/掩码与一次性明文展示；支持批次汇总、归档隐藏与批量管理。"
    >
      <AdminCardsContent />
    </AdminLayout>
  )
}

function downloadTextFile(filename: string, content: string) {
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

function AdminCardsContent() {
  const qc = useQueryClient()
  const { push } = useToast()
  const [tab, setTab] = useState<CardsViewTab>('list')

  // Server filters
  const [statusFilter, setStatusFilter] = useState('')
  const [archivedFilter, setArchivedFilter] = useState<ArchiveFilter>('active')
  const [batchFilterInput, setBatchFilterInput] = useState('')
  const [channelFilterInput, setChannelFilterInput] = useState('')
  const [maskQueryInput, setMaskQueryInput] = useState('')
  const [batchId, setBatchId] = useState('')
  const [channelTag, setChannelTag] = useState('')
  const [maskQuery, setMaskQuery] = useState('')
  const [page, setPage] = useState(1)
  const size = 20

  // Selection
  const [selectedIds, setSelectedIds] = useState<number[]>([])

  // Batch generate modal
  const [createOpen, setCreateOpen] = useState(false)
  const [count, setCount] = useState('10')
  const [pointsValue, setPointsValue] = useState('1000')
  const [prefix, setPrefix] = useState('XG')
  const [createChannelPreset, setCreateChannelPreset] = useState('默认渠道')
  const [createChannelCustom, setCreateChannelCustom] = useState('')

  // One-time plaintext export modal
  const [exportedBatch, setExportedBatch] = useState<{
    open: boolean
    batchId: string
    pointsValue: number
    channelTag: string
    creatorLabel: string
    createdAt: string
    codes: string[]
    saved: boolean
  }>({
    open: false,
    batchId: '',
    pointsValue: 0,
    channelTag: '默认渠道',
    creatorLabel: '',
    createdAt: '',
    codes: [],
    saved: false,
  })

  const cardsQuery = useQuery({
    queryKey: ['admin-cards', page, size, statusFilter, archivedFilter, batchId, channelTag, maskQuery],
    queryFn: async () =>
      unwrapOrThrow(
        await adminListCards({
          query: {
            page,
            size,
            status: statusFilter || undefined,
            archived: archivedFilter,
            batch_id: batchId || undefined,
            channel_tag: channelTag || undefined,
            q: maskQuery || undefined,
          },
        }),
      ),
  })

  const batchesQuery = useQuery({
    queryKey: ['admin-card-batches', channelTag, archivedFilter],
    enabled: tab === 'batches',
    queryFn: async () =>
      unwrapOrThrow(
        await adminListCardBatches({
          query: {
            channel_tag: channelTag || undefined,
            archived: archivedFilter,
          },
        }),
      ),
  })

  const invalidateCards = () => {
    void qc.invalidateQueries({ queryKey: ['admin-cards'] })
    void qc.invalidateQueries({ queryKey: ['admin-card-batches'] })
  }

  const pageItems = useMemo(() => cardsQuery.data?.items ?? [], [cardsQuery.data?.items])
  const selectedSet = useMemo(() => new Set(selectedIds), [selectedIds])
  const allPageSelected = pageItems.length > 0 && pageItems.every((c) => selectedSet.has(c.id))

  const toggleSelectAllPage = () => {
    if (allPageSelected) {
      setSelectedIds((prev) => prev.filter((id) => !pageItems.some((c) => c.id === id)))
    } else {
      const merged = new Set([...selectedIds, ...pageItems.map((c) => c.id)])
      setSelectedIds(Array.from(merged))
    }
  }

  const toggleSelectOne = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const createBatchMutation = useMutation({
    mutationFn: async () => {
      const countNum = Number(count)
      const valueNum = Number(pointsValue)
      if (!Number.isInteger(countNum) || countNum < 1 || countNum > 500) {
        throw new Error('生成数量须为 1 ~ 500 的整数')
      }
      if (!Number.isInteger(valueNum) || valueNum < 1 || valueNum > 10_000_000) {
        throw new Error('面额须为 1 ~ 10,000,000 的整数（分）')
      }
      const finalChannel =
        createChannelPreset === '__custom__'
          ? createChannelCustom.trim() || '默认渠道'
          : createChannelPreset
      return unwrapOrThrow(
        await adminCreateCardBatch({
          body: {
            count: countNum,
            points_value: valueNum,
            prefix: prefix.trim() || 'XG',
            channel_tag: finalChannel,
          },
        }),
      )
    },
    onSuccess: (res) => {
      setCreateOpen(false)
      setExportedBatch({
        open: true,
        batchId: res.batch_id,
        pointsValue: res.points_value,
        channelTag: formatChannelTag(res.channel_tag),
        creatorLabel: res.creator_label || '',
        createdAt: res.created_at || new Date().toISOString(),
        codes: res.codes,
        saved: false,
      })
      push(`已生成 ${res.count} 张卡密（批次 ${res.batch_id}）`, 'sage')
      invalidateCards()
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const bulkMutation = useMutation({
    mutationFn: async (vars: {
      action: 'void' | 'archive' | 'unarchive' | 'delete'
      card_ids?: number[]
      batch_id?: string
    }) => unwrapOrThrow(await adminBulkCards({ body: vars })),
    onSuccess: (res) => {
      push(res.message, 'sage')
      setSelectedIds([])
      invalidateCards()
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const voidMutation = useMutation({
    mutationFn: async (cardId: number) =>
      unwrapOrThrow(await adminVoidCard({ path: { card_id: cardId } })),
    onSuccess: (card) => {
      push(`卡密 ${card.code_mask} 已作废`, 'sage')
      invalidateCards()
    },
    onError: (err: unknown) => push(extractApiError(err), 'rose'),
  })

  const buildBatchTxt = () => {
    const header = [
      `# 托管鸭卡密导出`,
      `# 批次号: ${sanitizeExportCell(exportedBatch.batchId)}`,
      `# 面额: ${formatPoints(exportedBatch.pointsValue)} PTS`,
      `# 来源/渠道标签: ${sanitizeExportCell(exportedBatch.channelTag)}`,
      `# 数量: ${exportedBatch.codes.length}`,
      `# 创建人: ${sanitizeExportCell(exportedBatch.creatorLabel || 'admin')}`,
      `# 生成时间: ${exportedBatch.createdAt}`,
      `# 说明: 明文仅本次生成可见，请下载后妥善保管，使用完毕及时删除本地明文文件`,
      '',
    ].join('\n')
    return header + exportedBatch.codes.map((c) => sanitizeExportCell(c)).join('\n') + '\n'
  }

  const handleCloseExportModal = () => {
    if (!exportedBatch.saved) {
      if (
        !window.confirm(
          '关闭后卡密明文将无法再次查看（服务端仅存 HMAC 哈希与掩码）。确认已经保存？',
        )
      ) {
        return
      }
    }
    setExportedBatch((prev) => ({ ...prev, open: false, codes: [] }))
  }

  const handleExportSelectedMasks = () => {
    const selectedRows = pageItems.filter((c) => selectedSet.has(c.id))
    if (selectedRows.length === 0) return
    const lines = [
      '# 选中卡密掩码汇总（明文不可二次导出）',
      ...selectedRows.map(
        (c) =>
          `${sanitizeExportCell(c.batch_id)}\t${sanitizeExportCell(c.code_mask)}\t${formatPoints(c.points_value)}PTS\t${sanitizeExportCell(c.channel_tag)}\t${sanitizeExportCell(c.status)}`,
      ),
    ]
    downloadTextFile(`cards-masks-${selectedRows.length}.txt`, lines.join('\n') + '\n')
    push(`已导出 ${selectedRows.length} 张卡密掩码列表`, 'sage')
  }

  const handleBulk = (action: 'void' | 'archive' | 'unarchive' | 'delete', batch?: string) => {
    const labels = {
      void: '作废',
      archive: '归档（隐藏）',
      unarchive: '取消归档',
      delete: '物理删除（仅限 unused/void，自动跳过 used）',
    }
    const targetText = batch ? `整批 ${batch}` : `已选 ${selectedIds.length} 张卡密`
    if (!window.confirm(`确认对${targetText}执行「${labels[action]}」？`)) return
    bulkMutation.mutate(batch ? { action, batch_id: batch } : { action, card_ids: selectedIds })
  }

  const pointsValueNum = Number(pointsValue)

  return (
    <>
      <AdminHeaderActions>
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl
            value={tab}
            onChange={setTab}
            options={[
              { value: 'list', label: '卡密明细' },
              { value: 'batches', label: '批次汇总', icon: <Layers className="size-3.5" /> },
            ]}
          />
          <PillButton size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="size-3.5" />
            批量制卡
          </PillButton>
        </div>
      </AdminHeaderActions>

      <div className="flex flex-col gap-4">
        <Card className="p-4">
          <form
            className="grid gap-3 md:grid-cols-12"
            onSubmit={(ev) => {
              ev.preventDefault()
              setPage(1)
              setSelectedIds([])
              setBatchId(batchFilterInput.trim())
              setChannelTag(channelFilterInput.trim())
              setMaskQuery(maskQueryInput.trim())
            }}
          >
            <div className="md:col-span-2">
              <select
                aria-label="卡密状态"
                className={ADMIN_SELECT_CLASS}
                value={statusFilter}
                onChange={(e) => {
                  setStatusFilter(e.target.value)
                  setPage(1)
                  setSelectedIds([])
                }}
              >
                <option value="">全部状态</option>
                <option value="unused">UNUSED (未使用)</option>
                <option value="used">USED (已兑换)</option>
                <option value="void">VOID (已作废)</option>
              </select>
            </div>
            <div className="md:col-span-2">
              <select
                aria-label="归档状态"
                className={ADMIN_SELECT_CLASS}
                value={archivedFilter}
                onChange={(e) => {
                  setArchivedFilter(e.target.value as ArchiveFilter)
                  setPage(1)
                  setSelectedIds([])
                }}
              >
                <option value="active">未归档（默认）</option>
                <option value="archived">仅已归档</option>
                <option value="all">全部（含归档）</option>
              </select>
            </div>
            <div className="md:col-span-2">
              <Input
                value={batchFilterInput}
                onChange={(e) => setBatchFilterInput(e.target.value)}
                placeholder="批次 ID..."
              />
            </div>
            <div className="md:col-span-2">
              <Input
                value={channelFilterInput}
                onChange={(e) => setChannelFilterInput(e.target.value)}
                placeholder="来源/渠道标签..."
              />
            </div>
            <div className="relative md:col-span-2">
              <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
              <Input
                value={maskQueryInput}
                onChange={(e) => setMaskQueryInput(e.target.value)}
                placeholder="搜索掩码..."
                className="pl-9"
              />
            </div>
            <div className="md:col-span-2">
              <PillButton type="submit" className="w-full">
                筛选
              </PillButton>
            </div>
          </form>
        </Card>

        {tab === 'batches' ? (
          batchesQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : batchesQuery.isError ? (
            <AdminErrorCard
              title="无法加载批次汇总"
              message={extractApiError(batchesQuery.error)}
              onRetry={() => batchesQuery.refetch()}
            />
          ) : (batchesQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<Layers className="size-5" />}
              code="NO BATCHES"
              title="暂无符合条件的卡密批次"
              description="点击右上角「批量制卡」创建新的卡密批次。"
            />
          ) : (
            <div className="grid gap-3 md:grid-cols-2">
              {batchesQuery.data?.items.map((b) => (
                <Card key={b.batch_id} className="flex flex-col justify-between gap-3 p-5">
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <MonoLabel className="text-[10px]">BATCH ID</MonoLabel>
                        <div className="mt-0.5 font-mono text-base font-semibold text-ink">
                          {b.batch_id}
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone="violet">{formatChannelTag(b.channel_tag)}</Badge>
                        <Badge tone="dark">{formatPoints(b.points_value)} PTS</Badge>
                      </div>
                    </div>

                    <div className="mt-3 grid grid-cols-4 gap-2 text-center font-mono text-xs">
                      <div className="rounded-xl border border-line bg-bg/65 py-2">
                        <div className="text-[9px] text-ink-faint">总计</div>
                        <div className="mt-0.5 font-semibold text-ink">{b.total_count}</div>
                      </div>
                      <div className="rounded-xl border border-line bg-sage-soft/50 py-2">
                        <div className="text-[9px] text-sage">未用</div>
                        <div className="mt-0.5 font-semibold text-sage">{b.unused_count}</div>
                      </div>
                      <div className="rounded-xl border border-line bg-amber-soft/50 py-2">
                        <div className="text-[9px] text-amber">已用</div>
                        <div className="mt-0.5 font-semibold text-amber">{b.used_count}</div>
                      </div>
                      <div className="rounded-xl border border-line bg-rose-soft/50 py-2">
                        <div className="text-[9px] text-rose">作废</div>
                        <div className="mt-0.5 font-semibold text-rose">{b.void_count}</div>
                      </div>
                    </div>

                    <div className="mt-2.5 flex items-center justify-between text-[11px] text-ink-faint">
                      <span>创建人：{b.creator_label || '—'}</span>
                      <span className="font-mono">{formatTimeShort(b.created_at)}</span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 border-t border-line pt-3">
                    <PillButton
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setBatchId(b.batch_id)
                        setBatchFilterInput(b.batch_id)
                        setPage(1)
                        setTab('list')
                      }}
                    >
                      筛选明细
                    </PillButton>
                    {b.unused_count > 0 && (
                      <PillButton
                        size="sm"
                        variant="secondary"
                        disabled={bulkMutation.isPending}
                        onClick={() => handleBulk('void', b.batch_id)}
                      >
                        整批作废
                      </PillButton>
                    )}
                    <PillButton
                      size="sm"
                      variant="secondary"
                      disabled={bulkMutation.isPending}
                      onClick={() =>
                        handleBulk(b.archived_count === b.total_count ? 'unarchive' : 'archive', b.batch_id)
                      }
                    >
                      {b.archived_count === b.total_count ? '取消归档' : '整批归档'}
                    </PillButton>
                    {b.unused_count + b.void_count > 0 && (
                      <PillButton
                        size="sm"
                        variant="danger"
                        disabled={bulkMutation.isPending}
                        onClick={() => handleBulk('delete', b.batch_id)}
                      >
                        删除未用/作废
                      </PillButton>
                    )}
                  </div>
                </Card>
              ))}
            </div>
          )
        ) : (
          <>
            {selectedIds.length > 0 && (
              <div className="sticky top-20 z-20 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-pill/20 bg-white/95 px-4 py-2.5 shadow-[var(--shadow-soft)] backdrop-blur-xl">
                <div className="text-xs font-medium text-ink">
                  已选 <span className="font-mono font-semibold">{selectedIds.length}</span> 张卡密
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <PillButton
                    size="sm"
                    variant="secondary"
                    disabled={bulkMutation.isPending}
                    onClick={() => handleBulk('void')}
                  >
                    <Ban className="size-3.5" />
                    批量作废
                  </PillButton>
                  <PillButton
                    size="sm"
                    variant="secondary"
                    disabled={bulkMutation.isPending}
                    onClick={() => handleBulk('archive')}
                  >
                    <Archive className="size-3.5" />
                    批量归档
                  </PillButton>
                  <PillButton
                    size="sm"
                    variant="secondary"
                    disabled={bulkMutation.isPending}
                    onClick={() => handleBulk('unarchive')}
                  >
                    <ArchiveRestore className="size-3.5" />
                    取消归档
                  </PillButton>
                  <PillButton size="sm" variant="secondary" onClick={handleExportSelectedMasks}>
                    <Download className="size-3.5" />
                    导出掩码
                  </PillButton>
                  <PillButton
                    size="sm"
                    variant="danger"
                    disabled={bulkMutation.isPending}
                    onClick={() => handleBulk('delete')}
                  >
                    <Trash2 className="size-3.5" />
                    批量删除
                  </PillButton>
                </div>
              </div>
            )}

            {cardsQuery.isLoading ? (
              <AdminListSkeleton rows={5} />
            ) : cardsQuery.isError ? (
              <AdminErrorCard
                title="无法加载卡密列表"
                message={extractApiError(cardsQuery.error)}
                onRetry={() => cardsQuery.refetch()}
              />
            ) : pageItems.length === 0 ? (
              <EmptyState
                icon={<CreditCard className="size-5" />}
                code="EMPTY CARDS"
                title="没有匹配的卡密记录"
                description="可调整筛选条件（包括归档状态），或点击右上角「批量制卡」。"
              />
            ) : (
              <>
                <Card className="overflow-hidden p-0">
                  <div className="overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead>
                        <tr className="border-b border-line bg-bg/55 text-ink-muted">
                          <th className="w-10 px-3 py-3">
                            <input
                              type="checkbox"
                              checked={allPageSelected}
                              onChange={toggleSelectAllPage}
                              aria-label="全选当前页"
                              className="size-4 accent-pill"
                            />
                          </th>
                          <th className="px-3 py-3 font-medium">掩码 / 批次</th>
                          <th className="px-3 py-3 font-medium">面额 / 来源渠道</th>
                          <th className="px-3 py-3 font-medium">状态</th>
                          <th className="px-3 py-3 font-medium">兑换信息</th>
                          <th className="px-3 py-3 text-right font-medium">操作</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-line">
                        {pageItems.map((card: CardItem) => {
                          const canVoid = card.status === 'unused'
                          const canDelete = card.status === 'unused' || card.status === 'void'
                          const isArchived = Boolean(card.archived_at)
                          return (
                            <tr key={card.id} className="hover:bg-black/[0.015]">
                              <td className="px-3 py-3">
                                <input
                                  type="checkbox"
                                  checked={selectedSet.has(card.id)}
                                  onChange={() => toggleSelectOne(card.id)}
                                  aria-label={`选择 ${card.code_mask}`}
                                  className="size-4 accent-pill"
                                />
                              </td>
                              <td className="px-3 py-3">
                                <div className="font-mono font-medium text-ink">{card.code_mask}</div>
                                <div className="mt-0.5 font-mono text-[10px] text-ink-faint">
                                  {card.batch_id} · {formatTimeShort(card.created_at)}
                                </div>
                              </td>
                              <td className="px-3 py-3">
                                <div className="font-mono font-semibold text-ink">
                                  {formatPoints(card.points_value)} PTS
                                </div>
                                <Badge tone="neutral" className="mt-1 px-2 py-0 text-[9px]">
                                  {formatChannelTag(card.channel_tag)}
                                </Badge>
                              </td>
                              <td className="px-3 py-3">
                                <div className="flex flex-wrap items-center gap-1">
                                  <StatusBadge status={card.status} />
                                  {isArchived && <Badge tone="neutral">已归档</Badge>}
                                </div>
                              </td>
                              <td className="px-3 py-3">
                                {card.status === 'used' ? (
                                  <div className="space-y-0.5">
                                    <div className="font-medium text-ink">
                                      {card.used_user_nickname || card.used_user_email || `UID #${card.user_id}`}
                                    </div>
                                    <div className="font-mono text-[10px] text-ink-faint">
                                      {card.used_at ? formatTimeShort(card.used_at) : ''}
                                      {card.used_balance_after !== null &&
                                      card.used_balance_after !== undefined
                                        ? ` · 余额 ${formatPoints(card.used_balance_after)}`
                                        : ''}
                                    </div>
                                  </div>
                                ) : (
                                  <span className="text-ink-faint">—</span>
                                )}
                              </td>
                              <td className="px-3 py-3">
                                <div className="flex items-center justify-end gap-1.5">
                                  <PillButton
                                    size="sm"
                                    variant="secondary"
                                    disabled={!canVoid || voidMutation.isPending}
                                    onClick={() => {
                                      if (window.confirm(`确认作废卡密 ${card.code_mask}？`)) {
                                        voidMutation.mutate(card.id)
                                      }
                                    }}
                                  >
                                    作废
                                  </PillButton>
                                  <PillButton
                                    size="sm"
                                    variant="ghost"
                                    disabled={bulkMutation.isPending}
                                    onClick={() =>
                                      bulkMutation.mutate({
                                        action: isArchived ? 'unarchive' : 'archive',
                                        card_ids: [card.id],
                                      })
                                    }
                                  >
                                    {isArchived ? '恢复' : '归档'}
                                  </PillButton>
                                  {canDelete && (
                                    <PillButton
                                      size="sm"
                                      variant="danger"
                                      disabled={bulkMutation.isPending}
                                      onClick={() => {
                                        if (window.confirm(`确认物理删除未用/作废卡密 ${card.code_mask}？`)) {
                                          bulkMutation.mutate({
                                            action: 'delete',
                                            card_ids: [card.id],
                                          })
                                        }
                                      }}
                                    >
                                      删除
                                    </PillButton>
                                  )}
                                </div>
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                </Card>

                <PaginationBar
                  page={page}
                  size={size}
                  total={cardsQuery.data?.total ?? 0}
                  onPageChange={(next) => {
                    setPage(next)
                    setSelectedIds([])
                  }}
                />
              </>
            )}
          </>
        )}
      </div>

      {/* Batch Generate Modal */}
      <AdminModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="批量生成卡密"
        description="明文仅在生成完毕后一次性展示，服务端只存储 HMAC 哈希与掩码。"
      >
        <form
          className="space-y-4"
          onSubmit={(ev) => {
            ev.preventDefault()
            createBatchMutation.mutate()
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="生成数量" hint="单次上限 500 张" required />
              <Input
                type="number"
                min={1}
                max={500}
                value={count}
                onChange={(e) => setCount(e.target.value)}
              />
            </div>
            <div>
              <FieldLabel label="前缀 (prefix)" hint="默认 XG" />
              <Input
                maxLength={12}
                value={prefix}
                onChange={(e) => setPrefix(e.target.value.toUpperCase())}
              />
            </div>
          </div>

          <div>
            <FieldLabel label="面额 (分，100 = 1.00 PTS)" required />
            <div className="mb-2 flex flex-wrap gap-1.5">
              {DENOM_PRESETS.map((p) => (
                <button
                  key={p.value}
                  type="button"
                  onClick={() => setPointsValue(String(p.value))}
                  className={`rounded-full border px-3 py-1 font-mono text-[11px] transition-colors cursor-pointer ${
                    Number(pointsValue) === p.value
                      ? 'border-pill bg-pill text-white dark:text-[#141416]'
                      : 'border-line bg-bg/70 text-ink hover:bg-surface'
                  }`}
                >
                  {p.label} PTS
                </button>
              ))}
            </div>
            <Input
              type="number"
              min={1}
              max={10000000}
              value={pointsValue}
              onChange={(e) => setPointsValue(e.target.value)}
            />
            {Number.isInteger(pointsValueNum) && pointsValueNum > 0 && (
              <p className="mt-1 font-mono text-[11px] text-ink-muted">
                单张面额：{formatPoints(pointsValueNum)} PTS
              </p>
            )}
          </div>

          <div>
            <FieldLabel
              label="来源/渠道标签（仅筛选统计）"
              hint="默认「默认渠道」，不影响兑换逻辑"
            />
            <select
              className={ADMIN_SELECT_CLASS}
              value={createChannelPreset}
              onChange={(e) => setCreateChannelPreset(e.target.value)}
            >
              {CHANNEL_PRESETS.map((ch) => (
                <option key={ch.value} value={ch.value}>
                  {ch.label}
                </option>
              ))}
              <option value="__custom__">自定义标签…</option>
            </select>
            {createChannelPreset === '__custom__' && (
              <Input
                className="mt-2"
                maxLength={64}
                value={createChannelCustom}
                onChange={(e) => setCreateChannelCustom(e.target.value)}
                placeholder="输入自定义渠道标签（如：周年庆、朋友内推）"
              />
            )}
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <PillButton type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              取消
            </PillButton>
            <PillButton type="submit" disabled={createBatchMutation.isPending}>
              {createBatchMutation.isPending ? '生成中…' : '立即生成'}
            </PillButton>
          </div>
        </form>
      </AdminModal>

      {/* One-time Plaintext Export Modal (with anti-peek KeyReveal) */}
      <AdminModal
        open={exportedBatch.open}
        onClose={handleCloseExportModal}
        eyebrow="ONE-TIME KEY REVEAL"
        title={`批次 ${exportedBatch.batchId} 生成成功`}
        description="明文仅本次生成可见，关闭后服务端仅保留 HMAC 哈希与掩码，不可再次查询。"
      >
        <div className="space-y-3">
          <div className="flex items-center justify-between gap-2 rounded-2xl border border-sage/25 bg-sage-soft/50 px-3.5 py-2.5 text-xs">
            <span className="font-semibold text-sage">
              <BlurText text="制卡成功" delay={20} stepDuration={0.28} blur={4} distance={6} />
            </span>
            <span className="font-mono text-[11px] text-ink-muted">
              {exportedBatch.codes.length} 张 × {formatPoints(exportedBatch.pointsValue)} PTS
            </span>
          </div>

          <div className="grid grid-cols-2 gap-2 rounded-2xl border border-line bg-bg/65 p-3 font-mono text-[11px] text-ink-muted">
            <div>面额：{formatPoints(exportedBatch.pointsValue)} PTS</div>
            <div>数量：{exportedBatch.codes.length} 张</div>
            <div>渠道：{exportedBatch.channelTag}</div>
            <div>创建人：{exportedBatch.creatorLabel || 'admin'}</div>
          </div>

          <KeyReveal
            codes={exportedBatch.codes}
            autoHideSeconds={15}
            onCopied={() => setExportedBatch((prev) => ({ ...prev, saved: true }))}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
            <PillButton
              size="sm"
              onClick={() => {
                downloadTextFile(`cards-${exportedBatch.batchId}.txt`, buildBatchTxt())
                setExportedBatch((prev) => ({ ...prev, saved: true }))
                push('已导出 TXT 文件', 'sage')
              }}
            >
              <Download className="size-3.5" />
              导出 TXT
            </PillButton>
            <PillButton size="sm" variant="secondary" onClick={handleCloseExportModal}>
              {exportedBatch.saved ? '完成关闭' : '我已保存'}
            </PillButton>
          </div>
        </div>
      </AdminModal>
    </>
  )
}
