import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { stubApi } from '../test/stub-api'
import { BindingsEditor } from './Deployment'
import type { AgentInfo } from './api'

const REQUIRES = {
  conversation: {
    kind: 'channel',
    operations: ['read_thread', 'create_internal_note'],
    max_class: null,
    optional: false,
  },
  notes: { kind: 'tool', operations: ['create_note'], max_class: null, optional: true },
  model: { kind: 'model', operations: [], max_class: 'internal', optional: false },
}
const DESK = {
  id: 'a7',
  name: 'desk-agent',
  display_name: 'desk-agent',
  description: '',
  hosting: 'managed',
  mode: 'delegated',
  enabled: true,
  runtime: 'native',
  control_level: 'tool',
  owner: null,
  service_account: null,
  revision: {
    id: 'r7',
    revision_no: 1,
    path: 'desk-agent.md',
    content_sha256: 'x',
    created_at: '',
    card: { requires: REQUIRES, triggers: ['chat'] },
  },
  executions: { total: 0, by_status: {}, last_at: null },
  cost_usd: '0',
  deployment: null,
} as unknown as AgentInfo
const OPTIONS = {
  tools: [],
  assets: [],
  models: [{ name: 'local/default', model_id: 'qwen3.5:4b', external: false }],
  operations: [
    {
      ref: 'notes.create_note',
      provider: 'notes',
      name: 'create_note',
      effect: 'write',
      requires_connection: false,
    },
    {
      ref: 'notes.list_notes',
      provider: 'notes',
      name: 'list_notes',
      effect: 'read',
      requires_connection: false,
    },
  ],
  connections: [
    {
      id: 'c1',
      name: 'alpha-queue',
      provider: 'helpdesk',
      allowed_operations: ['read_thread'],
      enabled: true,
    },
  ],
}

describe('Deployment bindings', () => {
  it('a channel slot is bound to a connection and a tool slot to a catalog operation; the check names what is missing', async () => {
    const problems = [
      {
        slot: 'conversation',
        code: 'operation_not_allowed',
        operation: 'create_internal_note',
        detail: 'slot conversation: connection alpha-queue does not allow create_internal_note',
      },
    ]
    const api = stubApi({
      'GET /api/agents/options': OPTIONS,
      'POST /api/deployments': { status: 201, body: { id: 'd7', status: 'draft', problems: [] } },
      'POST /api/deployments/d7/activate': {
        status: 422,
        body: {
          detail: { code: 'check_failed', message: 'slot conversation: operation_not_allowed', problems },
        },
      },
    })
    render(<BindingsEditor agent={DESK} agents={[]} onDone={() => {}} />)
    const channel = await screen.findByRole('group', { name: /Slot conversation/ })
    // a channel slot offers the connections of the Namespace, with what each allows
    expect(within(channel).getByRole('checkbox', { name: /alpha-queue/ })).toBeInTheDocument()
    expect(within(channel).getByText('connection of helpdesk: read_thread')).toBeInTheDocument()
    await userEvent.click(within(channel).getByRole('checkbox', { name: /alpha-queue/ }))
    const notes = screen.getByRole('group', { name: /Slot notes/ })
    // only the operation the header names; list_notes is not offered
    expect(
      within(notes)
        .getAllByRole('checkbox')
        .map((c) => c.parentElement?.textContent),
    ).toEqual([' notes.create_note write'])
    await userEvent.click(within(notes).getByRole('checkbox', { name: /notes.create_note/ }))
    await userEvent.click(within(screen.getByRole('group', { name: /Slot model/ })).getByRole('checkbox'))
    await userEvent.click(screen.getByRole('button', { name: 'Save and check' }))
    expect(api.bodyOf('POST /api/deployments')).toEqual({
      agent: 'desk-agent',
      bindings: { conversation: ['alpha-queue'], notes: ['notes.create_note'], model: ['local/default'] },
    })
    const report = await screen.findByRole('list', { name: 'Check problems' })
    expect(report).toHaveTextContent(
      'slot conversation: operation_not_allowed — slot conversation: connection alpha-queue does not allow create_internal_note',
    )
    api.assertAllAnswered()
  })
})
