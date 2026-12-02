export const ptBR = {
  common: {
    appTitle: 'Python Postgres App',
    backToDashboard: '← Dashboard',
    logout: 'Sair',
    languageLabel: 'Idioma',
    loading: 'Carregando…',
    save: 'Salvar',
    cancel: 'Cancelar',
    confirm: 'Confirmar',
    remove: 'Remover',
  },
  nav: {
    dashboard: 'Dashboard',
    security: 'Segurança',
    configure2fa: 'Configurar 2FA →',
    organizations: 'Organizações',
  },
  dashboard: {
    loggedAs: 'Logado como {{email}}',
    systemHealth: 'Saúde do sistema',
    usersTitle: 'Usuários cadastrados',
    usersCount: '{{count}} usuário(s)',
    workspace: 'Workspace:',
  },
  security: {
    title: 'Segurança',
    subtitle: 'Adicione uma segunda camada além da senha.',
  },
  organization: {
    title: 'Organizações',
    subtitle: 'Gerencie workspaces, troque o contexto ativo e administre membros.',
  },
  billing: {
    title: 'Plano e Cobrança',
    subtitle: 'Gerencie a assinatura da organização ativa e acompanhe os limites do plano.',
    currentPlan: 'Plano atual',
    status: 'Status',
    usage: 'Uso atual',
    membersQuota: 'Membros',
    apiKeysQuota: 'API Keys',
    storageQuota: 'Armazenamento',
    upgradeButton: 'Assinar / Alterar plano',
    cancelButton: 'Cancelar assinatura',
    disabledNotice:
      'Pagamentos externos desabilitados (BILLING_PROVIDER=none). Os limites abaixo refletem o plano configurado.',
  },
} as const
