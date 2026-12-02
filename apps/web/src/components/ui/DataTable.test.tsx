import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { DataTable, type DataTableColumn } from './DataTable'

interface Item {
  id: string
  name: string
}

const columns: DataTableColumn<Item>[] = [
  { key: 'name', header: 'Nome', render: (row) => row.name },
]

describe('DataTable', () => {
  it('renderiza linhas e paginação quando há dados', async () => {
    const user = userEvent.setup()
    const onPageChange = vi.fn()
    render(
      <DataTable
        columns={columns}
        rows={[{ id: '1', name: 'Alice' }]}
        getRowKey={(r) => r.id}
        pagination={{
          total: 25,
          limit: 10,
          offset: 0,
          has_more: true,
          onPageChange,
        }}
      />,
    )

    expect(screen.getByText('Alice')).toBeInTheDocument()
    expect(screen.getByText('Mostrando 1–10 de 25')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /próxima/i }))
    expect(onPageChange).toHaveBeenCalledWith(10)
  })

  it('exibe EmptyState quando lista está vazia', () => {
    render(
      <DataTable
        columns={columns}
        rows={[]}
        getRowKey={(r) => r.id}
        emptyTitle="Sem dados"
        emptyDescription="Cadastre o primeiro item."
      />,
    )

    expect(screen.getByText('Sem dados')).toBeInTheDocument()
    expect(screen.getByText('Cadastre o primeiro item.')).toBeInTheDocument()
  })
})
