import type { ptBR } from './pt-BR'

type DeepStringRecord<T> = {
  readonly [K in keyof T]: T[K] extends string ? string : DeepStringRecord<T[K]>
}

export const en = {
  common: {
    appTitle: 'Python Postgres App',
    backToDashboard: '← Dashboard',
    logout: 'Sign out',
    languageLabel: 'Language',
    loading: 'Loading…',
    save: 'Save',
    cancel: 'Cancel',
    confirm: 'Confirm',
    remove: 'Remove',
  },
  nav: {
    dashboard: 'Dashboard',
    security: 'Security',
    configure2fa: 'Configure 2FA →',
    organizations: 'Organizations',
  },
  dashboard: {
    loggedAs: 'Signed in as {{email}}',
    systemHealth: 'System health',
    usersTitle: 'Registered users',
    usersCount: '{{count}} user(s)',
    workspace: 'Workspace:',
  },
  security: {
    title: 'Security',
    subtitle: 'Add a second layer beyond your password.',
  },
  organization: {
    title: 'Organizations',
    subtitle: 'Manage workspaces, switch active context, and administer members.',
  },
  billing: {
    title: 'Plan & Billing',
    subtitle: 'Manage the active organization subscription and track plan limits.',
    currentPlan: 'Current plan',
    status: 'Status',
    usage: 'Current usage',
    membersQuota: 'Members',
    apiKeysQuota: 'API Keys',
    storageQuota: 'Storage',
    upgradeButton: 'Subscribe / Change plan',
    cancelButton: 'Cancel subscription',
    disabledNotice:
      'External payments disabled (BILLING_PROVIDER=none). Limits below reflect the configured plan.',
  },
} as const satisfies DeepStringRecord<typeof ptBR>
