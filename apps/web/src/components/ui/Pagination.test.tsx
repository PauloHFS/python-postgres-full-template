import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { Pagination } from './Pagination'

describe('Pagination', () => {
  it('desabilita Anterior na primeira página e avança corretamente', async () => {
    const user = userEvent.setup()
    const onPageChange = vi.fn()
    render(
      <Pagination total={35} limit={10} offset={0} hasMore={true} onPageChange={onPageChange} />,
    )

    expect(screen.getByRole('button', { name: /anterior/i })).toBeDisabled()
    const nextBtn = screen.getByRole('button', { name: /próxima/i })
    expect(nextBtn).toBeEnabled()
    await user.click(nextBtn)
    expect(onPageChange).toHaveBeenCalledWith(10)
  })

  it('volta página anterior e desabilita Próxima no fim', async () => {
    const user = userEvent.setup()
    const onPageChange = vi.fn()
    render(
      <Pagination total={25} limit={10} offset={20} hasMore={false} onPageChange={onPageChange} />,
    )

    expect(screen.getByText('Mostrando 21–25 de 25')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /próxima/i })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /anterior/i }))
    expect(onPageChange).toHaveBeenCalledWith(10)
  })
})
