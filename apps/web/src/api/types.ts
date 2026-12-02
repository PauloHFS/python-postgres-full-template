/**
 * Reexports limpos do schema OpenAPI gerado.
 * Use estes tipos no app; o resto de `schema` é detalhe de paths/operations.
 *
 * Regenerar: `just web-types`.
 */
import type { components } from './schema'

export type UserOut = components['schemas']['UserOut']
export type UserDataExportOut = components['schemas']['UserDataExportOut']
export type RegisterIn = components['schemas']['RegisterIn']
export type LoginIn = components['schemas']['LoginIn']
export type PasswordChangeIn = components['schemas']['PasswordChangeIn']
export type ReauthIn = components['schemas']['ReauthIn']
export type StepUpIn = components['schemas']['StepUpIn']
export type ForgotPasswordIn = components['schemas']['ForgotPasswordIn']
export type ResetPasswordIn = components['schemas']['ResetPasswordIn']
export type EmailOtpRequestIn = components['schemas']['EmailOtpRequestIn']
export type EmailOtpVerifyIn = components['schemas']['EmailOtpVerifyIn']
export type HealthResponse = components['schemas']['HealthResponse']
export type EnqueueEmailIn = components['schemas']['EnqueueEmailIn']
export type EnqueueEmailOut = components['schemas']['EnqueueEmailOut']
export type HTTPValidationError = components['schemas']['HTTPValidationError']
export type ValidationError = components['schemas']['ValidationError']

export type LoginOut = components['schemas']['LoginOut']
export type OkOut = components['schemas']['OkOut']
export type TotpSetupOut = components['schemas']['TotpSetupOut']
export type TotpConfirmOut = components['schemas']['TotpConfirmOut']
export type TwoFactorVerifyIn = components['schemas']['TwoFactorVerifyIn']
export type TwoFactorStatusOut = components['schemas']['TwoFactorStatusOut']
export type PasskeyItemOut = components['schemas']['PasskeyItemOut']
export type PendingIn = components['schemas']['PendingIn']

export type PasskeyRegisterOptionsOut = components['schemas']['PasskeyRegisterOptionsOut']
export type PasskeyLoginOptionsOut = components['schemas']['PasskeyLoginOptionsOut']
export type PasskeyRegistrationOptionsOut = components['schemas']['PasskeyRegistrationOptionsOut']
export type PasskeyAuthenticationOptionsOut =
  components['schemas']['PasskeyAuthenticationOptionsOut']
export type PasskeyRegisterIn = components['schemas']['PasskeyRegisterIn']
export type PasskeyLoginIn = components['schemas']['PasskeyLoginIn']
export type PasskeyRegistrationCredential = components['schemas']['PasskeyRegistrationCredential']
export type PasskeyAuthenticationCredential =
  components['schemas']['PasskeyAuthenticationCredential']

export type PolicyOut = components['schemas']['PolicyOut']
export type RuleOut = components['schemas']['RuleOut']
export type ActorOut = components['schemas']['ActorOut']
export type UserUpdateIn = components['schemas']['UserUpdateIn']

export type AppConfigOut = components['schemas']['AppConfigOut']
export type OAuthProviderOut = components['schemas']['OAuthProviderOut']
export type IdentityOut = components['schemas']['IdentityOut']
export type EmailVerifyIn = components['schemas']['EmailVerifyIn']
export type SessionItemOut = components['schemas']['SessionItemOut']
export type RevokeSessionsOut = components['schemas']['RevokeSessionsOut']
export type OrgMembershipOut = components['schemas']['OrgMembershipOut']
export type OrgCreateIn = components['schemas']['OrgCreateIn']
export type OrgUpdateIn = components['schemas']['OrgUpdateIn']
export type MemberOut = components['schemas']['MemberOut']
export type MemberInviteIn = components['schemas']['MemberInviteIn']
export type OrgInviteAcceptIn = components['schemas']['OrgInviteAcceptIn']
export type MemberRoleUpdateIn = components['schemas']['MemberRoleUpdateIn']
export type OrgRole = components['schemas']['OrgRole']

export type ApiKeyOut = components['schemas']['ApiKeyOut']
export type ApiKeyCreatedOut = components['schemas']['ApiKeyCreatedOut']
export type ApiKeyCreateIn = components['schemas']['ApiKeyCreateIn']
export type ApiKeyWhoAmIOut = components['schemas']['ApiKeyWhoAmIOut']

export type StoredFileOut = components['schemas']['StoredFileOut']
export type FilePresignUploadIn = components['schemas']['FilePresignUploadIn']
export type FilePresignUploadOut = components['schemas']['FilePresignUploadOut']
export type FileDownloadUrlOut = components['schemas']['FileDownloadUrlOut']

export type PageOutUserOut = components['schemas']['PageOut_UserOut_']
export type PageOutStoredFileOut = components['schemas']['PageOut_StoredFileOut_']
export type PageOutApiKeyOut = components['schemas']['PageOut_ApiKeyOut_']

export type OrgBillingOut = components['schemas']['OrgBillingOut']
export type OrgUsageOut = components['schemas']['OrgUsageOut']
export type PlanSummaryOut = components['schemas']['PlanSummaryOut']
export type BillingCheckoutIn = components['schemas']['BillingCheckoutIn']
export type BillingCheckoutOut = components['schemas']['BillingCheckoutOut']
export type BillingType = BillingCheckoutIn['billing_type']
