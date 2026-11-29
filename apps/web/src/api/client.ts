/**
 * Wrapper de fetch mínimo:
 * - sempre envia `credentials: "include"` (cookie HttpOnly de sessão)
 * - lança ApiError com status + body em caso de não-OK
 * - parseia JSON quando há body
 */

import { captureApiError } from '../lib/sentry'

export class ApiError extends Error {
  status: number
  body: unknown
  traceId: string | null
  constructor(status: number, message: string, body?: unknown, traceId: string | null = null) {
    super(message)
    this.status = status
    this.body = body
    this.traceId = traceId
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  signal?: AbortSignal
}

async function request<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const init: RequestInit = {
    method: opts.method ?? 'GET',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    signal: opts.signal,
  }
  if (opts.body !== undefined) {
    init.body = JSON.stringify(opts.body)
  }

  let res: Response
  try {
    res = await fetch(path, init)
  } catch (err) {
    const isAbort = err instanceof DOMException && err.name === 'AbortError'
    if (!isAbort) {
      captureApiError(err, undefined, null)
    }
    throw err
  }

  const traceId = res.headers.get('x-trace-id')
  const text = await res.text()
  const parsed: unknown = text ? safeJson(text) : undefined

  if (!res.ok) {
    const detail = detailOf(parsed) ?? `HTTP ${res.status}`
    const apiError = new ApiError(res.status, detail, parsed, traceId)
    if (res.status >= 500) {
      captureApiError(apiError, res.status, traceId)
    }
    throw apiError
  }

  return parsed as T
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

function detailOf(body: unknown): string | null {
  if (!body || typeof body !== 'object' || !('detail' in body)) return null
  const detail = (body as { detail: unknown }).detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return validationDetail(detail)
  return null
}

const FIELD_LABELS: Record<string, string> = {
  email: 'e-mail',
  password: 'senha',
  code: 'código',
  pending_token: 'sessão',
  full_name: 'nome',
  to: 'destinatário',
  subject: 'assunto',
  body: 'corpo',
  credential: 'credencial',
}

/** 422 do FastAPI vira texto legível em vez de um array JSON cru na tela. */
function validationDetail(entries: unknown[]): string {
  const fields = new Set<string>()
  for (const entry of entries) {
    if (!entry || typeof entry !== 'object' || !('loc' in entry)) continue
    const loc = (entry as { loc: unknown }).loc
    if (!Array.isArray(loc)) continue
    const field = loc.at(-1)
    if (typeof field === 'string' && field !== 'body' && field !== 'query' && field !== 'path') {
      fields.add(FIELD_LABELS[field] ?? field)
    }
  }
  if (fields.size === 0) return 'Dados inválidos.'
  return `Dados inválidos: ${[...fields].join(', ')}.`
}

export const api = {
  get: <T>(p: string, signal?: AbortSignal) => request<T>(p, { signal }),
  post: <T>(p: string, body?: unknown) => request<T>(p, { method: 'POST', body }),
  put: <T>(p: string, body?: unknown) => request<T>(p, { method: 'PUT', body }),
  patch: <T>(p: string, body?: unknown) => request<T>(p, { method: 'PATCH', body }),
  delete: <T>(p: string) => request<T>(p, { method: 'DELETE' }),
}
