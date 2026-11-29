import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, type ReactNode, useCallback, useContext, useMemo } from 'react'

import { ApiError } from '../api/client'
import { AuthApi } from '../api/endpoints'
import { queryKeys } from '../api/queries'
import type { UserOut } from '../api/types'
import { humanizeError } from './errors'

interface AuthState {
  user: UserOut | null
  loading: boolean
  error: string | null
}

interface AuthContextValue extends AuthState {
  /** Atualiza o user no contexto (após login, logout, etc.). */
  setUser: (user: UserOut | null) => void
  /** Reconsulta /auth/me. Usado pelo retry do guard de rota. */
  refresh: () => Promise<void>
  /** Faz logout (limpa cookie no backend + estado local). */
  logout: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

async function fetchCurrentUser(): Promise<UserOut | null> {
  try {
    return await AuthApi.me()
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      // Sem sessão é um estado válido, não um erro.
      return null
    }
    throw err
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()

  const {
    data,
    isPending,
    isFetching,
    isError,
    error: queryError,
    refetch,
  } = useQuery({
    queryKey: queryKeys.auth.me,
    queryFn: fetchCurrentUser,
    retry: false,
  })

  const refresh = useCallback(async () => {
    await refetch()
  }, [refetch])

  const setUser = useCallback(
    (user: UserOut | null) => {
      queryClient.setQueryData(queryKeys.auth.me, user)
      if (user) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.permissions.me })
        void queryClient.invalidateQueries({ queryKey: queryKeys.orgs.list })
      } else {
        queryClient.removeQueries({ queryKey: queryKeys.permissions.me })
        queryClient.removeQueries({ queryKey: queryKeys.orgs.list })
        queryClient.removeQueries({ queryKey: queryKeys.auth.sessions })
        queryClient.removeQueries({ queryKey: queryKeys.twofa.status })
        queryClient.removeQueries({ queryKey: queryKeys.users.list })
      }
    },
    [queryClient],
  )

  const logout = useCallback(async () => {
    // A sessão local é encerrada mesmo se o backend não responder.
    await AuthApi.logout().catch(() => undefined)
    queryClient.setQueryData(queryKeys.auth.me, null)
    queryClient.removeQueries({ queryKey: queryKeys.permissions.me })
    queryClient.removeQueries({ queryKey: queryKeys.orgs.list })
    queryClient.removeQueries({ queryKey: queryKeys.auth.sessions })
    queryClient.removeQueries({ queryKey: queryKeys.twofa.status })
    queryClient.removeQueries({ queryKey: queryKeys.users.list })
  }, [queryClient])

  const loading = isPending || (isFetching && isError)
  const error = !loading && isError ? humanizeError(queryError) : null
  const user = isError ? null : (data ?? null)

  const value = useMemo<AuthContextValue>(
    () => ({ user, loading, error, setUser, refresh, logout }),
    [user, loading, error, setUser, refresh, logout],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth precisa estar dentro de <AuthProvider>')
  return ctx
}
