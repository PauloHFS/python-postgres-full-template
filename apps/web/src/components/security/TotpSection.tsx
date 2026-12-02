import type { FormEvent } from 'react'

import { Alert } from '../ui/Alert'
import { Badge } from '../ui/Badge'

type CopyStatus = 'idle' | 'copied' | 'failed'
type Stage = 'idle' | 'scanning' | 'enabled'

interface TotpSectionProps {
  stage: Stage
  totpEnabled: boolean
  busy: boolean
  secret: string
  qrDataUrl: string
  code: string
  error: string | null
  recoveryRemaining: number
  recoveryCodes: string[]
  copyStatus: CopyStatus
  savedCodes: boolean
  onCodeChange: (value: string) => void
  onStartTotp: () => void
  onConfirmTotp: (e: FormEvent) => void
  onCopyCodes: () => void
  onDownloadCodes: () => void
  onSavedCodesChange: (saved: boolean) => void
  onRequestRegenerate: () => void
  onRequestReconfigure: () => void
  onRequestDisable: () => void
}

export function TotpSection({
  stage,
  totpEnabled,
  busy,
  secret,
  qrDataUrl,
  code,
  error,
  recoveryRemaining,
  recoveryCodes,
  copyStatus,
  savedCodes,
  onCodeChange,
  onStartTotp,
  onConfirmTotp,
  onCopyCodes,
  onDownloadCodes,
  onSavedCodesChange,
  onRequestRegenerate,
  onRequestReconfigure,
  onRequestDisable,
}: TotpSectionProps) {
  return (
    <section className="card space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-semibold">Autenticador (TOTP)</h2>
        {(stage === 'enabled' || totpEnabled) && <Badge variant="success">Ativado ✓</Badge>}
      </header>

      {stage === 'idle' && (
        <button
          type="button"
          onClick={onStartTotp}
          disabled={busy}
          className="btn-primary w-full sm:w-auto"
        >
          {busy ? 'Gerando…' : 'Configurar TOTP'}
        </button>
      )}

      {stage === 'scanning' && (
        <div className="space-y-4">
          <p className="text-sm text-slate-600">
            Escaneie o QR no app (Google Authenticator, 1Password, etc).
          </p>
          <div className="flex flex-col items-center gap-3">
            {qrDataUrl && (
              <img
                src={qrDataUrl}
                alt="QR code para configurar o autenticador"
                width={240}
                height={240}
                className="h-auto w-full max-w-[240px] rounded border"
              />
            )}
            <details className="w-full text-xs text-slate-500">
              <summary className="min-h-12 cursor-pointer py-3">
                Não consegue escanear? Digite manualmente.
              </summary>
              <code className="mt-2 block break-all rounded bg-slate-100 p-2">{secret}</code>
            </details>
          </div>
          <form onSubmit={onConfirmTotp} className="flex flex-col gap-2 sm:flex-row">
            <div className="space-y-1 sm:flex-1">
              <label htmlFor="totp-code" className="block text-sm text-slate-700">
                Código de verificação
              </label>
              <input
                id="totp-code"
                type="text"
                inputMode="numeric"
                pattern="[0-9]{6}"
                maxLength={6}
                autoComplete="one-time-code"
                placeholder="123456"
                required
                value={code}
                onChange={(e) => onCodeChange(e.target.value)}
                aria-invalid={error !== null}
                aria-describedby={error ? 'totp-code-hint page-error' : 'totp-code-hint'}
                className="input"
              />
              <p id="totp-code-hint" className="text-xs text-slate-500">
                Digite o código de 6 dígitos gerado pelo app.
              </p>
            </div>
            <button
              type="submit"
              disabled={busy || code.length !== 6}
              className="btn-primary self-end sm:self-auto"
            >
              Ativar
            </button>
          </form>
        </div>
      )}

      {stage === 'enabled' && (
        <div className="space-y-4">
          <p className="text-sm text-slate-600">
            Códigos de recuperação disponíveis:{' '}
            <span className="font-semibold text-slate-900">{recoveryRemaining}</span>
          </p>

          {recoveryCodes.length > 0 && (
            <div className="space-y-3">
              <p className="text-sm text-slate-600">
                Estes códigos serão exibidos apenas uma vez. Baixe ou copie antes de sair desta
                página. Cada um serve uma única vez.
              </p>
              <p className="text-sm font-medium">Seus códigos de recuperação</p>
              <pre className="grid grid-cols-1 gap-1 rounded bg-slate-100 p-3 font-mono text-xs sm:grid-cols-2">
                {recoveryCodes.map((c) => (
                  <code key={c} className="break-all">
                    {c}
                  </code>
                ))}
              </pre>
              <div className="flex flex-col gap-2 sm:flex-row">
                <button type="button" onClick={onCopyCodes} className="btn-ghost w-full sm:w-auto">
                  Copiar códigos
                </button>
                <button
                  type="button"
                  onClick={onDownloadCodes}
                  className="btn-ghost w-full sm:w-auto"
                >
                  Baixar .txt
                </button>
              </div>
              {copyStatus === 'copied' && <Alert variant="success">Códigos copiados.</Alert>}
              {copyStatus === 'failed' && (
                <Alert variant="error">Não foi possível copiar. Use “Baixar .txt”.</Alert>
              )}
              <label className="flex min-h-12 items-center gap-2 text-sm text-slate-700">
                <input
                  type="checkbox"
                  checked={savedCodes}
                  onChange={(e) => onSavedCodesChange(e.target.checked)}
                  className="h-5 w-5 rounded border-slate-300"
                />
                <span>Salvei os códigos em um local seguro.</span>
              </label>
              {savedCodes && (
                <Alert variant="success">Tudo certo. Você pode fechar esta página.</Alert>
              )}
            </div>
          )}

          <div className="flex flex-wrap gap-2 pt-2">
            <button
              type="button"
              onClick={onRequestRegenerate}
              disabled={busy}
              className="btn-ghost"
            >
              Gerar novos códigos
            </button>
            <button
              type="button"
              onClick={onRequestReconfigure}
              disabled={busy}
              className="btn-ghost"
            >
              Reconfigurar TOTP
            </button>
            <button
              type="button"
              onClick={onRequestDisable}
              disabled={busy}
              className="btn-ghost text-red-600 hover:bg-red-50"
            >
              Desativar TOTP
            </button>
          </div>
        </div>
      )}
    </section>
  )
}
