import type { PasskeyItemOut } from '../../api/types'

interface PasskeysSectionProps {
  passkeys: PasskeyItemOut[]
  passkeyName: string
  busy: boolean
  onPasskeyNameChange: (value: string) => void
  onRegisterPasskey: () => void
  onRequestDeletePasskey: (id: string, name: string) => void
}

export function PasskeysSection({
  passkeys,
  passkeyName,
  busy,
  onPasskeyNameChange,
  onRegisterPasskey,
  onRequestDeletePasskey,
}: PasskeysSectionProps) {
  return (
    <section className="card space-y-4">
      <header>
        <h2 className="text-base font-semibold">Passkey (sem senha)</h2>
        <p className="text-xs text-slate-500">
          Use sua digital, face ou chave física para entrar direto ou como segundo fator.
        </p>
      </header>

      {passkeys.length > 0 && (
        <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
          {passkeys.map((pk) => (
            <li
              key={pk.id}
              className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm"
            >
              <div>
                <p className="font-medium text-slate-800">{pk.name}</p>
                <p className="text-xs text-slate-500">
                  Criada em {new Date(pk.created_at).toLocaleDateString('pt-BR')}
                  {pk.last_used_at
                    ? ` · Último uso: ${new Date(pk.last_used_at).toLocaleString('pt-BR')}`
                    : ' · Nunca usada'}
                </p>
              </div>
              <button
                type="button"
                onClick={() => onRequestDeletePasskey(pk.id, pk.name)}
                disabled={busy}
                className="btn-ghost text-xs text-red-600 hover:bg-red-50"
              >
                Remover
              </button>
            </li>
          ))}
        </ul>
      )}

      <div className="flex flex-col gap-2 sm:flex-row">
        <input
          type="text"
          placeholder="Nome do dispositivo (ex.: MacBook, iPhone)"
          maxLength={100}
          value={passkeyName}
          onChange={(e) => onPasskeyNameChange(e.target.value)}
          aria-label="Nome da passkey"
          className="input sm:flex-1"
        />
        <button
          type="button"
          onClick={onRegisterPasskey}
          disabled={busy}
          className="btn-primary w-full sm:w-auto"
        >
          {busy ? 'Aguardando autenticador…' : 'Registrar passkey'}
        </button>
      </div>
    </section>
  )
}
