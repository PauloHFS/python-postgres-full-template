import * as Sentry from '@sentry/react'

const SENTRY_DSN = import.meta.env.VITE_SENTRY_DSN?.trim() || ''

export function initSentry(): void {
  if (!SENTRY_DSN) return
  Sentry.init({
    dsn: SENTRY_DSN,
    environment: import.meta.env.MODE,
    release: import.meta.env.VITE_APP_VERSION || undefined,
  })
}

export function captureApiError(
  error: unknown,
  status: number | undefined,
  traceId: string | null,
): void {
  if (!SENTRY_DSN) return
  if (status !== undefined && status < 500) return

  Sentry.captureException(error, {
    tags: {
      ...(traceId ? { trace_id: traceId } : {}),
      http_status: status ?? 'network_error',
    },
  })
}

export function captureUiError(error: Error, componentStack?: string | null): void {
  if (!SENTRY_DSN) return
  Sentry.captureException(error, componentStack ? { extra: { componentStack } } : undefined)
}
