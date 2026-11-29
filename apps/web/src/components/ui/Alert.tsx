import type { ReactNode } from 'react'

export type AlertVariant = 'error' | 'success' | 'warning' | 'info'

const VARIANT_CLASSES: Record<AlertVariant, string> = {
  error: 'border-red-200 bg-red-50 text-red-700',
  success: 'border-emerald-200 bg-emerald-50 text-emerald-800',
  warning: 'border-amber-200 bg-amber-50 text-amber-800',
  info: 'border-slate-200 bg-slate-50 text-slate-700',
}

export function Alert({
  variant = 'info',
  role,
  children,
  className = '',
}: {
  variant?: AlertVariant
  role?: 'alert' | 'status'
  children: ReactNode
  className?: string
}) {
  const effectiveRole = role ?? (variant === 'error' ? 'alert' : 'status')
  return (
    <div
      role={effectiveRole}
      className={`rounded-lg border px-3.5 py-2.5 text-sm ${VARIANT_CLASSES[variant]} ${className}`.trim()}
    >
      {children}
    </div>
  )
}
