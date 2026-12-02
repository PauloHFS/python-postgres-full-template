import { describe, expect, it } from 'vitest'

import { ApiError } from '../api/client'
import { humanizeError } from './errors'

describe('humanizeError', () => {
  it('preserva mensagem do servidor para 400 e 422', () => {
    expect(humanizeError(new ApiError(400, 'Código inválido'))).toBe('Código inválido')
    expect(humanizeError(new ApiError(422, 'Campo obrigatório'))).toBe('Campo obrigatório')
  })

  it('usa mensagem customizada para 401 quando informada', () => {
    expect(humanizeError(new ApiError(401, 'Unauthorized'))).toBe(
      'Sessão expirada. Entre novamente.',
    )
    expect(humanizeError(new ApiError(401, 'Unauthorized'), 'Credenciais inválidas.')).toBe(
      'Credenciais inválidas.',
    )
  })

  it('mapeia 403, 404, 409, 429 e 5xx corretamente', () => {
    expect(humanizeError(new ApiError(403, 'Forbidden'))).toContain('sem permissão')
    expect(humanizeError(new ApiError(404, 'Not Found'))).toBe('Recurso não encontrado.')
    expect(humanizeError(new ApiError(409, 'Conflict'))).toContain('dados mudaram')
    expect(humanizeError(new ApiError(429, 'Too Many Requests'))).toContain('Muitas tentativas')
    expect(humanizeError(new ApiError(503, 'Down'))).toContain('O servidor falhou')
  })

  it('traduz detail técnicos estáveis da API para PT-BR', () => {
    expect(humanizeError(new ApiError(422, 'password is too common'))).toContain('muito comum')
    expect(humanizeError(new ApiError(422, 'password cannot match email'))).toContain(
      'igual ao seu e-mail',
    )
    expect(humanizeError(new ApiError(400, 'invalid or expired token'))).toContain(
      'Link inválido ou expirado',
    )
    expect(humanizeError(new ApiError(409, 'email already registered'))).toBe(
      'Este e-mail já está cadastrado.',
    )
    expect(humanizeError(new ApiError(403, 'email not verified'))).toContain('Confirme seu e-mail')
  })

  it('trata falhas de rede/desconhecidas', () => {
    expect(humanizeError(new TypeError('Failed to fetch'))).toContain('conectar ao servidor')
  })
})
