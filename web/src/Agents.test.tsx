import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import Agents from './Agents'
import { stubApi } from '../test/stub-api'

const REQUIRES = {
  docs: { kind: 'data', operations: ['search', 'read'], max_class: 'confidential', optional: true },
  records: { kind: 'data', operations: ['query'], max_class: 'confidential', optional: true },
  model: { kind: 'model', operations: [], max_class: 'confidential', optional: false },
  research: { kind: 'agent', operations: [], max_class: null, optional: true },
}
const AGENT = {
  id: 'a1',
  name: 'document-assistant',
  display_name: 'Document Assistant',
  description: 'Answers from documents',
  hosting: 'managed',
  mode: 'delegated',
  enabled: true,
  runtime: 'native',
  control_level: 'tool',
  owner: null,
  service_account: null,
  revision: {
    id: 'r1',
    revision_no: 3,
    path: 'document-assistant.md',
    content_sha256: 'x',
    created_at: '',
    card: { requires: REQUIRES, triggers: ['chat'] },
  },
  executions: { total: 2, by_status: { succeeded: 1, failed: 1 }, last_at: '2026-11-05T01:00:00Z' },
  cost_usd: '0.5',
  deployment: {
    id: 'd1',
    namespace: 'default',
    agent: 'document-assistant',
    status: 'active',
    revision_policy: 'latest',
    revision_no: 3,
    latest_revision_no: 3,
    requires: REQUIRES,
    bindings: {
      docs: ['team-docs'],
      records: ['hr-vacations'],
      model: ['local/default', 'openrouter/default'],
      research: ['research-agent'],
    },
    problems: [] as { slot: string; code: string; detail: string }[],
    customized: false,
  },
}
const OFF = { ...AGENT, id: 'a2', name: 'research-agent', display_name: 'Research Agent', enabled: false }
const RUN = {
  id: 'x1',
  status: 'failed',
  trigger: 'user_message',
  created_at: '2026-11-05T01:00:00Z',
  finished_at: null,
  initiated_by: { id: 'u', display_name: 'Anna', kind: 'user' },
  effective_principal: { id: 'u', display_name: 'Anna', kind: 'user' },
  revision_no: 3,
  model: 'qwen3.5:4b',
  usage: { input_tokens: 10, output_tokens: 5 },
  cost_usd: '0.01',
  cost_estimated: true,
  max_data_class_seen: 'internal',
  parent_execution_id: null,
  outcome: null,
}

const SOURCE = {
  name: 'document-assistant',
  path: 'document-assistant.md',
  builtin: true,
  text: '---\nname: document-assistant\n---\nYou are an assistant.\n',
  instructions: 'You are an assistant.',
}
const OPTIONS = {
  tools: [
    { name: 'search_docs', description: 'Document search' },
    { name: 'web_search', description: 'Web search' },
  ],
  assets: [
    {
      id: 's1',
      name: 'team-docs',
      data_class: 'internal',
      kind: 'documents',
      namespace: 'default',
      granted: false,
    },
    {
      id: 's2',
      name: 'hr-vacations',
      data_class: 'confidential',
      kind: 'records',
      namespace: 'default',
      granted: false,
    },
    {
      id: 's3',
      name: 'regulations',
      data_class: 'internal',
      kind: 'documents',
      namespace: 'shared',
      granted: true,
    },
  ],
  models: [
    { name: 'local/default', model_id: 'qwen3.5:4b', external: false },
    { name: 'openrouter/default', model_id: 'openai/x', external: true },
  ],
  operations: [],
  connections: [],
}

describe('Own agent', () => {
  const card = {
    'GET /api/agents': [AGENT],
    'GET /api/agents/document-assistant/executions?limit=20': [],
    'GET /api/agents/document-assistant/source': SOURCE,
    'GET /api/agents/options': OPTIONS,
  }

  it('the card shows the example text; a built-in agent can’t be edited', async () => {
    stubApi(card)
    render(<Agents selected="document-assistant" onSelect={vi.fn()} />)
    expect(await screen.findByText(/name: document-assistant/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create from this' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
  })

  it('creating from an example takes the instruction and sources, doesn’t offer ask_agent', async () => {
    const api = stubApi({ ...card, 'POST /api/agents': { status: 201, body: {} } })
    const onSelect = vi.fn()
    render(<Agents selected="document-assistant" onSelect={onSelect} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Create from this' }))
    expect(await screen.findByLabelText('Instruction')).toHaveValue('You are an assistant.')
    expect(screen.queryByLabelText(/ask_agent/)).not.toBeInTheDocument()
    expect(screen.getByLabelText('Name')).toHaveValue('')

    await userEvent.type(screen.getByLabelText('Name'), 'faq-helper')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSelect).toHaveBeenCalledWith('faq-helper'))
    // the sources and models its Deployment binds here; no ask_agent
    expect(api.bodyOf('POST /api/agents')).toMatchObject({
      name: 'faq-helper',
      instructions: 'You are an assistant.',
      data: ['s1'], // hr-vacations needs query_records, which the options here do not offer
      tools: ['search_docs'],
      models: ['local/default', 'openrouter/default'],
    })
  })

  it('a new agent defaults to the local model only; a server rejection is visible', async () => {
    const api = stubApi({
      'GET /api/agents': [AGENT],
      'GET /api/agents/options': OPTIONS,
      'POST /api/agents': { status: 409, body: { detail: { code: 'agent_exists', message: 'name taken' } } },
    })
    render(<Agents onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Create agent' }))
    await userEvent.type(await screen.findByLabelText('Name'), 'faq-helper')
    await userEvent.type(screen.getByLabelText('Instruction'), 'Answer from the FAQ')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/name taken/)).toBeInTheDocument()
    expect(api.bodyOf('POST /api/agents')).toMatchObject({ models: ['local/default'] })
  })

  it('the "API key" checkbox goes into the form and is read from triggers when editing', async () => {
    const own = {
      ...AGENT,
      name: 'sales-bot',
      revision: {
        ...AGENT.revision,
        path: 'custom/sales-bot.md',
        card: { ...AGENT.revision.card, triggers: ['chat', 'api'] },
      },
    }
    const api = stubApi({
      'GET /api/agents': [own],
      'GET /api/agents/sales-bot/executions?limit=20': [],
      'GET /api/agents/sales-bot/source': { ...SOURCE, name: 'sales-bot', builtin: false },
      'GET /api/agents/options': OPTIONS,
      'PUT /api/agents/sales-bot': { ...own },
    })
    render(<Agents selected="sales-bot" onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    const box = await screen.findByRole('checkbox', { name: /Can be called with an API key/ })
    await waitFor(() => expect(box).toBeChecked())
    await userEvent.click(box)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.bodyOf('PUT /api/agents/sales-bot')).toMatchObject({ api: false }))
  })

  it('an own agent is edited in place', async () => {
    const own = {
      ...AGENT,
      name: 'faq-helper',
      revision: { ...AGENT.revision, path: 'custom/faq-helper.md' },
    }
    const api = stubApi({
      'GET /api/agents': [own],
      'GET /api/agents/faq-helper/executions?limit=20': [],
      'GET /api/agents/faq-helper/source': { ...SOURCE, name: 'faq-helper', builtin: false },
      'GET /api/agents/options': OPTIONS,
      'PUT /api/agents/faq-helper': { ...own },
    })
    render(<Agents selected="faq-helper" onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    expect(await screen.findByLabelText('Instruction')).toHaveValue('You are an assistant.')
    expect(screen.queryByLabelText('Name')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.bodyOf('PUT /api/agents/faq-helper')).toBeTruthy())
  })
})

describe('Agents', () => {
  it('shows status and mode; a disabled agent is marked', async () => {
    stubApi({ 'GET /api/agents': [AGENT, OFF] })
    render(<Agents onSelect={vi.fn()} />)
    const list = await screen.findByRole('list', { name: 'Installed agents' })
    expect(within(list).getAllByText('native · delegated · control: tool')).toHaveLength(2)
    // an idle agent is ready for a task and is green; a disabled one stays grey
    expect(within(list).getByText('Idle')).toHaveClass('a3-status--ok')
    expect(within(list).getByText('Disabled')).toHaveClass('a3-status--neutral')
    expect(screen.getByRole('button', { name: 'Create agent' })).toBeInTheDocument()
  })

  it('the toggle sends the new value and reloads the list', async () => {
    const api = stubApi({
      'GET /api/agents': [AGENT],
      'PATCH /api/agents/document-assistant': { enabled: false },
    })
    render(<Agents onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Disable: Document Assistant' }))
    expect(api.bodyOf('PATCH /api/agents/document-assistant')).toEqual({ enabled: false })
    expect(api.calls.filter((c) => c.key === 'GET /api/agents')).toHaveLength(2)
  })

  it('a click anywhere on the row opens the agent; the action button does not', async () => {
    stubApi({
      'GET /api/agents': [AGENT],
      'PATCH /api/agents/document-assistant': { enabled: false },
    })
    const onSelect = vi.fn()
    render(<Agents onSelect={onSelect} />)
    await userEvent.click(await screen.findByText('native · delegated · control: tool'))
    expect(onSelect).toHaveBeenCalledWith('document-assistant')
    onSelect.mockClear()
    await userEvent.click(screen.getByRole('button', { name: 'Disable: Document Assistant' }))
    expect(onSelect).not.toHaveBeenCalled()
  })

  it('a server rejection is shown, not swallowed', async () => {
    stubApi({
      'GET /api/agents': [AGENT],
      'PATCH /api/agents/document-assistant': { status: 403, body: {} },
    })
    render(<Agents onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Disable: Document Assistant' }))
    expect(await screen.findByText(/Could not update agent/)).toBeInTheDocument()
  })

  it('a connected agent that cannot start shows the reason from the core', async () => {
    const reason =
      'the agent needs a local model context window of 65536+ tokens, currently 8192. Use a node with a GPU (window 65,536) or a larger model window'
    stubApi({
      'GET /api/agents': [{ ...OFF, name: 'openclaw', display_name: 'openclaw' }],
      'PATCH /api/agents/openclaw': {
        status: 409,
        body: { detail: { code: 'context_too_small', message: reason } },
      },
    })
    render(<Agents onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Enable: openclaw' }))
    expect(await screen.findByText(`Agent openclaw can't be connected: ${reason}`)).toBeInTheDocument()
  })

  it('the card shows the slots bound in the Namespace and recent executions', async () => {
    const api = stubApi({
      'GET /api/cluster/outside-agents': { nodes: [] },
      'GET /api/agents': [AGENT],
      'GET /api/agents/document-assistant/executions?limit=20': [RUN],
      'GET /api/agents/document-assistant/source': SOURCE,
    })
    render(<Agents selected="document-assistant" onSelect={vi.fn()} />)
    const deployment = within(await screen.findByRole('region', { name: 'Deployment' }))
    expect(screen.getByText('native · delegated · control: tool')).toBeInTheDocument()
    expect(deployment.getByText('Active')).toBeInTheDocument()
    expect(deployment.getByText('local/default, openrouter/default')).toBeInTheDocument()
    expect(deployment.getByText('team-docs')).toBeInTheDocument()
    expect(deployment.getByText('data · search, read · ceiling confidential · optional')).toBeInTheDocument()
    expect(screen.getByText('2 (succeeded 1, failed 1)')).toBeInTheDocument()
    expect(await screen.findByText('error')).toBeInTheDocument()
    expect(screen.getByText('qwen3.5:4b')).toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('an empty list explains how an agent appears', async () => {
    stubApi({ 'GET /api/agents': [] })
    render(<Agents onSelect={vi.fn()} />)
    expect(await screen.findByText(/Create an agent/)).toBeInTheDocument()
  })

  it('a load error with retry', async () => {
    const api = stubApi({ 'GET /api/agents': { status: 500, body: {} } })
    render(<Agents onSelect={vi.fn()} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(api.calls.filter((c) => c.key === 'GET /api/agents')).toHaveLength(2)
  })
})

describe('The Deployment of the agent', () => {
  const base = {
    'GET /api/cluster/outside-agents': { nodes: [] },
    'GET /api/agents/document-assistant/executions?limit=20': [],
    'GET /api/agents/document-assistant/source': SOURCE,
  }

  it('a degraded Deployment shows the slot, the code and the text, and the bindings can be changed', async () => {
    const problem = {
      slot: 'records',
      code: 'operation_not_granted',
      detail: 'the grant of source hr-vacations to this Namespace was revoked (slot needs query)',
    }
    const degraded = {
      ...AGENT,
      deployment: { ...AGENT.deployment, status: 'degraded', problems: [problem] },
    }
    const api = stubApi({
      ...base,
      'GET /api/agents': [degraded],
      'GET /api/agents/options': OPTIONS,
      'PUT /api/deployments/d1/bindings': (body: unknown) => ({
        status: 200,
        body: { ...AGENT.deployment, bindings: (body as { bindings: object }).bindings, problems: [] },
      }),
    })
    render(<Agents selected="document-assistant" onSelect={vi.fn()} />)
    const problems = await screen.findByRole('list', { name: 'Check problems' })
    expect(within(problems).getByText(/operation_not_granted/)).toHaveTextContent(
      'slot records: operation_not_granted — the grant of source hr-vacations to this Namespace was revoked (slot needs query)',
    )
    expect(screen.getByText('Needs attention')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Change bindings' }))
    const records = await screen.findByRole('group', { name: /Slot records/ })
    await userEvent.click(within(records).getByRole('checkbox', { name: /hr-vacations/ }))
    const docs = screen.getByRole('group', { name: /Slot docs/ })
    // a granted source is offered by its Namespace and bound by id
    await userEvent.click(within(docs).getByRole('checkbox', { name: /shared\/regulations/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Save and check' }))
    expect(await screen.findByText('Check passed: the Deployment is active.')).toBeInTheDocument()
    expect(api.bodyOf('PUT /api/deployments/d1/bindings')).toEqual({
      bindings: {
        docs: ['team-docs', 's3'],
        records: [],
        model: ['local/default', 'openrouter/default'],
        research: [],
      },
    })
  })

  it('an agent not deployed here is deployed from the card and the check report names what is missing', async () => {
    const away = { ...AGENT, deployment: null }
    const problems = [{ slot: 'model', code: 'slot_unbound', detail: 'slot model is not bound' }]
    const api = stubApi({
      ...base,
      'GET /api/agents': [away],
      'GET /api/agents/options': OPTIONS,
      'POST /api/deployments': {
        status: 201,
        body: { ...AGENT.deployment, id: 'd9', status: 'draft', bindings: {} },
      },
      'POST /api/deployments/d9/activate': {
        status: 422,
        body: { detail: { code: 'check_failed', message: 'slot model: slot_unbound', problems } },
      },
    })
    render(<Agents selected="document-assistant" onSelect={vi.fn()} />)
    expect(await screen.findByText(/Not deployed in this Namespace/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Deploy here' }))
    const docs = await screen.findByRole('group', { name: /Slot docs/ })
    await userEvent.click(within(docs).getByRole('checkbox', { name: /team-docs/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Save and check' }))
    const report = within(await screen.findByRole('region', { name: 'Check report' }))
    expect(report.getByText(/slot_unbound/)).toHaveTextContent(
      'slot model: slot_unbound — slot model is not bound',
    )
    expect(api.bodyOf('POST /api/deployments')).toEqual({
      agent: 'document-assistant',
      bindings: { docs: ['team-docs'], records: [], model: [], research: [] },
    })
    api.assertAllAnswered()
  })
})
