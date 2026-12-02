import { describe, expect, it } from 'vitest'

import i18next, { setAppLocale } from './index'
import { en } from './locales/en'
import { ptBR } from './locales/pt-BR'

function flattenKeys(obj: Record<string, unknown>, prefix = ''): string[] {
  const keys: string[] = []
  for (const [k, v] of Object.entries(obj)) {
    const path = prefix ? `${prefix}.${k}` : k
    if (v && typeof v === 'object') {
      keys.push(...flattenKeys(v as Record<string, unknown>, path))
    } else {
      keys.push(path)
    }
  }
  return keys.sort()
}

describe('i18n', () => {
  it('mantém paridade exata de chaves entre pt-BR e en', () => {
    expect(flattenKeys(en)).toEqual(flattenKeys(ptBR))
  })

  it('alterna idioma dinamicamente e interpola parâmetros', async () => {
    await setAppLocale('en')
    expect(i18next.t('dashboard.loggedAs', { email: 'a@b.com' })).toBe('Signed in as a@b.com')

    await setAppLocale('pt-BR')
    expect(i18next.t('dashboard.loggedAs', { email: 'a@b.com' })).toBe('Logado como a@b.com')
  })
})
