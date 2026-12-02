import type { SessionItemOut } from '../../api/types'
import { Badge } from '../ui/Badge'

interface SessionsSectionProps {
  sessions: SessionItemOut[]
  isLoading: boolean
  otherSessionsCount: number
  revokePending: boolean
  revokeOthersPending: boolean
  onRevokeSession: (sessionId: string) => void
  onRequestRevokeOthers: () => void
}

export function SessionsSection({
  sessions,
  isLoading,
  otherSessionsCount,
  revokePending,
  revokeOthersPending,
  onRevokeSession,
  onRequestRevokeOthers,
}: SessionsSectionProps) {
  return (
    <section className="card space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold">Sessões ativas</h2>
          <p className="text-xs text-slate-500">Dispositivos com sessão ativa na sua conta.</p>
        </div>
        {otherSessionsCount > 0 && (
          <button
            type="button"
            disabled={revokeOthersPending}
            onClick={onRequestRevokeOthers}
            className="btn-ghost text-xs text-red-600 hover:bg-red-50"
          >
            Encerrar outras sessões
          </button>
        )}
      </header>

      {isLoading ? (
        <p role="status" className="text-sm text-slate-500">
          Carregando sessões…
        </p>
      ) : sessions.length === 0 ? (
        <p className="text-sm text-slate-500">Nenhuma sessão ativa listada.</p>
      ) : (
        <ul className="divide-y divide-slate-200 rounded-md border border-slate-200">
          {sessions.map((s) => (
            <li
              key={s.id}
              className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm"
            >
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="truncate font-medium text-slate-800">
                    {s.user_agent || 'Navegador desconhecido'}
                  </span>
                  {s.is_current && <Badge variant="brand">Atual</Badge>}
                </div>
                <p className="text-xs text-slate-500">
                  IP: {s.ip ?? '—'} · Última atividade:{' '}
                  {new Date(s.last_seen).toLocaleString('pt-BR')}
                </p>
              </div>
              {!s.is_current && (
                <button
                  type="button"
                  disabled={revokePending}
                  onClick={() => onRevokeSession(s.id)}
                  className="btn-ghost text-xs text-red-600 hover:bg-red-50"
                >
                  Revogar
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
