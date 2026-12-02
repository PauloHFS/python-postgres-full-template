import { useMutation, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { BillingApi } from '../../api/endpoints'
import { queryKeys, useAppConfigQuery, useOrgBillingQuery } from '../../api/queries'
import type { BillingCheckoutOut, BillingType } from '../../api/types'
import { humanizeError } from '../../lib/errors'
import { Can } from '../../lib/permissions'
import { Alert } from '../ui/Alert'
import { Badge } from '../ui/Badge'
import { ConfirmDialog } from '../ui/ConfirmDialog'

interface BillingSectionProps {
  orgId: string
  orgName: string
}

const BILLING_TYPE_OPTIONS: Array<{ value: BillingType; label: string }> = [
  { value: 'UNDEFINED', label: 'Cliente escolhe no link Asaas (PIX / Cartão / Boleto)' },
  { value: 'PIX', label: 'PIX' },
  { value: 'CREDIT_CARD', label: 'Cartão de Crédito' },
  { value: 'BOLETO', label: 'Boleto' },
]

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) {
    return `${Math.max(1, Math.round(bytes / 1024))} KB`
  }
  if (bytes < 1024 * 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  }
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`
}

function formatBrlCents(cents: number): string {
  if (cents <= 0) return 'Grátis'
  return (cents / 100).toLocaleString('pt-BR', {
    style: 'currency',
    currency: 'BRL',
  })
}

function QuotaBar({
  label,
  used,
  max,
  pct,
}: {
  label: string
  used: string
  max: string
  pct: number
}) {
  return (
    <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3 space-y-2">
      <div className="flex items-center justify-between text-xs text-slate-600">
        <span className="font-medium text-slate-800">{label}</span>
        <span>
          {used} / {max}
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
        <div
          className="h-full rounded-full bg-brand-600 transition-all"
          style={{ width: `${Math.min(100, Math.max(0, pct))}%` }}
        />
      </div>
    </div>
  )
}

export function BillingSection({ orgId, orgName }: BillingSectionProps) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const configQuery = useAppConfigQuery()
  const billingQuery = useOrgBillingQuery(orgId)

  const [selectedPlan, setSelectedPlan] = useState('')
  const [billingType, setBillingType] = useState<BillingType>('UNDEFINED')
  const [cpfCnpj, setCpfCnpj] = useState('')
  const [checkoutResult, setCheckoutResult] = useState<BillingCheckoutOut | null>(null)
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)

  useEffect(() => {
    const billing = billingQuery.data
    if (!billing) return
    const paidPlan = billing.available_plans.find((p) => p.code !== 'free')
    setSelectedPlan(paidPlan?.code ?? billing.plan_code)
    setCheckoutResult(null)
    setNotice(null)
    setErr(null)
  }, [billingQuery.data])

  const checkoutMutation = useMutation({
    mutationFn: () =>
      BillingApi.checkout(orgId, {
        plan_code: selectedPlan,
        billing_type: billingType,
        cpf_cnpj: cpfCnpj.trim() || null,
      }),
    onSuccess: (res) => {
      setErr(null)
      setCheckoutResult(res)
      setNotice(`Assinatura ${res.plan_code} iniciada (${res.status}).`)
      void queryClient.invalidateQueries({ queryKey: queryKeys.billing.org(orgId) })
    },
    onError: (e) => {
      setNotice(null)
      setErr(humanizeError(e))
    },
  })

  const cancelMutation = useMutation({
    mutationFn: () => BillingApi.cancel(orgId),
    onSuccess: () => {
      setConfirmCancel(false)
      setErr(null)
      setNotice('Cancelamento agendado para o fim do período atual.')
      void queryClient.invalidateQueries({ queryKey: queryKeys.billing.org(orgId) })
    },
    onError: (e) => {
      setConfirmCancel(false)
      setNotice(null)
      setErr(humanizeError(e))
    },
  })

  function handleCheckoutSubmit(e: FormEvent) {
    e.preventDefault()
    if (!selectedPlan) return
    setErr(null)
    setNotice(null)
    checkoutMutation.mutate()
  }

  const billing = billingQuery.data
  const billingEnabled = configQuery.data?.billing_enabled ?? false

  return (
    <section className="card space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-medium">{t('billing.title')}</h2>
          <p className="mt-1 text-sm text-slate-600">{t('billing.subtitle')}</p>
        </div>
        {billing && (
          <div className="flex items-center gap-2">
            <Badge variant={billing.status === 'active' ? 'success' : 'warning'}>
              {billing.plan_name} ({billing.status})
            </Badge>
            {billing.cancel_at_period_end && (
              <Badge variant="warning">Cancela ao fim do ciclo</Badge>
            )}
          </div>
        )}
      </div>

      {err && <Alert variant="error">{err}</Alert>}
      {notice && <Alert variant="success">{notice}</Alert>}
      {checkoutResult?.invoice_url && (
        <Alert variant="info">
          Cobrança gerada no Asaas:{' '}
          <a
            href={checkoutResult.invoice_url}
            target="_blank"
            rel="noopener noreferrer"
            className="font-medium underline"
          >
            Abrir fatura / concluir pagamento
          </a>
        </Alert>
      )}

      {billingQuery.isLoading && <p className="text-sm text-slate-500">{t('common.loading')}</p>}
      {billingQuery.isError && <Alert variant="error">{humanizeError(billingQuery.error)}</Alert>}

      {billing && (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <QuotaBar
              label={t('billing.membersQuota')}
              used={String(billing.usage.members)}
              max={String(billing.max_members)}
              pct={
                billing.max_members > 0
                  ? Math.min(100, Math.round((billing.usage.members / billing.max_members) * 100))
                  : 0
              }
            />
            <QuotaBar
              label={t('billing.apiKeysQuota')}
              used={String(billing.usage.api_keys)}
              max={String(billing.max_api_keys)}
              pct={
                billing.max_api_keys > 0
                  ? Math.min(100, Math.round((billing.usage.api_keys / billing.max_api_keys) * 100))
                  : 0
              }
            />
            <QuotaBar
              label={t('billing.storageQuota')}
              used={formatBytes(billing.usage.storage_bytes)}
              max={formatBytes(billing.max_storage_bytes)}
              pct={
                billing.max_storage_bytes > 0
                  ? Math.min(
                      100,
                      Math.round((billing.usage.storage_bytes / billing.max_storage_bytes) * 100),
                    )
                  : 0
              }
            />
          </div>

          {!billingEnabled ? (
            <Alert variant="info">{t('billing.disabledNotice')}</Alert>
          ) : (
            <Can action="update" resource="billing" entity={{ org_id: orgId }}>
              <form
                onSubmit={handleCheckoutSubmit}
                className="space-y-4 border-t border-slate-200 pt-4"
              >
                <div className="grid gap-3 sm:grid-cols-3">
                  <div>
                    <label htmlFor="billing-plan" className="block text-sm text-slate-700">
                      Plano
                    </label>
                    <select
                      id="billing-plan"
                      value={selectedPlan}
                      onChange={(e) => setSelectedPlan(e.target.value)}
                      className="input mt-1"
                    >
                      {billing.available_plans
                        .filter((p) => p.code !== 'free')
                        .map((plan) => (
                          <option key={plan.code} value={plan.code}>
                            {plan.name} — {formatBrlCents(plan.price_brl_cents)}
                          </option>
                        ))}
                    </select>
                  </div>

                  <div>
                    <label htmlFor="billing-type" className="block text-sm text-slate-700">
                      Forma de pagamento (Asaas)
                    </label>
                    <select
                      id="billing-type"
                      value={billingType}
                      onChange={(e) => setBillingType(e.target.value as BillingType)}
                      className="input mt-1"
                    >
                      {BILLING_TYPE_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label htmlFor="billing-cpf-cnpj" className="block text-sm text-slate-700">
                      CPF/CNPJ (opcional)
                    </label>
                    <input
                      id="billing-cpf-cnpj"
                      type="text"
                      value={cpfCnpj}
                      onChange={(e) => setCpfCnpj(e.target.value)}
                      placeholder="Somente dígitos"
                      maxLength={18}
                      className="input mt-1"
                    />
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-3">
                  <button
                    type="submit"
                    disabled={checkoutMutation.isPending || !selectedPlan}
                    className="btn-primary"
                  >
                    {checkoutMutation.isPending ? 'Processando…' : t('billing.upgradeButton')}
                  </button>

                  {billing.status === 'active' &&
                    billing.plan_code !== 'free' &&
                    !billing.cancel_at_period_end && (
                      <button
                        type="button"
                        onClick={() => setConfirmCancel(true)}
                        className="btn-secondary text-rose-700 hover:bg-rose-50"
                      >
                        {t('billing.cancelButton')}
                      </button>
                    )}
                </div>
              </form>
            </Can>
          )}
        </>
      )}

      <ConfirmDialog
        open={confirmCancel}
        title={t('billing.cancelButton')}
        description={`Cancelar a assinatura da organização "${orgName}" ao final do período atual?`}
        confirmLabel={t('common.confirm')}
        destructive
        loading={cancelMutation.isPending}
        onCancel={() => setConfirmCancel(false)}
        onConfirm={() => cancelMutation.mutate()}
      />
    </section>
  )
}
