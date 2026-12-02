import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router'

import { OrgsApi } from '../api/endpoints'
import { queryKeys } from '../api/queries'
import { Alert } from '../components/ui/Alert'
import { useAuth } from '../lib/auth'
import { humanizeError } from '../lib/errors'
import { usePermissions } from '../lib/permissions'

export function AcceptInvite() {
  const [searchParams] = useSearchParams()
  const location = useLocation()
  const token = searchParams.get('token')?.trim() ?? ''
  const { user, loading: authLoading, refresh: refreshAuth } = useAuth()
  const { refresh: refreshPermissions } = usePermissions()
  const queryClient = useQueryClient()

  const [status, setStatus] = useState<'idle' | 'loading' | 'success' | 'error'>(
    token ? 'idle' : 'error',
  )
  const [orgName, setOrgName] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(
    token ? null : 'Token de convite ausente ou inválido.',
  )
  const requestedTokenRef = useRef<string | null>(null)

  useEffect(() => {
    if (!token) {
      setStatus('error')
      setErrorMsg('Token de convite ausente ou inválido.')
      return
    }
    if (authLoading || !user) return
    if (requestedTokenRef.current === token) return
    requestedTokenRef.current = token

    let active = true
    setStatus('loading')
    setErrorMsg(null)

    OrgsApi.acceptInvite({ token })
      .then(async (org) => {
        if (!active) return
        setOrgName(org.name)
        setStatus('success')
        await Promise.all([
          refreshAuth().catch(() => undefined),
          refreshPermissions().catch(() => undefined),
          queryClient.invalidateQueries({ queryKey: queryKeys.orgs.list }),
        ])
      })
      .catch((err) => {
        if (!active) return
        setStatus('error')
        setErrorMsg(humanizeError(err, 'Convite inválido, expirado ou de outro e-mail.'))
      })

    return () => {
      active = false
    }
  }, [token, user, authLoading, refreshAuth, refreshPermissions, queryClient])

  const loginHref = `/login?next=${encodeURIComponent(`${location.pathname}${location.search}`)}`

  return (
    <main className="mx-auto flex min-h-dvh max-w-md items-center p-4 sm:p-6">
      <div className="auth-card w-full">
        <div className="auth-card-body space-y-4">
          <h1 className="text-xl font-semibold text-slate-900">Convite de organização</h1>

          {!authLoading && !user && token && (
            <Alert variant="info">
              Entre com a conta do e-mail convidado para aceitar o convite.
            </Alert>
          )}

          {status === 'loading' && <Alert variant="info">Aceitando convite…</Alert>}

          {status === 'success' && (
            <Alert variant="success">
              Convite aceito! Você agora faz parte de {orgName ?? 'sua nova organização'}.
            </Alert>
          )}

          {status === 'error' && errorMsg && <Alert variant="error">{errorMsg}</Alert>}

          <div className="pt-2">
            {user ? (
              <Link to="/organization" className="btn-primary inline-block">
                Ir para Organizações
              </Link>
            ) : (
              <Link to={loginHref} className="btn-primary inline-block">
                Entrar para aceitar
              </Link>
            )}
          </div>
        </div>
      </div>
    </main>
  )
}
