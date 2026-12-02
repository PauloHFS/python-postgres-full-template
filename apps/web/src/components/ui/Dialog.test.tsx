import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from './Dialog'

describe('Dialog', () => {
  it('abre ao clicar no trigger e fecha ao clicar no botão Fechar', async () => {
    const user = userEvent.setup()
    render(
      <Dialog>
        <DialogTrigger asChild>
          <button type="button">Abrir modal</button>
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Título do modal</DialogTitle>
            <DialogDescription>Descrição acessível</DialogDescription>
          </DialogHeader>
        </DialogContent>
      </Dialog>,
    )

    expect(screen.queryByText('Título do modal')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Abrir modal' }))
    expect(screen.getByText('Título do modal')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Fechar' }))
    expect(screen.queryByText('Título do modal')).not.toBeInTheDocument()
  })
})
