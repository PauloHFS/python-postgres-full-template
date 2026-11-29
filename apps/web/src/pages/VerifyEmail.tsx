import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { AuthApi } from '../api/endpoints'
import { Alert } from '../components/ui/Alert'
import { useAuth } from '../lib/auth'
import { humanizeError } from '../lib/errors'

export function VerifyEmail() {
  const [searchParams] = useSearchParams()
  const token = searchParams.get('token')?.trim() ?? ''
  const { user, refresh } = useAuth()

  const [status, setStatus] = useState<'idle' | 'loading' | 'success' | 'error'>(
    token ? 'loading' : 'error',
  )
  const [errorMsg, setErrorMsg] = useState<string | null>(
    token ? null : 'Token de verificação ausente ou inválido.',
  )
  const requestedTokenRef = useRef<string | null>(null)

  useEffect(() => {
    if (!token) {
      setStatus('error')
      setErrorMsg('Token de verificação ausente ou inválido.')
      return
    }
    if (requestedTokenRef.current === token) return
    requestedTokenRef.current = token

    let active = true
    setStatus('loading')
    setErrorMsg(null)

    AuthApi.verifyEmail({ token })
      .then(async () => {
        if (!active) return
        setStatus('success')
        await refresh().catch(() => undefined)
      })
      .catch((err) => {
        if (!active) return
        setStatus('error')
        setErrorMsg(humanizeError(err, 'Token de verificação inválido ou expirado.'))
      })

    return () => {
      active = false
    }
  }, [token, refresh])

  return (
    <main className="mx-auto flex min-h-dvh max-w-md items-center p-4 sm:p-6">
      <div className="auth-card w-full">
        <div className="auth-card-body space-y-4">
          <h1 className="text-xl font-semibold text-slate-900">Verificação de e-mail</h1>

          {status === 'loading' && <Alert variant="info">Validando seu endereço de e-mail…</Alert>}

          {status === 'success' && (
            <Alert variant="success">
              E-mail confirmado com sucesso! Sua conta já está verificada.
            </Alert>
          )}

          {status === 'error' && errorMsg && <Alert variant="error">{errorMsg}</Alert>}

          <div className="pt-2">
            <Link to={user ? '/dashboard' : '/login'} className="btn-primary inline-block">
              {user ? 'Ir para o Dashboard' : 'Ir para o Login'}
            </Link>
          </div>
        </div>
      </div>
    </main>
  )
}
