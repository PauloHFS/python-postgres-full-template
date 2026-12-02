import { useTranslation } from 'react-i18next'
import { type AppLocale, SUPPORTED_LOCALES, setAppLocale } from '../../lib/i18n'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './Select'

const LOCALE_LABELS: Record<AppLocale, string> = {
  'pt-BR': 'PT-BR',
  en: 'EN',
}

export function LocaleSwitcher() {
  const { i18n, t } = useTranslation()
  const current: AppLocale = i18n.language === 'en' ? 'en' : 'pt-BR'

  return (
    <Select
      value={current}
      onValueChange={(value) => {
        if (value === 'pt-BR' || value === 'en') {
          void setAppLocale(value)
        }
      }}
    >
      <SelectTrigger aria-label={t('common.languageLabel')} className="min-h-9 w-24 text-xs">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {SUPPORTED_LOCALES.map((loc) => (
          <SelectItem key={loc} value={loc}>
            {LOCALE_LABELS[loc]}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
