interface PrivacyDangerZoneProps {
  exportBusy: boolean
  deleteDisabled: boolean
  onExportMyData: () => void
  onRequestDeleteAccount: () => void
}

export function PrivacyDangerZone({
  exportBusy,
  deleteDisabled,
  onExportMyData,
  onRequestDeleteAccount,
}: PrivacyDangerZoneProps) {
  return (
    <>
      <section className="card space-y-3">
        <header>
          <h2 className="text-base font-semibold">Privacidade e dados (LGPD)</h2>
          <p className="text-xs text-slate-500">
            Baixe uma cópia estruturada em JSON dos seus dados de perfil, organizações, sessões e
            passkeys.
          </p>
        </header>
        <button type="button" onClick={onExportMyData} disabled={exportBusy} className="btn-ghost">
          {exportBusy ? 'Exportando…' : 'Exportar meus dados (JSON)'}
        </button>
      </section>

      <section className="card space-y-3 border-red-200">
        <header>
          <h2 className="text-base font-semibold text-red-700">Zona de perigo</h2>
          <p className="text-xs text-slate-500">
            Exclui permanentemente seus dados pessoais, sessões e credenciais 2FA (exige confirmação
            de senha).
          </p>
        </header>
        <button
          type="button"
          onClick={onRequestDeleteAccount}
          disabled={deleteDisabled}
          className="btn-ghost text-red-600 ring-red-200 hover:bg-red-50"
        >
          Excluir minha conta
        </button>
      </section>
    </>
  )
}
