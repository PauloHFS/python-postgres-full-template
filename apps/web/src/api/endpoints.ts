/**
 * Helpers tipados por endpoint. Usa os types do schema OpenAPI gerado.
 * Para regenerar: `just web-types`.
 */

import { api } from './client'
import type {
  ApiKeyCreatedOut,
  ApiKeyCreateIn,
  AppConfigOut,
  BillingCheckoutIn,
  BillingCheckoutOut,
  EmailOtpRequestIn,
  EmailOtpVerifyIn,
  EmailVerifyIn,
  EnqueueEmailIn,
  EnqueueEmailOut,
  FileDownloadUrlOut,
  FilePresignUploadIn,
  FilePresignUploadOut,
  ForgotPasswordIn,
  HealthResponse,
  IdentityOut,
  LoginIn,
  LoginOut,
  MemberInviteIn,
  MemberOut,
  MemberRoleUpdateIn,
  OkOut,
  OrgBillingOut,
  OrgCreateIn,
  OrgInviteAcceptIn,
  OrgMembershipOut,
  OrgUpdateIn,
  PageOutApiKeyOut,
  PageOutStoredFileOut,
  PageOutUserOut,
  PasskeyLoginIn,
  PasskeyLoginOptionsOut,
  PasskeyRegisterIn,
  PasskeyRegisterOptionsOut,
  PasswordChangeIn,
  PendingIn,
  PolicyOut,
  ReauthIn,
  RegisterIn,
  ResetPasswordIn,
  RevokeSessionsOut,
  SessionItemOut,
  StepUpIn,
  StoredFileOut,
  TotpConfirmOut,
  TotpSetupOut,
  TwoFactorStatusOut,
  TwoFactorVerifyIn,
  UserDataExportOut,
  UserOut,
  UserUpdateIn,
} from './types'

export const ConfigApi = {
  get: () => api.get<AppConfigOut>('/api/v1/config'),
}

export const AuthApi = {
  me: () => api.get<UserOut>('/api/v1/auth/me'),
  register: (body: RegisterIn) => api.post<UserOut>('/api/v1/auth/register', body),
  login: (body: LoginIn) => api.post<LoginOut>('/api/v1/auth/login', body),
  logout: () => api.post<void>('/api/v1/auth/logout'),
  reauth: (body: ReauthIn) => api.post<OkOut>('/api/v1/auth/reauth', body),
  changePassword: (body: PasswordChangeIn) => api.post<OkOut>('/api/v1/auth/password/change', body),
  forgotPassword: (body: ForgotPasswordIn) => api.post<OkOut>('/api/v1/auth/password/forgot', body),
  resetPassword: (body: ResetPasswordIn) => api.post<OkOut>('/api/v1/auth/password/reset', body),
  verifyEmail: (body: EmailVerifyIn) => api.post<OkOut>('/api/v1/auth/email/verify', body),
  resendVerification: () => api.post<OkOut>('/api/v1/auth/email/resend-verification'),
  listSessions: () => api.get<SessionItemOut[]>('/api/v1/auth/sessions'),
  revokeSession: (sessionId: string) => api.delete<void>(`/api/v1/auth/sessions/${sessionId}`),
  revokeOtherSessions: () => api.post<RevokeSessionsOut>('/api/v1/auth/sessions/revoke-others'),
  requestEmailOtp: (body: EmailOtpRequestIn) =>
    api.post<OkOut>('/api/v1/auth/otp/email/request', body),
  verifyEmailOtp: (body: EmailOtpVerifyIn) =>
    api.post<LoginOut>('/api/v1/auth/otp/email/verify', body),
  listIdentities: () => api.get<IdentityOut[]>('/api/v1/auth/identities'),
  unlinkIdentity: (identityId: string) => api.delete<void>(`/api/v1/auth/identities/${identityId}`),
}

export const HealthApi = {
  check: () => api.get<HealthResponse>('/api/v1/healthz'),
}

export const UsersApi = {
  me: () => api.get<UserOut>('/api/v1/users/me'),
  exportMe: () => api.get<UserDataExportOut>('/api/v1/users/me/export'),
  list: (limit = 50, offset = 0) =>
    api.get<PageOutUserOut>(`/api/v1/users?limit=${limit}&offset=${offset}`),
  update: (userId: string, body: UserUpdateIn) =>
    api.patch<UserOut>(`/api/v1/users/${userId}`, body),
  delete: (userId: string) => api.delete<void>(`/api/v1/users/${userId}`),
  enqueueEmail: (body: EnqueueEmailIn) =>
    api.post<EnqueueEmailOut>('/api/v1/users/enqueue-email', body),
}

export const TwoFactorApi = {
  status: () => api.get<TwoFactorStatusOut>('/api/v1/auth/2fa/status'),

  // TOTP setup (logado)
  totpSetup: (body?: StepUpIn) => api.post<TotpSetupOut>('/api/v1/auth/2fa/totp/setup', body),

  totpConfirm: (code: string) =>
    api.post<TotpConfirmOut>('/api/v1/auth/2fa/totp/confirm', { code }),

  totpDisable: (body?: StepUpIn) => api.post<OkOut>('/api/v1/auth/2fa/totp/disable', body),

  totpRegenerateRecoveryCodes: (body?: StepUpIn) =>
    api.post<TotpConfirmOut>('/api/v1/auth/2fa/totp/recovery-codes/regenerate', body),

  // TOTP verify (no fluxo de login, sem cookie ainda)
  totpVerify: (pending_token: string, code: string) =>
    api.post<OkOut>('/api/v1/auth/2fa/verify', { pending_token, code } satisfies TwoFactorVerifyIn),

  // Passkey
  passkeyRegisterOptions: () =>
    api.post<PasskeyRegisterOptionsOut>('/api/v1/auth/2fa/passkey/register/options'),

  passkeyRegisterVerify: (payload: PasskeyRegisterIn) =>
    api.post<void>('/api/v1/auth/2fa/passkey/register/verify', payload),

  passkeyDelete: (passkeyId: string) => api.delete<void>(`/api/v1/auth/2fa/passkey/${passkeyId}`),

  passkeyLoginOptions: (body: PendingIn) =>
    api.post<PasskeyLoginOptionsOut>('/api/v1/auth/2fa/passkey/login/options', body),

  passkeyLoginVerify: (payload: PasskeyLoginIn) =>
    api.post<OkOut>('/api/v1/auth/2fa/passkey/login/verify', payload),

  passkeyPasswordlessOptions: () =>
    api.post<PasskeyLoginOptionsOut>('/api/v1/auth/2fa/passkey/passwordless/options'),

  passkeyPasswordlessVerify: (payload: PasskeyLoginIn) =>
    api.post<OkOut>('/api/v1/auth/2fa/passkey/passwordless/verify', payload),
}

export const PermissionsApi = {
  myPolicy: () => api.get<PolicyOut>('/api/v1/permissions/me'),
}

export const OrgsApi = {
  list: () => api.get<OrgMembershipOut[]>('/api/v1/orgs'),
  create: (body: OrgCreateIn) => api.post<OrgMembershipOut>('/api/v1/orgs', body),
  update: (orgId: string, body: OrgUpdateIn) =>
    api.patch<OrgMembershipOut>(`/api/v1/orgs/${orgId}`, body),
  delete: (orgId: string) => api.delete<void>(`/api/v1/orgs/${orgId}`),
  switch: (orgId: string) => api.post<OkOut>(`/api/v1/orgs/${orgId}/switch`),
  listMembers: (orgId: string) => api.get<MemberOut[]>(`/api/v1/orgs/${orgId}/members`),
  inviteMember: (orgId: string, body: MemberInviteIn) =>
    api.post<OkOut>(`/api/v1/orgs/${orgId}/invites`, body),
  acceptInvite: (body: OrgInviteAcceptIn) =>
    api.post<OrgMembershipOut>('/api/v1/orgs/invites/accept', body),
  updateMemberRole: (orgId: string, userId: string, body: MemberRoleUpdateIn) =>
    api.patch<MemberOut>(`/api/v1/orgs/${orgId}/members/${userId}`, body),
  removeMember: (orgId: string, userId: string) =>
    api.delete<void>(`/api/v1/orgs/${orgId}/members/${userId}`),
}

export const ApiKeysApi = {
  list: (orgId: string, limit = 50, offset = 0) =>
    api.get<PageOutApiKeyOut>(`/api/v1/orgs/${orgId}/api-keys?limit=${limit}&offset=${offset}`),
  create: (orgId: string, body: ApiKeyCreateIn) =>
    api.post<ApiKeyCreatedOut>(`/api/v1/orgs/${orgId}/api-keys`, body),
  revoke: (orgId: string, keyId: string) =>
    api.delete<void>(`/api/v1/orgs/${orgId}/api-keys/${keyId}`),
}

export const FilesApi = {
  list: (orgId: string, limit = 50, offset = 0) =>
    api.get<PageOutStoredFileOut>(`/api/v1/orgs/${orgId}/files?limit=${limit}&offset=${offset}`),
  presignUpload: (orgId: string, body: FilePresignUploadIn) =>
    api.post<FilePresignUploadOut>(`/api/v1/orgs/${orgId}/files/presign-upload`, body),
  confirmUpload: (orgId: string, fileId: string) =>
    api.post<StoredFileOut>(`/api/v1/orgs/${orgId}/files/${fileId}/confirm`),
  getDownloadUrl: (orgId: string, fileId: string) =>
    api.get<FileDownloadUrlOut>(`/api/v1/orgs/${orgId}/files/${fileId}/download-url`),
  remove: (orgId: string, fileId: string) =>
    api.delete<void>(`/api/v1/orgs/${orgId}/files/${fileId}`),
}

export const BillingApi = {
  get: (orgId: string) => api.get<OrgBillingOut>(`/api/v1/orgs/${orgId}/billing`),
  checkout: (orgId: string, body: BillingCheckoutIn) =>
    api.post<BillingCheckoutOut>(`/api/v1/orgs/${orgId}/billing/checkout`, body),
  cancel: (orgId: string) => api.post<OrgBillingOut>(`/api/v1/orgs/${orgId}/billing/cancel`),
}
