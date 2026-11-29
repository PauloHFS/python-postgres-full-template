import { useQuery } from '@tanstack/react-query'

import {
  AuthApi,
  ConfigApi,
  HealthApi,
  OrgsApi,
  PermissionsApi,
  TwoFactorApi,
  UsersApi,
} from './endpoints'

export const queryKeys = {
  config: ['config'] as const,
  health: ['health'] as const,
  auth: {
    me: ['auth', 'me'] as const,
    sessions: ['auth', 'sessions'] as const,
  },
  permissions: {
    me: ['permissions', 'me'] as const,
  },
  twofa: {
    status: ['twofa', 'status'] as const,
  },
  orgs: {
    list: ['orgs', 'list'] as const,
    members: (orgId: string) => ['orgs', 'members', orgId] as const,
  },
  users: {
    list: ['users', 'list'] as const,
  },
}

export function useAppConfigQuery() {
  return useQuery({
    queryKey: queryKeys.config,
    queryFn: ConfigApi.get,
    staleTime: 5 * 60_000,
    retry: false,
  })
}

export function useHealthQuery() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: HealthApi.check,
    retry: false,
  })
}

export function useTwoFactorStatusQuery(enabled = true) {
  return useQuery({
    queryKey: queryKeys.twofa.status,
    queryFn: TwoFactorApi.status,
    enabled,
    retry: false,
  })
}

export function useSessionsQuery(enabled = true) {
  return useQuery({
    queryKey: queryKeys.auth.sessions,
    queryFn: AuthApi.listSessions,
    enabled,
  })
}

export function useOrgsQuery(enabled = true) {
  return useQuery({
    queryKey: queryKeys.orgs.list,
    queryFn: OrgsApi.list,
    enabled,
    retry: false,
  })
}

export function useOrgMembersQuery(orgId: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: queryKeys.orgs.members(orgId ?? ''),
    queryFn: () => OrgsApi.listMembers(orgId ?? ''),
    enabled: Boolean(orgId) && enabled,
  })
}

export function useUsersQuery(enabled = true) {
  return useQuery({
    queryKey: queryKeys.users.list,
    queryFn: () => UsersApi.list(),
    enabled,
    retry: false,
  })
}

export function useMyPolicyQuery(enabled = true) {
  return useQuery({
    queryKey: queryKeys.permissions.me,
    queryFn: PermissionsApi.myPolicy,
    enabled,
    retry: false,
  })
}
