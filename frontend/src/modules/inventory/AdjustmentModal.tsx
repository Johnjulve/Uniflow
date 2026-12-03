import React, { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AlertCircle, Scale, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import { useAuth } from '@/modules/auth/useAuth'
import { fetchStockBalances, StockAdjustmentError } from './api'
import type { AdjustmentCategory, Location, StockAdjustmentPayload, StockBalance, StockQuantityPayload } from './types'

type Mode = 'SALE' | 'STOCK_IN' | 'COUNT'
const PENDING_KEY = 'uniflow_pending_inventory_quantity'
const categories: { value: AdjustmentCategory; label: string }[] = [
  { value: 'AUDIT', label: 'Cycle count discrepancy' },
  { value: 'DAMAGED', label: 'Damaged / broken units' },
  { value: 'INTERNAL_USE', label: 'Internal use' },
  { value: 'EXPIRED', label: 'Expired / spoiled units' },
  { value: 'OPENING', label: 'Opening inventory balance' },
  { value: 'OTHER', label: 'Other reason' },
]

function readPending(key: string): StockQuantityPayload | null {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return null
    const value: unknown = JSON.parse(raw)
    if (!value || typeof value !== 'object') return null
    const p = value as Record<string, unknown>
    if (typeof p.product === 'string' && typeof p.location === 'string' &&
        (p.operation === 'SALE' || p.operation === 'STOCK_IN') &&
        typeof p.quantity === 'string' && typeof p.client_operation_id === 'string' &&
        (p.reason === undefined || typeof p.reason === 'string')) return p as unknown as StockQuantityPayload
  } catch { /* Access to storage may be disabled. */ }
  return null
}

interface AdjustmentModalProps {
  isOpen: boolean
  onClose: () => void
  onSave: (payload: StockAdjustmentPayload) => Promise<void>
  selectedBalance: StockBalance | null
  locations: Location[]
  availableProducts?: Array<{ id: string; sku: string; name: string; unit_of_measure: string }>
}

export function AdjustmentModal({ isOpen, onClose, onSave, selectedBalance, locations, availableProducts = [] }: AdjustmentModalProps) {
  const { user } = useAuth()
  const pendingKey = `${PENDING_KEY}:${user?.id ?? 'unknown'}`
  const [pending, setPending] = useState<StockQuantityPayload | null>(() => readPending(pendingKey))
  const [mode, setMode] = useState<Mode>(() => readPending(pendingKey)?.operation ?? 'SALE')
  const [productChoice, setProductChoice] = useState(() => readPending(pendingKey)?.product ?? selectedBalance?.product ?? '')
  const [locationChoice, setLocationChoice] = useState(() => readPending(pendingKey)?.location ?? selectedBalance?.location ?? '')
  const [enteredQty, setEnteredQty] = useState<string | null>(() => readPending(pendingKey)?.quantity ?? null)
  const [category, setCategory] = useState<AdjustmentCategory>('AUDIT')
  const [reason, setReason] = useState(() => readPending(pendingKey)?.reason ?? '')
  const [error, setError] = useState<string | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const selectedProductId = productChoice || availableProducts[0]?.id || ''
  const locationId = locationChoice || locations[0]?.id || ''
  const activeProduct = selectedBalance?.product === selectedProductId
    ? { id: selectedBalance.product, sku: selectedBalance.product_sku, name: selectedBalance.product_name, unit_of_measure: selectedBalance.unit_of_measure }
    : availableProducts.find((p) => p.id === selectedProductId)
  const balanceQuery = useQuery({
    queryKey: ['inventory', 'adjustment-balance', selectedProductId, locationId],
    queryFn: () => fetchStockBalances({ product: selectedProductId, location: locationId }),
    enabled: isOpen && Boolean(selectedProductId && locationId),
    staleTime: 0, refetchOnMount: 'always', refetchOnWindowFocus: false, refetchOnReconnect: false,
  })
  const balanceReady = Boolean(selectedProductId && locationId && balanceQuery.isSuccess && !balanceQuery.isFetching && !balanceQuery.isError)
  const balance = balanceQuery.data?.results.find((b) => b.product === selectedProductId && b.location === locationId)
  const current = balance ? Number(balance.current_quantity) : 0
  const unit = activeProduct?.unit_of_measure || 'units'
  const qty = enteredQty ?? (mode === 'COUNT' && balanceReady ? balance?.current_quantity ?? '0.00' : '')
  const value = Number(qty)
  const validQty = qty.trim() !== '' && Number.isFinite(value) && value >= 0 && /^\d{1,10}(\.\d{1,2})?$/.test(qty)
  const delta = mode === 'COUNT' ? value - current : mode === 'SALE' ? -value : value
  const projected = current + delta
  const canSubmit = balanceReady && validQty && (mode === 'COUNT' ? delta !== 0 : value > 0) &&
    (mode !== 'SALE' || projected >= 0) && projected <= 9999999999.99 &&
    (mode !== 'COUNT' || category !== 'OTHER' || Boolean(reason.trim()))
  const locked = isSubmitting || Boolean(pending)

  const reset = () => { setEnteredQty(null); setCategory('AUDIT'); setReason(''); setError(null) }
  const clearPending = () => {
    localStorage.removeItem(pendingKey)
    setPending(null)
  }
  const executeSubmit = async () => {
    if (!pending && !canSubmit) { setError('Check the selected balance, quantity, and reason before continuing.'); return }
    try {
      const saved = localStorage.getItem(pendingKey)
      if ((pending && saved !== JSON.stringify(pending)) || (!pending && saved)) {
        setError('A saved request changed in another tab. Close and reopen this window before continuing.')
        return
      }
    } catch { setError('Could not check saved retry information in this browser.'); return }
    let payload: StockAdjustmentPayload
    if (pending) {
      payload = pending
    } else if (mode === 'COUNT') {
      payload = { product: selectedProductId, location: locationId, counted_quantity: qty, reason_category: category, reason: reason.trim() }
    } else {
      if (!user?.id || !globalThis.crypto?.randomUUID) { setError('A signed-in account and secure connection are required to record this operation safely.'); return }
      const quantityPayload: StockQuantityPayload = { product: selectedProductId, location: locationId, operation: mode, quantity: qty, client_operation_id: crypto.randomUUID(), reason: reason.trim() }
      try {
        if (localStorage.getItem(pendingKey)) { setError('A saved request already exists in this browser. Close and reopen this window to resolve it first.'); return }
        localStorage.setItem(pendingKey, JSON.stringify(quantityPayload))
      }
      catch { setError('Could not save retry information in this browser. Enable local storage before continuing.'); return }
      setPending(quantityPayload)
      payload = quantityPayload
    }
    try {
      await onSave(payload)
      if ('operation' in payload) clearPending()
      onClose()
    } catch (err) {
      if ('operation' in payload && !pending && err instanceof StockAdjustmentError && !err.outcomeUnknown) {
        try { clearPending() } catch { /* Keeping the retry record is safer than losing it. */ }
      }
      setError(err instanceof Error ? err.message : 'Failed to record stock change')
    }
  }
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!user?.id) { setError('A signed-in account is required.'); return }
    if (!navigator.locks && (pending || mode !== 'COUNT')) { setError('Recording sales or stock additions requires HTTPS or localhost and a browser supporting secure tab coordination.'); return }
    setIsSubmitting(true)
    try {
      if (!navigator.locks) { await executeSubmit(); return }
      await navigator.locks.request(`uniflow-stock:${user.id}`, { ifAvailable: true }, async (lock) => {
        if (!lock) { setError('Another stock change is being processed in another tab. Try again after it finishes.'); return }
        await executeSubmit()
      })
    } catch { setError('Could not coordinate this stock change between browser tabs.') }
    finally { setIsSubmitting(false) }
  }
  const discardPending = async () => {
    if (!user?.id || !navigator.locks || !pending) return
    if (!window.confirm('Check the stock movement history first. Discarding this retry could cause a duplicate if you record the same change again. Discard it?')) return
    setIsSubmitting(true)
    try {
      await navigator.locks.request(`uniflow-stock:${user.id}`, { ifAvailable: true }, async (lock) => {
        if (!lock) { setError('Another tab is processing this stock change. Try again after it finishes.'); return }
        if (localStorage.getItem(pendingKey) !== JSON.stringify(pending)) { setError('The saved request changed in another tab. Reopen this window.'); return }
        clearPending(); setProductChoice(selectedBalance?.product ?? ''); setLocationChoice(selectedBalance?.location ?? ''); reset()
      })
    } catch { setError('Could not clear the saved retry in this browser.') }
    finally { setIsSubmitting(false) }
  }
  if (!isOpen) return null

  const label = mode === 'SALE' ? 'Quantity sold' : mode === 'STOCK_IN' ? 'Quantity added' : 'Physical count'
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4 backdrop-blur-xs">
      <Card role="dialog" aria-modal="true" aria-labelledby="stock-change-title" className="max-h-[90vh] w-full max-w-xl overflow-y-auto bg-white shadow-xl">
        <CardHeader className="flex flex-row items-start justify-between border-b border-slate-100 pb-4">
          <div className="flex items-center gap-3"><div className="rounded-lg bg-blue-100 p-2 text-blue-700"><Scale className="h-4 w-4" /></div><div><CardTitle id="stock-change-title" className="text-lg">Record stock change</CardTitle><p className="mt-1 text-xs text-slate-500">Choose what happened, then enter the quantity.</p></div></div>
          <Button type="button" variant="ghost" size="sm" aria-label="Close" disabled={isSubmitting} onClick={onClose}><X className="h-4 w-4" /></Button>
        </CardHeader>
        <form onSubmit={submit}>
          <CardContent className="space-y-5 pt-4">
            {pending && <div role="status" className="space-y-2 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900"><p><strong>Stock change awaiting confirmation.</strong> Retry this same request to check its result safely. The retry is saved for your account in this browser.</p><Button type="button" variant="outline" size="sm" disabled={isSubmitting} onClick={() => void discardPending()}>Discard retry after checking history</Button></div>}
            {error && <div role="alert" className="flex gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700"><AlertCircle className="h-4 w-4 shrink-0" />{error}</div>}
            <fieldset disabled={locked} className="space-y-2"><legend className="text-xs font-semibold text-slate-700">What would you like to record?</legend><div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {([{ value: 'SALE', title: 'Record sale', detail: 'Subtract sold units' }, { value: 'STOCK_IN', title: 'Add stock', detail: 'Add units on hand' }, { value: 'COUNT', title: 'Physical count', detail: 'Set counted balance' }] as const).map((option) => <label key={option.value} className={`cursor-pointer rounded-lg border p-3 text-left ${mode === option.value ? 'border-blue-600 bg-blue-50 text-blue-900' : 'border-slate-200 bg-white text-slate-700'}`}><input className="mr-2 accent-blue-600" type="radio" name="stock-mode" value={option.value} checked={mode === option.value} onChange={() => { setMode(option.value); reset() }} /><span className="text-sm font-semibold">{option.title}</span><span className="mt-1 block text-xs text-slate-500">{option.detail}</span></label>)}
            </div></fieldset>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1"><label className="text-xs font-semibold text-slate-700" htmlFor="adj-product">Product</label>{selectedBalance && !pending && selectedBalance.product === selectedProductId ? <div id="adj-product" className="rounded-lg border border-slate-200 p-2.5 text-sm">{selectedBalance.product_sku} — {selectedBalance.product_name}</div> : <select id="adj-product" value={selectedProductId} disabled={locked} onChange={(e) => { setProductChoice(e.target.value); reset() }} className="h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm" required>{pending && !availableProducts.some((p) => p.id === pending.product) && <option value={pending.product}>{pending.product}</option>}{availableProducts.map((p) => <option key={p.id} value={p.id}>{p.sku} — {p.name}</option>)}</select>}</div>
              <div className="space-y-1"><label className="text-xs font-semibold text-slate-700" htmlFor="adj-loc">Warehouse</label><select id="adj-loc" value={locationId} disabled={locked} onChange={(e) => { setLocationChoice(e.target.value); reset() }} className="h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm" required>{pending && !locations.some((l) => l.id === pending.location) && <option value={pending.location}>{pending.location}</option>}{locations.map((loc) => <option key={loc.id} value={loc.id}>{loc.code} — {loc.name}</option>)}</select></div>
            </div>
            {balanceQuery.isError && <div role="alert" className="flex items-center justify-between gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700"><span>Could not load the selected stock balance.</span><Button type="button" variant="outline" size="sm" onClick={() => void balanceQuery.refetch()}>Retry</Button></div>}
            <div className="grid gap-3 rounded-lg border border-slate-200 bg-slate-50 p-4 sm:grid-cols-2"><div><p className="text-xs text-slate-500">Current on hand</p><p className="mt-1 font-semibold text-slate-900">{balanceReady ? `${current.toFixed(2)} ${unit}` : !selectedProductId || !locationId ? 'Select a product and warehouse' : balanceQuery.isError ? 'Unavailable' : 'Loading...'}</p></div><div><p className="text-xs text-slate-500">Expected after {mode === 'COUNT' ? 'count' : mode === 'SALE' ? 'sale' : 'addition'}</p><p className="mt-1 font-semibold text-slate-900">{pending ? 'Confirm the saved request' : balanceReady && validQty ? `${projected.toFixed(2)} ${unit}` : '—'}</p></div></div>
            <div className="space-y-1"><label htmlFor="adj-qty" className="text-xs font-semibold text-slate-700">{label} *</label><Input id="adj-qty" type="number" min={mode === 'COUNT' ? '0' : '0.01'} step="0.01" value={qty} onChange={(e) => setEnteredQty(e.target.value)} disabled={locked || !balanceReady} required /><p className="text-xs text-slate-500">{mode === 'COUNT' ? 'Enter the total counted in this warehouse.' : mode === 'SALE' ? 'Enter how many units were sold. The current selling price is recorded for revenue.' : 'Enter how many units to add. This does not create a purchase receipt.'}</p>{balanceReady && validQty && mode === 'SALE' && projected < 0 && <p role="alert" className="text-xs text-red-700">Quantity sold exceeds the available stock.</p>}</div>
            {mode === 'COUNT' && <div className="space-y-1"><label className="text-xs font-semibold text-slate-700" htmlFor="adj-category">Reason *</label><select id="adj-category" value={category} onChange={(e) => setCategory(e.target.value as AdjustmentCategory)} disabled={locked} className="h-10 w-full rounded-lg border border-slate-300 bg-white px-3 text-sm">{categories.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}</select><p className="text-xs text-slate-500">{balanceReady && validQty ? `Adjustment: ${delta > 0 ? '+' : ''}${delta.toFixed(2)} ${unit}` : 'Enter a count to see the adjustment.'}</p></div>}
            <div className="space-y-1"><label htmlFor="adj-reason" className="text-xs font-semibold text-slate-700">Note {mode === 'COUNT' && category === 'OTHER' ? '*' : '(optional)'}</label><Input id="adj-reason" value={reason} onChange={(e) => setReason(e.target.value)} disabled={locked} maxLength={255} required={mode === 'COUNT' && category === 'OTHER'} placeholder="Add a note about this stock change" /></div>
          </CardContent>
          <CardFooter className="flex justify-end gap-2 border-t border-slate-100 pt-4"><Button type="button" variant="outline" onClick={onClose} disabled={isSubmitting}>Close</Button><Button type="submit" disabled={isSubmitting || (!pending && !canSubmit)}>{isSubmitting ? 'Recording...' : pending ? 'Retry stock change' : mode === 'SALE' ? 'Record sale' : mode === 'STOCK_IN' ? 'Add stock' : 'Save count'}</Button></CardFooter>
        </form>
      </Card>
    </div>
  )
}
