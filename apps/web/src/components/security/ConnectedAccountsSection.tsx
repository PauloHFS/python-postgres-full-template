import type { IdentityOut, OAuthProviderOut } from '../../api/types'

interface ConnectedAccountsSectionProps {
  identities: IdentityOut[]
  availableProviders: OAuthProviderOut[]
  busy: boolean
  onUnlink: (identity: IdentityOut) => void
}

const PROVIDER_LABELS: Record<string, string> = {
  google: 'Google',
  github: 'GitHub',
  oidc: 'SSO corporativo',
}

export function ConnectedAccountsSection({
  identities,
  availableProviders,
  busy,
  onUnlink,
}: ConnectedAccountsSectionProps) {
  if (identities.length === 0 && availableProviders.length === 0) {
    return null
  }

  const linkedProviders = new Set(identities.map((i) => i.provider))
  const unlinked = availableProviders.filter((p) => !linkedProviders.has(p.slug))

  return (
    <section className="card space-y-4">
      <header>
        <h2 className="text-base font-semibold">Contas conectadas</h2>
        <p className="text-xs text-slate-500">
          Provedores OAuth 2.0 / OIDC vinculados à sua conta para acesso rápido.
        </p>
      </header>

      {identities.length > 0 ? (
        <ul className="divide-y divide-slate-200 rounded-lg border border-slate-200">
          {identities.map((identity) => (
            <li
              key={identity.id}
              className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm"
            >
              <div>
                <p className="font-medium text-slate-800">
                  {PROVIDER_LABELS[identity.provider] ?? identity.provider}
                </p>
                <p className="text-xs text-slate-500">
                  Vinculada em {new Date(identity.created_at).toLocaleDateString('pt-BR')}
                </p>
              </div>
              <button
                type="button"
                disabled={busy}
                onClick={() => onUnlink(identity)}
                className="btn-ghost text-xs text-red-600 hover:bg-red-50"
              >
                Desvincular
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-slate-500">Nenhuma conta externa vinculada.</p>
      )}

      {unlinked.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {unlinked.map((prov) => (
            <a
              key={prov.slug}
              href={`/api/v1/auth/oauth/${encodeURIComponent(prov.slug)}/start?next=/security`}
              className="btn-ghost text-xs"
            >
              Vincular {prov.name}
            </a>
          ))}
        </div>
      )}
    </section>
  )
}
