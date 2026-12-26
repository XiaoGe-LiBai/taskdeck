import { useMemo, useState } from 'react'
import type { CardItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Ban, CreditCard, Plus, Search } from 'lucide-react'
import { adminCreateCardBatch, adminListCards, adminVoidCard } from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { PillButton } from '@/components/ui/PillButton'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  ADMIN_SELECT_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  CopyableSecretModal,
  FieldLabel,
  PaginationBar,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'

export function AdminCardsPage() {
  return (
    <AdminLayout
      title="卡密批次"
      description="批量生成兑换卡密（单次 ≤ 500 张）、一次性导出明文及作废未使用卡密。"
    >
      <AdminCardsContent />
    </AdminLayout>
  )
}

function AdminCardsContent() {
  const qc = useQueryClient()
  const { push } = useToast()

  // Server filters
  const [statusFilter, setStatusFilter] = useState('')
  const [batchFilterInput, setBatchFilterInput] = useState('')
  const [channelFilterInput, setChannelFilterInput] = useState('')
  const [batchId, setBatchId] = useState('')
  const [channelTag, setChannelTag] = useState('')
  const [page, setPage] = useState(1)
  const size = 20

  // Client-side mask filter (current page only)
  const [codeMaskFilter, setCodeMaskFilter] = useState('')

  // Batch generate modal
  const [createOpen, setCreateOpen] = useState(false)
  const [count, setCount] = useState('10')
  const [pointsValue, setPointsValue] = useState('1000')
  const [prefix, setPrefix] = useState('TD')
  const [createChannelTag, setCreateChannelTag] = useState('default')

  // One-time codes export modal
  const [exportedBatch, setExportedBatch] = useState<{
    open: boolean
    batchId: string
    codes: string[]
  }>({ open: false, batchId: '', codes: [] })

  const [voidTarget, setVoidTarget] = useState<CardItem | null>(null)

  const cardsQuery = useQuery({
    queryKey: ['admin-cards', page, size, statusFilter, batchId, channelTag],
    queryFn: async () =>
      unwrapOrThrow(
        await adminListCards({
          query: {
            page,
            size,
            status: statusFilter || undefined,
            batch_id: batchId || undefined,
            channel_tag: channelTag || undefined,
          },
        }),
      ),
  })

  const filteredItems = useMemo(() => {
    const items = cardsQuery.data?.items ?? []
    const needle = codeMaskFilter.trim().toLowerCase()
    if (!needle) return items
    return items.filter((item) => item.code_mask.toLowerCase().includes(needle))
  }, [cardsQuery.data?.items, codeMaskFilter])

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
      return unwrapOrThrow(
        await adminCreateCardBatch({
          body: {
            count: countNum,
            points_value: valueNum,
            prefix: prefix.trim() || 'TD',
            channel_tag: createChannelTag.trim() || 'default',
          },
        }),
      )
    },
    onSuccess: (res) => {
      setCreateOpen(false)
      setExportedBatch({
        open: true,
        batchId: res.batch_id,
        codes: res.codes,
      })
      push(`已生成 ${res.count} 张卡密（批次 ${res.batch_id}）`, 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-cards'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const voidMutation = useMutation({
    mutationFn: async (cardId: number) =>
      unwrapOrThrow(await adminVoidCard({ path: { card_id: cardId } })),
    onSuccess: (card) => {
      push(`卡密 ${card.code_mask} 已作废`, 'sage')
      setVoidTarget(null)
      void qc.invalidateQueries({ queryKey: ['admin-cards'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const pointsValueNum = Number(pointsValue)

  return (
    <>
      <AdminHeaderActions>
        <PillButton size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="size-3.5" />
          批量制卡
        </PillButton>
      </AdminHeaderActions>
      <div className="flex flex-col gap-4">
        <Card className="p-4">
          <form
            className="grid gap-3 md:grid-cols-12"
            onSubmit={(ev) => {
              ev.preventDefault()
              setPage(1)
              setBatchId(batchFilterInput.trim())
              setChannelTag(channelFilterInput.trim())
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
                }}
              >
                <option value="">全部状态</option>
                <option value="unused">unused (未使用)</option>
                <option value="used">used (已兑换)</option>
                <option value="void">void (已作废)</option>
              </select>
            </div>
            <div className="md:col-span-3">
              <Input
                value={batchFilterInput}
                onChange={(e) => setBatchFilterInput(e.target.value)}
                placeholder="精确筛选批次 ID (batch_id)..."
              />
            </div>
            <div className="md:col-span-2">
              <Input
                value={channelFilterInput}
                onChange={(e) => setChannelFilterInput(e.target.value)}
                placeholder="渠道标签..."
              />
            </div>
            <div className="relative md:col-span-3">
              <Search className="pointer-events-none absolute left-3.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
              <Input
                value={codeMaskFilter}
                onChange={(e) => setCodeMaskFilter(e.target.value)}
                placeholder="仅筛选当前页掩码..."
                className="pl-10"
              />
            </div>
            <div className="md:col-span-2">
              <PillButton type="submit" className="w-full">
                筛选
              </PillButton>
            </div>
          </form>
          <p className="mt-2 text-[11px] text-ink-faint">
            提示：批次与渠道标签为服务端精确过滤；卡密掩码（code_mask）输入框仅在当前页结果内即时筛选。
          </p>
        </Card>

        {cardsQuery.isLoading ? (
          <AdminListSkeleton rows={5} />
        ) : cardsQuery.isError ? (
          <AdminErrorCard
            title="无法加载卡密列表"
            message={extractApiError(cardsQuery.error)}
            onRetry={() => cardsQuery.refetch()}
          />
        ) : filteredItems.length === 0 ? (
          <EmptyState
            icon={<CreditCard className="size-5" />}
            code="EMPTY CARDS"
            title="暂无符合条件的卡密"
            description="可以调整筛选条件，或点击右上角「批量制卡」生成新批次。"
            action={
              <PillButton
                variant="secondary"
                size="sm"
                onClick={() => {
                  setStatusFilter('')
                  setBatchFilterInput('')
                  setChannelFilterInput('')
                  setBatchId('')
                  setChannelTag('')
                  setCodeMaskFilter('')
                  setPage(1)
                }}
              >
                清空筛选
              </PillButton>
            }
          />
        ) : (
          <>
            <Card className="hidden overflow-hidden p-0 md:block">
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                      <th className="px-4 py-3 font-medium">ID / 掩码</th>
                      <th className="px-4 py-3 font-medium">面额</th>
                      <th className="px-4 py-3 font-medium">批次 / 渠道</th>
                      <th className="px-4 py-3 font-medium">状态</th>
                      <th className="px-4 py-3 font-medium">兑换信息</th>
                      <th className="px-4 py-3 text-right font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {filteredItems.map((card) => (
                      <tr key={card.id}>
                        <td className="px-4 py-3 font-mono text-xs">
                          <span className="text-ink-faint">#{card.id} </span>
                          <span className="font-semibold text-ink">{card.code_mask}</span>
                        </td>
                        <td className="px-4 py-3 font-mono text-xs font-semibold tabular-nums text-ink">
                          {formatPoints(card.points_value)} PTS
                        </td>
                        <td className="px-4 py-3 text-xs">
                          <div className="font-mono text-ink-muted">{card.batch_id}</div>
                          <Badge tone="neutral" className="mt-1">
                            {card.channel_tag}
                          </Badge>
                        </td>
                        <td className="px-4 py-3">
                          <StatusBadge status={card.status} />
                        </td>
                        <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                          {card.user_id ? `用户 #${card.user_id}` : '—'}
                          {card.used_at && (
                            <div className="text-[11px] text-ink-faint">
                              {formatTimeShort(card.used_at)}
                            </div>
                          )}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <PillButton
                            size="sm"
                            variant="danger"
                            disabled={card.status !== 'unused'}
                            onClick={() => setVoidTarget(card)}
                          >
                            <Ban className="size-3.5" />
                            作废
                          </PillButton>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>

            <div className="flex flex-col gap-3 md:hidden">
              {filteredItems.map((card) => (
                <Card key={card.id} className="p-4">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-mono text-sm font-semibold text-ink">
                        {card.code_mask}
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] text-ink-faint">
                        #{card.id} · {card.batch_id}
                      </div>
                    </div>
                    <StatusBadge status={card.status} />
                  </div>
                  {((card.user_id !== null && card.user_id !== undefined) || card.used_at) && (
                    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-ink-muted">
                      {card.user_id !== null && card.user_id !== undefined && (
                        <span>兑换用户 #{card.user_id}</span>
                      )}
                      {card.used_at && (
                        <span className="text-ink-faint">{formatTimeShort(card.used_at)}</span>
                      )}
                    </div>
                  )}
                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-semibold tabular-nums text-ink">
                        {formatPoints(card.points_value)} PTS
                      </span>
                      <Badge tone="neutral">{card.channel_tag}</Badge>
                    </div>
                    <PillButton
                      size="sm"
                      variant="danger"
                      disabled={card.status !== 'unused'}
                      onClick={() => setVoidTarget(card)}
                    >
                      作废
                    </PillButton>
                  </div>
                </Card>
              ))}
            </div>

            <PaginationBar
              page={page}
              size={size}
              total={cardsQuery.data?.total ?? 0}
              onPageChange={setPage}
            />
          </>
        )}
      </div>

      {/* Create Card Batch Modal */}
      <AdminModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        eyebrow="BATCH GENERATE"
        title="批量生成卡密"
        description="卡密明文仅在生成后展示一次，服务端仅保存 HMAC 哈希与掩码。"
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setCreateOpen(false)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={createBatchMutation.isPending}
              onClick={() => createBatchMutation.mutate()}
            >
              {createBatchMutation.isPending ? '生成中...' : '立即制卡'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="数量 (count)" hint="1 ~ 500" required />
              <Input
                type="number"
                min={1}
                max={500}
                value={count}
                onChange={(e) => setCount(e.target.value)}
              />
            </div>
            <div>
              <FieldLabel label="面额 (分，100 分 = 1.00 PTS)" required />
              <Input
                type="number"
                min={1}
                value={pointsValue}
                onChange={(e) => setPointsValue(e.target.value)}
              />
              {Number.isInteger(pointsValueNum) && pointsValueNum > 0 && (
                <p className="mt-1 font-mono text-[11px] text-ink-muted">
                  单张面额：{formatPoints(pointsValueNum)} PTS
                </p>
              )}
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="卡密前缀 (prefix)" hint="默认 TD，最长 12 位" />
              <Input
                maxLength={12}
                value={prefix}
                onChange={(e) => setPrefix(e.target.value)}
              />
            </div>
            <div>
              <FieldLabel label="渠道标签 (channel_tag)" />
              <Input
                maxLength={64}
                value={createChannelTag}
                onChange={(e) => setCreateChannelTag(e.target.value)}
              />
            </div>
          </div>
        </div>
      </AdminModal>

      {/* One-time batch export modal */}
      <CopyableSecretModal
        open={exportedBatch.open}
        onClose={() => setExportedBatch({ open: false, batchId: '', codes: [] })}
        eyebrow="CARDS EXPORT"
        title={`批次 ${exportedBatch.batchId} · 共 ${exportedBatch.codes.length} 张`}
        warning="卡密明文仅展示这一次，关闭弹窗后无法再次找回，请复制或导出 .txt 文件妥善保存。"
        secretText={exportedBatch.codes.join('\n')}
        downloadFilename={`taskdeck-cards-${exportedBatch.batchId}.txt`}
      />

      {/* Void card confirm modal */}
      <AdminModal
        open={voidTarget !== null}
        onClose={() => setVoidTarget(null)}
        eyebrow="VOID CARD"
        title="确认作废卡密"
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setVoidTarget(null)}>
              取消
            </PillButton>
            <PillButton
              variant="danger"
              size="sm"
              disabled={voidMutation.isPending}
              onClick={() => {
                if (voidTarget) voidMutation.mutate(voidTarget.id)
              }}
            >
              {voidMutation.isPending ? '处理中...' : '确认作废'}
            </PillButton>
          </>
        }
      >
        <p className="text-sm text-ink-muted">
          即将作废未使用卡密{' '}
          <span className="font-mono font-semibold text-ink">{voidTarget?.code_mask}</span>，作废后无法被任何用户兑换。
        </p>
      </AdminModal>
    </>
  )
}
