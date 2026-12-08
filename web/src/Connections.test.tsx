import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { stubApi } from '../test/stub-api'
import Connections from './Connections'

const HELPDESK = {
  id: 'p1',
  name: 'helpdesk',
  kind: 'external',
  url: 'https://helpdesk.example/mcp',
  server_name: 'helpdesk',
  server_version: '1.0.0',
  requires_connection: true,
  config_schema: null,
  enabled: true,
  refreshed_at: null,
  refresh_error: null,
  operations: [
    { id: 'o1', name: 'read_thread', effect: 'read' },
    { id: 'o2', name: 'create_internal_note', effect: 'write' },
  ],
}
const QUEUE = {
  id: 'c1',
  name: 'alpha-queue',
  namespace: 'alpha',
  provider: 'helpdesk',
  config: { queue: 'alpha' },
  secret_set: true,
  allowed_operations: ['read_thread'],
  enabled: true,
  data_class: 'internal',
  created_at: '2026-11-28T00:00:00Z',
}

describe('Connections', () => {
  it('an admin creates a read-only connection with a secret that is not shown again', async () => {
    const api = stubApi({
      'GET /api/connections': [],
      'GET /api/tools': [{ ...HELPDESK, kind: 'builtin', name: 'yorath', id: 'p0' }, HELPDESK],
      'POST /api/connections': { status: 201, body: QUEUE },
    })
    render(<Connections />)
    await userEvent.type(await screen.findByLabelText(/^Name/), 'alpha-queue')
    await userEvent.type(screen.getByLabelText(/^Settings/), '{{"queue": "alpha"}')
    await userEvent.type(screen.getByLabelText(/^Secret/), 'hd-token')
    await userEvent.click(screen.getByRole('checkbox', { name: /read_thread/ }))
    await userEvent.selectOptions(screen.getByLabelText(/^Class/), 'internal')
    await userEvent.click(screen.getByRole('button', { name: 'Create connection' }))
    expect(api.bodyOf('POST /api/connections')).toEqual({
      name: 'alpha-queue',
      provider: 'helpdesk',
      config: { queue: 'alpha' },
      secret: 'hd-token',
      allowed_operations: ['read_thread'],
      data_class: 'internal',
    })
    expect(await screen.findByText('alpha-queue: allows read_thread')).toBeInTheDocument()
    expect(screen.queryByDisplayValue('hd-token')).not.toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('an admin allows one more operation and disables a connection', async () => {
    const api = stubApi({
      'GET /api/connections': [QUEUE],
      'GET /api/tools': [HELPDESK],
      'PATCH /api/connections/c1': (body: unknown) => ({
        status: 200,
        body: { ...QUEUE, ...(body as object) },
      }),
      'PUT /api/connections/c1/enabled': { status: 200, body: { ...QUEUE, enabled: false } },
    })
    render(<Connections />)
    const table = await screen.findByRole('table', { name: 'Connections' })
    expect(within(table).getByText('set')).toBeInTheDocument() // the secret: only whether it is set
    await userEvent.click(within(table).getByRole('checkbox', { name: 'alpha-queue: create_internal_note' }))
    expect(api.bodyOf('PATCH /api/connections/c1')).toEqual({
      allowed_operations: ['read_thread', 'create_internal_note'],
    })
    await userEvent.click(within(table).getByRole('button', { name: 'Disable alpha-queue' }))
    expect(api.bodyOf('PUT /api/connections/c1/enabled')).toEqual({ enabled: false })
    expect(await screen.findByText('alpha-queue disabled')).toBeInTheDocument()
  })
})
