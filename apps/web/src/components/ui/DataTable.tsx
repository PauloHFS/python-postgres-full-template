import type { ReactNode } from 'react'

import { cn } from '../../lib/cn'
import { EmptyState } from './EmptyState'
import { Pagination } from './Pagination'
import { Skeleton } from './Skeleton'

export interface DataTableColumn<T> {
  key: string
  header: string
  className?: string
  render: (row: T) => ReactNode
}

export interface DataTablePagination {
  total: number
  limit: number
  offset: number
  has_more: boolean
  onPageChange: (nextOffset: number) => void
}

export interface DataTableProps<T> {
  columns: DataTableColumn<T>[]
  rows: T[]
  getRowKey: (row: T) => string
  loading?: boolean
  emptyTitle?: string
  emptyDescription?: string
  pagination?: DataTablePagination
  className?: string
}

export function DataTable<T>({
  columns,
  rows,
  getRowKey,
  loading = false,
  emptyTitle = 'Nenhum registro encontrado',
  emptyDescription,
  pagination,
  className,
}: DataTableProps<T>) {
  if (loading) {
    return (
      <div className={cn('space-y-2 rounded-lg border border-slate-200 p-4', className)}>
        <Skeleton className="h-5 w-1/3" />
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-9 w-full" />
      </div>
    )
  }

  if (rows.length === 0) {
    return <EmptyState title={emptyTitle} description={emptyDescription} className={className} />
  }

  return (
    <div className={cn('space-y-3', className)}>
      <div className="overflow-x-auto rounded-lg border border-slate-200">
        <table className="min-w-full divide-y divide-slate-200 text-left text-sm">
          <thead className="bg-slate-50/80 text-xs font-medium text-slate-600">
            <tr>
              {columns.map((col) => (
                <th key={col.key} scope="col" className={cn('px-3 py-2.5', col.className)}>
                  {col.header}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200 bg-white">
            {rows.map((row) => (
              <tr key={getRowKey(row)} className="hover:bg-slate-50/60">
                {columns.map((col) => (
                  <td key={col.key} className={cn('px-3 py-2.5 align-middle', col.className)}>
                    {col.render(row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {pagination && pagination.total > 0 && (
        <Pagination
          total={pagination.total}
          limit={pagination.limit}
          offset={pagination.offset}
          hasMore={pagination.has_more}
          onPageChange={pagination.onPageChange}
        />
      )}
    </div>
  )
}
