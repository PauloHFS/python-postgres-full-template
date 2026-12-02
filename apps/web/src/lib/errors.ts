/**
 * Traduz erros de transporte/HTTP para mensagens em PT-BR.
 *
 * O `detail` do backend pode vir em inglês (credenciais, rate limit) ou como
 * lista de validação do FastAPI (422). Só reutilizamos o texto do servidor
 * quando ele já é útil (400/422, tratado em `client.ts`); o resto recebe uma
 * mensagem própria por status.
 */
import { ApiError } from '../api/client'

const STATUS_MESSAGES: Record<number, string> = {
  403: 'Sua conta está inativa ou sem permissão.',
  404: 'Recurso não encontrado.',
  409: 'Os dados mudaram. Recarregue a página e tente novamente.',
  429: 'Muitas tentativas. Aguarde um instante e tente novamente.',
}

const DETAIL_MESSAGES: Record<string, string> = {
  'password is too common': 'Esta senha é muito comum e insegura. Escolha uma senha mais forte.',
  'password cannot contain only repeated characters':
    'A senha não pode conter apenas caracteres repetidos.',
  'password cannot match email': 'A senha não pode ser igual ao seu e-mail.',
  'at least one field must be provided': 'Informe ao menos um campo para atualizar.',
  'invalid or expired token': 'Link inválido ou expirado. Solicite um novo.',
  'invalid or expired verification token': 'Link de verificação inválido ou expirado.',
  'invalid or expired invite': 'Convite inválido ou expirado.',
  'invalid invite': 'Convite inválido.',
  'cannot demote last owner': 'Não é possível rebaixar o último proprietário da organização.',
  'cannot remove last owner': 'Não é possível remover o último proprietário da organização.',
  'organization slug already exists': 'Este identificador (slug) de organização já está em uso.',
  'email already registered': 'Este e-mail já está cadastrado.',
  'user is already a member': 'Usuário já faz parte desta organização.',
  'account under legal hold': 'Conta sob retenção legal; exclusão indisponível no momento.',
  'transfer organization ownership before deleting account':
    'Transfira a propriedade da organização antes de excluir sua conta.',
  'email not verified': 'Confirme seu e-mail antes de continuar.',
  'totp is not enabled': 'A autenticação em duas etapas (TOTP) não está ativada.',
  'totp setup not started': 'Inicie a configuração do TOTP antes de confirmar.',
  'no passkeys registered': 'Nenhuma chave de acesso cadastrada.',
  'storage not configured': 'Armazenamento de arquivos não configurado neste ambiente.',
  'content type not allowed': 'Tipo de arquivo não permitido.',
  'file size exceeds limit': 'O arquivo excede o tamanho máximo permitido.',
  'file not found in storage': 'Arquivo ainda não foi enviado ao armazenamento.',
  'insufficient api key scope': 'Esta API Key não possui permissão para esta operação.',
  'invalid api key scope': 'Escopo de API Key inválido.',
  'at least one api key scope is required': 'Informe ao menos um escopo para a API Key.',
}

const DEFAULT_UNAUTHORIZED = 'Sessão expirada. Entre novamente.'

export function humanizeError(
  err: unknown,
  unauthorizedMessage: string = DEFAULT_UNAUTHORIZED,
): string {
  if (err instanceof ApiError) {
    if (err.status === 400 || err.status === 403 || err.status === 409 || err.status === 422) {
      const translated = DETAIL_MESSAGES[err.message]
      if (translated) return translated
    }
    if (err.status === 400 || err.status === 422) return err.message
    if (err.status === 401) return unauthorizedMessage
    if (err.status >= 500) return 'O servidor falhou. Tente novamente em instantes.'
    return STATUS_MESSAGES[err.status] ?? 'Não foi possível concluir a solicitação.'
  }

  return 'Não foi possível conectar ao servidor. Verifique sua conexão.'
}
