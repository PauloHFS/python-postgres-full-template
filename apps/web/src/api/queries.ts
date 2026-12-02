import { useQuery } from '@tanstack/react-query'

import {
  AuthApi,
  BillingApi,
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
    identities: ['auth', 'identities'] as const,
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
  billing: {
    org: (orgId: string) => ['billing', 'org', orgId] as const,
  },
  users: {
    all: ['users', 'list'] as const,
    list: (limit = 50, offset = 0) => ['users', 'list', limit, offset] as const,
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

export function useIdentitiesQuery(enabled = true) {
  return useQuery({
    queryKey: queryKeys.auth.identities,
    queryFn: AuthApi.listIdentities,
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

export function useOrgBillingQuery(orgId: string | null | undefined, enabled = true) {
  return useQuery({
    queryKey: queryKeys.billing.org(orgId ?? ''),
    queryFn: () => BillingApi.get(orgId ?? ''),
    enabled: Boolean(orgId) && enabled,
    retry: false,
  })
}

export function useUsersQuery(enabled = true, limit = 20, offset = 0) {
  return useQuery({
    queryKey: queryKeys.users.list(limit, offset),
    queryFn: () => UsersApi.list(limit, offset),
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
