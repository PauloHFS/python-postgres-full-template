import i18next from 'i18next'
import { initReactI18next } from 'react-i18next'

import { en } from './locales/en'
import { ptBR } from './locales/pt-BR'

export const SUPPORTED_LOCALES = ['pt-BR', 'en'] as const
export type AppLocale = (typeof SUPPORTED_LOCALES)[number]

const STORAGE_KEY = 'app_locale'

function detectInitialLocale(): AppLocale {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY)
    if (saved === 'pt-BR' || saved === 'en') {
      return saved
    }
  } catch {
    // localStorage indisponível em modo restrito
  }
  if (typeof navigator !== 'undefined' && navigator.language.toLowerCase().startsWith('en')) {
    return 'en'
  }
  return 'pt-BR'
}

export function setAppLocale(locale: AppLocale): Promise<void> {
  try {
    window.localStorage.setItem(STORAGE_KEY, locale)
  } catch {
    // ignora falha de persistência local
  }
  return i18next.changeLanguage(locale).then(() => undefined)
}

if (!i18next.isInitialized) {
  void i18next.use(initReactI18next).init({
    resources: {
      'pt-BR': { translation: ptBR },
      en: { translation: en },
    },
    lng: detectInitialLocale(),
    fallbackLng: 'pt-BR',
    interpolation: {
      escapeValue: false,
    },
  })
}

export default i18next
