import { screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AuthApi, ConfigApi, PermissionsApi } from '../api/endpoints'
import { memberPolicy, renderWithProviders } from '../test/render'
import { Login } from './Login'

describe('Login (OAuth & 2FA redirect)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('exibe provedores OAuth quando habilitados em /api/v1/config', async () => {
    vi.spyOn(AuthApi, 'me').mockRejectedValue(new Error('unauthenticated'))
    vi.spyOn(PermissionsApi, 'myPolicy').mockResolvedValue(memberPolicy)
    vi.spyOn(ConfigApi, 'get').mockResolvedValue({
      app_name: 'App Teste',
      require_email_verification: false,
      oauth_providers: [
        { slug: 'google', name: 'Google' },
        { slug: 'github', name: 'GitHub' },
      ],
      billing_enabled: false,
      billing_provider: 'none',
    })

    renderWithProviders(<Login />, '/login')

    const googleLink = await screen.findByRole('link', { name: /continuar com google/i })
    expect(googleLink).toHaveAttribute('href', '/api/v1/auth/oauth/google/start')
    expect(screen.getByRole('link', { name: /continuar com github/i })).toHaveAttribute(
      'href',
      '/api/v1/auth/oauth/github/start',
    )
  })

  it('entra direto no challenge 2FA quando volta com pending_2fa na URL', async () => {
    vi.spyOn(AuthApi, 'me').mockRejectedValue(new Error('unauthenticated'))
    vi.spyOn(PermissionsApi, 'myPolicy').mockResolvedValue(memberPolicy)
    vi.spyOn(ConfigApi, 'get').mockResolvedValue({
      app_name: 'App Teste',
      require_email_verification: false,
      oauth_providers: [],
      billing_enabled: false,
      billing_provider: 'none',
    })

    renderWithProviders(<Login />, '/login?pending_2fa=tok-123&methods=totp,passkey')

    expect(await screen.findByText(/verificação em duas etapas/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /usar passkey/i })).toBeInTheDocument()
  })
})
