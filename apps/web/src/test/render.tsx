import { QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import type { ReactElement } from 'react'
import { MemoryRouter } from 'react-router'
import { vi } from 'vitest'
import { AuthApi, ConfigApi, PermissionsApi } from '../api/endpoints'
import { createAppQueryClient } from '../api/queryClient'
import type { PolicyOut, UserOut } from '../api/types'
import { AuthProvider } from '../lib/auth'
import { PermissionsProvider } from '../lib/permissions'

export const testUser: UserOut = {
  id: 'user-1',
  email: 'dev@example.com',
  full_name: 'Dev',
  is_active: true,
  is_superuser: false,
  email_verified_at: '2026-01-01T00:00:00Z',
  active_org_id: 'org-1',
  has_password: true,
}

const always = { kind: 'always' } as const

/** Policy com permissão de gestão de membros (owner/admin da org ativa). */
export const adminPolicy: PolicyOut = {
  actor: { id: testUser.id, role: 'member', org_id: 'org-1', org_role: 'owner' },
  rules: [
    { resource: 'organization', action: 'list', fields: null, when: always },
    { resource: 'organization', action: 'create', fields: null, when: always },
    { resource: 'organization', action: 'update', fields: ['name', 'slug'], when: always },
    { resource: 'organization', action: 'delete', fields: null, when: always },
    { resource: 'membership', action: 'list', fields: null, when: always },
    { resource: 'membership', action: 'create', fields: null, when: always },
    { resource: 'membership', action: 'update', fields: ['role'], when: always },
    { resource: 'membership', action: 'delete', fields: null, when: always },
    { resource: 'billing', action: 'read', fields: null, when: always },
    { resource: 'billing', action: 'update', fields: null, when: always },
  ],
}

/** Policy de membro comum: lista, mas não gerencia. */
export const memberPolicy: PolicyOut = {
  actor: { id: testUser.id, role: 'member', org_id: 'org-1', org_role: 'member' },
  rules: [
    { resource: 'organization', action: 'list', fields: null, when: always },
    { resource: 'membership', action: 'list', fields: null, when: always },
  ],
}

/** Mocka os endpoints que o AuthProvider/PermissionsProvider/useAppConfig consomem. */
export function mockSession(policy: PolicyOut, user: UserOut = testUser): void {
  vi.spyOn(AuthApi, 'me').mockResolvedValue(user)
  vi.spyOn(PermissionsApi, 'myPolicy').mockResolvedValue(policy)
  vi.spyOn(ConfigApi, 'get').mockResolvedValue({
    app_name: 'App Teste',
    require_email_verification: false,
    oauth_providers: [],
    billing_enabled: false,
    billing_provider: 'none',
  })
}

export function renderWithProviders(ui: ReactElement, route = '/') {
  const queryClient = createAppQueryClient()
  return render(
    <QueryClientProvider client={queryClient}>
      <AuthProvider>
        <PermissionsProvider>
          <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
        </PermissionsProvider>
      </AuthProvider>
    </QueryClientProvider>,
  )
}
