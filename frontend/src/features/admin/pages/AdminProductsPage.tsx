import { useState } from 'react'
import type { AdminProductItem } from '@/lib/api/types.gen'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Edit3, Package, Plus, Receipt, Trash2 } from 'lucide-react'
import {
  adminCreateProduct,
  adminDeleteProduct,
  adminListOrders,
  adminListProducts,
  adminUpdateProduct,
} from '@/lib/api/sdk.gen'
import { useToast } from '@/components/Toast'
import { Badge } from '@/components/ui/Badge'
import { Card, EmptyState } from '@/components/ui/Card'
import { Input } from '@/components/ui/input'
import { MonoLabel } from '@/components/ui/MonoLabel'
import { PillButton } from '@/components/ui/PillButton'
import { SegmentedControl, type SegmentedOption } from '@/components/ui/SegmentedControl'
import { extractApiError, unwrapOrThrow } from '@/lib/apiClient'
import { formatPoints, formatTimeShort } from '@/lib/utils'
import { AdminHeaderActions, AdminLayout } from '@/features/admin/components/AdminLayout'
import {
  ADMIN_SELECT_CLASS,
  ADMIN_TEXTAREA_CLASS,
  AdminErrorCard,
  AdminListSkeleton,
  AdminModal,
  FieldLabel,
  PaginationBar,
  StatusBadge,
} from '@/features/admin/components/AdminPrimitives'

type ProductsTab = 'products' | 'orders'
type ProductType = 'vip' | 'slot' | 'membership' | 'pack'

const TAB_OPTIONS: ReadonlyArray<SegmentedOption<ProductsTab>> = [
  { value: 'products', label: '商品配置', icon: <Package className="size-3.5" /> },
  { value: 'orders', label: '订单记录', icon: <Receipt className="size-3.5" /> },
]

const GRANT_VALUE_HINT: Record<ProductType, string> = {
  vip: 'VIP 有效天数（达到 vip2_days 授予 VIP2，否则 VIP1）',
  slot: '永久增加的车位数量',
  membership: '绑定账号续期天数',
  pack: '直接发放的积分数量（分，100 = 1.00 PTS）',
}

export function AdminProductsPage() {
  return (
    <AdminLayout
      title="商品与订单"
      description="配置积分商城套餐（VIP、车位、会员续期、积分包）并查看全量支付订单。"
    >
      <AdminProductsContent />
    </AdminLayout>
  )
}

function AdminProductsContent() {
  const qc = useQueryClient()
  const { push } = useToast()
  const [tab, setTab] = useState<ProductsTab>('products')

  // Product modal state
  const [modalOpen, setModalOpen] = useState(false)
  const [editing, setEditing] = useState<AdminProductItem | null>(null)
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [productType, setProductType] = useState<ProductType>('vip')
  const [targetVipLevel, setTargetVipLevel] = useState<string>('1')
  const [grantValue, setGrantValue] = useState('30')
  const [pointsPrice, setPointsPrice] = useState('1000')
  const [badge, setBadge] = useState('')
  const [sortOrder, setSortOrder] = useState('0')
  const [status, setStatus] = useState<'enabled' | 'disabled'>('enabled')

  // Orders filters & pagination
  const [orderStatus, setOrderStatus] = useState('')
  const [orderProvider, setOrderProvider] = useState('')
  const [orderUserIdInput, setOrderUserIdInput] = useState('')
  const [orderUserId, setOrderUserId] = useState<number | undefined>(undefined)
  const [orderPage, setOrderPage] = useState(1)
  const orderSize = 20

  const productsQuery = useQuery({
    queryKey: ['admin-products'],
    enabled: tab === 'products',
    queryFn: async () => unwrapOrThrow(await adminListProducts()),
  })

  const ordersQuery = useQuery({
    queryKey: ['admin-orders', orderPage, orderSize, orderStatus, orderProvider, orderUserId],
    enabled: tab === 'orders',
    queryFn: async () =>
      unwrapOrThrow(
        await adminListOrders({
          query: {
            page: orderPage,
            size: orderSize,
            status: orderStatus || undefined,
            provider: orderProvider || undefined,
            user_id: orderUserId,
          },
        }),
      ),
  })

  const openCreate = () => {
    setEditing(null)
    setCode('')
    setName('')
    setDescription('')
    setProductType('vip')
    setTargetVipLevel('1')
    setGrantValue('30')
    setPointsPrice('1000')
    setBadge('')
    setSortOrder('0')
    setStatus('enabled')
    setModalOpen(true)
  }

  const openEdit = (item: AdminProductItem) => {
    setEditing(item)
    setCode(item.code)
    setName(item.name)
    setDescription(item.description)
    setProductType(item.product_type)
    setTargetVipLevel(String(item.target_vip_level ?? 0))
    setGrantValue(String(item.grant_value))
    setPointsPrice(String(item.points_price))
    setBadge(item.badge)
    setSortOrder(String(item.sort_order))
    setStatus(item.status)
    setModalOpen(true)
  }

  const saveMutation = useMutation({
    mutationFn: async () => {
      const trimmedCode = code.trim()
      const trimmedName = name.trim()
      const grantNum = Number(grantValue)
      const priceNum = Number(pointsPrice)
      const sortNum = Number(sortOrder) || 0

      if (!trimmedCode || !trimmedName) {
        throw new Error('请填写商品编码与名称')
      }
      if (!Number.isInteger(grantNum) || grantNum < 1) {
        throw new Error('grant_value 必须为 >= 1 的整数')
      }
      if (!Number.isInteger(priceNum) || priceNum < 0) {
        throw new Error('积分价格必须为 >= 0 的整数（分）')
      }

      if (editing) {
        return unwrapOrThrow(
          await adminUpdateProduct({
            path: { product_id: editing.id },
            body: {
              code: trimmedCode,
              name: trimmedName,
              description: description.trim(),
              product_type: productType,
              target_vip_level: productType === 'vip' ? Number(targetVipLevel) : 0,
              grant_value: grantNum,
              points_price: priceNum,
              badge: badge.trim(),
              sort_order: sortNum,
              status,
            },
          }),
        )
      }

      return unwrapOrThrow(
        await adminCreateProduct({
          body: {
            code: trimmedCode,
            name: trimmedName,
            description: description.trim(),
            product_type: productType,
            target_vip_level: productType === 'vip' ? Number(targetVipLevel) : 0,
            grant_value: grantNum,
            points_price: priceNum,
            badge: badge.trim(),
            sort_order: sortNum,
            status,
          },
        }),
      )
    },
    onSuccess: (item) => {
      push(`商品 ${item.name} 已保存`, 'sage')
      setModalOpen(false)
      void qc.invalidateQueries({ queryKey: ['admin-products'] })
      void qc.invalidateQueries({ queryKey: ['products'] })
      void qc.invalidateQueries({ queryKey: ['points-summary'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const deleteMutation = useMutation({
    mutationFn: async (productId: number) =>
      unwrapOrThrow(await adminDeleteProduct({ path: { product_id: productId } })),
    onSuccess: () => {
      push('商品已删除', 'sage')
      void qc.invalidateQueries({ queryKey: ['admin-products'] })
      void qc.invalidateQueries({ queryKey: ['products'] })
      void qc.invalidateQueries({ queryKey: ['points-summary'] })
    },
    onError: (err: unknown) => {
      push(extractApiError(err), 'rose')
    },
  })

  const priceNum = Number(pointsPrice)

  return (
    <>
      <AdminHeaderActions>
        <SegmentedControl options={TAB_OPTIONS} value={tab} onChange={setTab} />
      </AdminHeaderActions>
      {tab === 'products' && (
        <div className="flex flex-col gap-4">
          <div className="flex items-center justify-between gap-3">
            <MonoLabel>PRODUCTS ({productsQuery.data?.total ?? 0})</MonoLabel>
            <PillButton size="sm" onClick={openCreate}>
              <Plus className="size-3.5" />
              新建商品
            </PillButton>
          </div>

          {productsQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : productsQuery.isError ? (
            <AdminErrorCard
              title="无法加载商品列表"
              message={extractApiError(productsQuery.error)}
              onRetry={() => productsQuery.refetch()}
            />
          ) : (productsQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<Package className="size-5" />}
              code="EMPTY PRODUCTS"
              title="暂无商品配置"
              description="创建 VIP、永久车位、会员续期或积分包商品供用户兑换。"
              action={
                <PillButton size="sm" onClick={openCreate}>
                  新建商品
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
                        <th className="px-4 py-3 font-medium">商品 / 编码</th>
                        <th className="px-4 py-3 font-medium">类型 / 发放值</th>
                        <th className="px-4 py-3 font-medium">价格</th>
                        <th className="px-4 py-3 font-medium">排序 / 状态</th>
                        <th className="px-4 py-3 text-right font-medium">操作</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {productsQuery.data?.items.map((item) => (
                        <tr key={item.id}>
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-2">
                              <span className="font-medium text-ink">{item.name}</span>
                              {item.badge && <Badge tone="amber">{item.badge}</Badge>}
                            </div>
                            <div className="mt-0.5 font-mono text-xs text-ink-faint">
                              {item.code}
                            </div>
                          </td>
                          <td className="px-4 py-3 text-xs">
                            <Badge tone="violet">{item.product_type}</Badge>
                            <span className="ml-2 font-mono text-ink-muted">
                              grant_value = {item.grant_value}
                            </span>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs font-semibold tabular-nums text-ink">
                            {formatPoints(item.points_price)} PTS
                            <div className="text-[11px] font-normal text-ink-faint">
                              {item.points_price} 分
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-2">
                              <StatusBadge status={item.status} />
                              <span className="font-mono text-xs text-ink-faint">
                                #{item.sort_order}
                              </span>
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <div className="flex justify-end gap-1.5">
                              <PillButton
                                size="sm"
                                variant="secondary"
                                onClick={() => openEdit(item)}
                              >
                                <Edit3 className="size-3.5" />
                                编辑
                              </PillButton>
                              <PillButton
                                size="sm"
                                variant="danger"
                                disabled={deleteMutation.isPending}
                                onClick={() => {
                                  if (window.confirm(`确定删除商品 ${item.name}？`)) {
                                    deleteMutation.mutate(item.id)
                                  }
                                }}
                              >
                                <Trash2 className="size-3.5" />
                                删除
                              </PillButton>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {productsQuery.data?.items.map((item) => (
                  <Card key={item.id} className="p-4">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-semibold text-ink">{item.name}</span>
                          {item.badge && <Badge tone="amber">{item.badge}</Badge>}
                        </div>
                        <div className="mt-0.5 font-mono text-xs text-ink-faint">{item.code}</div>
                      </div>
                      <StatusBadge status={item.status} />
                    </div>
                    <div className="mt-2.5 flex items-center justify-between font-mono text-xs">
                      <span className="text-ink-muted">
                        {item.product_type} · grant={item.grant_value}
                      </span>
                      <span className="font-semibold text-ink">
                        {formatPoints(item.points_price)} PTS
                      </span>
                    </div>
                    <div className="mt-3 flex justify-end gap-2">
                      <PillButton size="sm" variant="secondary" onClick={() => openEdit(item)}>
                        编辑
                      </PillButton>
                      <PillButton
                        size="sm"
                        variant="danger"
                        onClick={() => {
                          if (window.confirm(`确定删除商品 ${item.name}？`)) {
                            deleteMutation.mutate(item.id)
                          }
                        }}
                      >
                        删除
                      </PillButton>
                    </div>
                  </Card>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {tab === 'orders' && (
        <div className="flex flex-col gap-4">
          <Card className="p-4">
            <form
              className="grid gap-3 sm:grid-cols-12"
              onSubmit={(ev) => {
                ev.preventDefault()
                setOrderPage(1)
                const parsed = Number(orderUserIdInput.trim())
                setOrderUserId(
                  orderUserIdInput.trim() && Number.isInteger(parsed) && parsed > 0
                    ? parsed
                    : undefined,
                )
              }}
            >
              <div className="sm:col-span-4">
                <select
                  aria-label="订单状态"
                  className={ADMIN_SELECT_CLASS}
                  value={orderStatus}
                  onChange={(e) => {
                    setOrderStatus(e.target.value)
                    setOrderPage(1)
                  }}
                >
                  <option value="">全部订单状态</option>
                  <option value="pending">pending</option>
                  <option value="paid">paid</option>
                  <option value="failed">failed</option>
                  <option value="cancelled">cancelled</option>
                  <option value="refunded">refunded</option>
                </select>
              </div>
              <div className="sm:col-span-3">
                <select
                  aria-label="支付渠道"
                  className={ADMIN_SELECT_CLASS}
                  value={orderProvider}
                  onChange={(e) => {
                    setOrderProvider(e.target.value)
                    setOrderPage(1)
                  }}
                >
                  <option value="">全部支付渠道</option>
                  <option value="points">points</option>
                  <option value="mock">mock</option>
                </select>
              </div>
              <div className="sm:col-span-3">
                <Input
                  type="number"
                  min={1}
                  value={orderUserIdInput}
                  onChange={(e) => setOrderUserIdInput(e.target.value)}
                  placeholder="按用户 ID 筛选..."
                />
              </div>
              <div className="sm:col-span-2">
                <PillButton type="submit" className="w-full">
                  筛选
                </PillButton>
              </div>
            </form>
          </Card>

          {ordersQuery.isLoading ? (
            <AdminListSkeleton rows={4} />
          ) : ordersQuery.isError ? (
            <AdminErrorCard
              title="无法加载订单列表"
              message={extractApiError(ordersQuery.error)}
              onRetry={() => ordersQuery.refetch()}
            />
          ) : (ordersQuery.data?.items.length ?? 0) === 0 ? (
            <EmptyState
              icon={<Receipt className="size-5" />}
              code="EMPTY ORDERS"
              title="暂无订单记录"
              description="当前筛选条件下没有任何兑换或支付订单。"
            />
          ) : (
            <>
              <Card className="hidden overflow-hidden p-0 md:block">
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead>
                      <tr className="border-b border-line bg-bg/50 text-xs text-ink-muted">
                        <th className="px-4 py-3 font-medium">订单号</th>
                        <th className="px-4 py-3 font-medium">用户 / 商品</th>
                        <th className="px-4 py-3 font-medium">渠道</th>
                        <th className="px-4 py-3 font-medium">金额 / 积分</th>
                        <th className="px-4 py-3 font-medium">状态</th>
                        <th className="px-4 py-3 font-medium">创建时间</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {ordersQuery.data?.items.map((ord) => (
                        <tr key={ord.id}>
                          <td className="px-4 py-3 font-mono text-xs text-ink">
                            <div>{ord.order_no}</div>
                            {ord.external_trade_no && (
                              <div className="text-[11px] text-ink-faint">
                                ext: {ord.external_trade_no}
                              </div>
                            )}
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                            U#{ord.user_id} · P#{ord.product_id ?? '—'}
                          </td>
                          <td className="px-4 py-3">
                            <Badge tone="neutral">{ord.provider}</Badge>
                          </td>
                          <td className="px-4 py-3 font-mono text-xs tabular-nums text-ink">
                            <div>¥{(ord.amount_cents / 100).toFixed(2)}</div>
                            <div className="text-ink-faint">
                              {formatPoints(ord.points_amount)} PTS
                            </div>
                          </td>
                          <td className="px-4 py-3">
                            <StatusBadge status={ord.status} />
                          </td>
                          <td className="px-4 py-3 font-mono text-xs text-ink-muted">
                            {formatTimeShort(ord.created_at)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>

              <div className="flex flex-col gap-3 md:hidden">
                {ordersQuery.data?.items.map((ord) => (
                  <Card key={ord.id} className="p-4">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 font-mono text-xs font-semibold text-ink truncate">
                        {ord.order_no}
                      </div>
                      <StatusBadge status={ord.status} />
                    </div>
                    <div className="mt-2 flex items-center justify-between text-xs text-ink-muted font-mono">
                      <span>
                        U#{ord.user_id} · {ord.provider}
                      </span>
                      <span className="font-semibold text-ink">
                        {formatPoints(ord.points_amount)} PTS / ¥{(ord.amount_cents / 100).toFixed(2)}
                      </span>
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-ink-faint">
                      {formatTimeShort(ord.created_at)}
                    </div>
                  </Card>
                ))}
              </div>

              <PaginationBar
                page={orderPage}
                size={orderSize}
                total={ordersQuery.data?.total ?? 0}
                onPageChange={setOrderPage}
              />
            </>
          )}
        </div>
      )}

      {/* Product Create/Edit Modal */}
      <AdminModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        eyebrow={editing ? 'EDIT PRODUCT' : 'NEW PRODUCT'}
        title={editing ? `编辑商品 · ${editing.name}` : '新建商品'}
        footer={
          <>
            <PillButton variant="secondary" size="sm" onClick={() => setModalOpen(false)}>
              取消
            </PillButton>
            <PillButton
              size="sm"
              disabled={saveMutation.isPending}
              onClick={() => saveMutation.mutate()}
            >
              {saveMutation.isPending ? '保存中...' : '保存商品'}
            </PillButton>
          </>
        }
      >
        <div className="flex flex-col gap-3.5">
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="商品编码 (code)" required />
              <Input
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder="例如 vip1_month"
              />
            </div>
            <div>
              <FieldLabel label="商品名称" required />
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="例如 VIP1 月卡"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="商品类型 (product_type)" required />
              <select
                className={ADMIN_SELECT_CLASS}
                value={productType}
                onChange={(e) => setProductType(e.target.value as ProductType)}
              >
                <option value="vip">vip (会员等级)</option>
                <option value="slot">slot (永久车位)</option>
                {editing && productType === 'membership' && (
                  <option value="membership">membership (历史账号续期)</option>
                )}
                <option value="pack">pack (积分包)</option>
              </select>
            </div>
            <div>
              <FieldLabel label="发放数值 (grant_value)" hint=">= 1" required />
              <Input
                type="number"
                min={1}
                value={grantValue}
                onChange={(e) => setGrantValue(e.target.value)}
              />
            </div>
          </div>
          <p className="-mt-1.5 text-[11px] text-ink-muted">
            类型语义：{GRANT_VALUE_HINT[productType]}
          </p>

          {productType === 'vip' && (
            <div>
              <FieldLabel
                label="目标会员等级 (target_vip_level)"
                hint="与发放天数解耦，购买时直接授予对应等级"
              />
              <select
                className={ADMIN_SELECT_CLASS}
                value={targetVipLevel}
                onChange={(e) => setTargetVipLevel(e.target.value)}
              >
                <option value="1">1 · PRO · 黄金会员</option>
                <option value="2">2 · SUPREME · 至尊会员</option>
              </select>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="积分价格 (points_price, 分)" hint=">= 0" required />
              <Input
                type="number"
                min={0}
                value={pointsPrice}
                onChange={(e) => setPointsPrice(e.target.value)}
              />
              {Number.isInteger(priceNum) && priceNum >= 0 && (
                <p className="mt-1 font-mono text-[11px] text-ink-muted">
                  售价：{formatPoints(priceNum)} PTS
                </p>
              )}
            </div>
            <div>
              <FieldLabel label="角标 (badge)" />
              <Input
                maxLength={32}
                value={badge}
                onChange={(e) => setBadge(e.target.value)}
                placeholder="例如 HOT / 推荐"
              />
            </div>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <FieldLabel label="排序权重 (sort_order)" />
              <Input
                type="number"
                value={sortOrder}
                onChange={(e) => setSortOrder(e.target.value)}
              />
            </div>
            <div>
              <FieldLabel label="状态" />
              <select
                className={ADMIN_SELECT_CLASS}
                value={status}
                onChange={(e) => setStatus(e.target.value as 'enabled' | 'disabled')}
              >
                <option value="enabled">enabled (上架)</option>
                <option value="disabled">disabled (下架)</option>
              </select>
            </div>
          </div>

          <div>
            <FieldLabel label="商品描述" />
            <textarea
              rows={2}
              className={ADMIN_TEXTAREA_CLASS}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="展示在积分商城的商品说明..."
            />
          </div>
        </div>
      </AdminModal>
    </>
  )
}
