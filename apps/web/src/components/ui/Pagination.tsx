import { ChevronLeft, ChevronRight } from 'lucide-react'

export interface PaginationProps {
  total: number
  limit: number
  offset: number
  hasMore: boolean
  onPageChange: (nextOffset: number) => void
  prevLabel?: string
  nextLabel?: string
}

export function Pagination({
  total,
  limit,
  offset,
  hasMore,
  onPageChange,
  prevLabel = 'Anterior',
  nextLabel = 'Próxima',
}: PaginationProps) {
  const safeLimit = Math.max(1, limit)
  const start = total === 0 ? 0 : Math.min(offset + 1, total)
  const end = Math.min(offset + safeLimit, total)
  const canPrev = offset > 0

  return (
    <nav
      aria-label="Paginação"
      className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-200 pt-3 text-xs text-slate-600"
    >
      <span>{total === 0 ? '0 itens' : `Mostrando ${start}–${end} de ${total}`}</span>
      <div className="flex items-center gap-2">
        <button
          type="button"
          className="btn-ghost min-h-9 px-3 py-1.5 text-xs"
          disabled={!canPrev}
          onClick={() => onPageChange(Math.max(0, offset - safeLimit))}
        >
          <ChevronLeft className="h-3.5 w-3.5" aria-hidden="true" />
          {prevLabel}
        </button>
        <button
          type="button"
          className="btn-ghost min-h-9 px-3 py-1.5 text-xs"
          disabled={!hasMore}
          onClick={() => onPageChange(offset + safeLimit)}
        >
          {nextLabel}
          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      </div>
    </nav>
  )
}
