import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { stubApi } from '../test/stub-api'
import { DeploymentSection } from './Deployment'
import type { AgentInfo, DeploymentKeyInfo } from './api'

const SUPPORT = {
  contracts: { kind: 'data', operations: ['search', 'read'], max_class: 'confidential', optional: false },
  conversation: {
    kind: 'channel',
    operations: ['read_thread', 'create_internal_note'],
    max_class: null,
    optional: false,
  },
  model: { kind: 'model', operations: [], max_class: 'confidential', optional: false },
}
const MODEL_ONLY = { model: { kind: 'model', operations: [], max_class: null, optional: false } }

function agent(requires: Record<string, unknown>) {
  return {
    id: 'a1',
    name: 'contract-support',
    display_name: 'contract-support',
    description: '',
    hosting: 'external',
    mode: 'autonomous',
    enabled: true,
    runtime: 'dify',
    control_level: 'gateway',
    owner: null,
    service_account: null,
    revision: null,
    executions: { total: 0, by_status: {}, last_at: null },
    cost_usd: '0',
    deployment: {
      id: 'd1',
      namespace: 'alpha',
      agent: 'contract-support',
      status: 'active',
      revision_policy: 'latest',
      revision_no: 1,
      latest_revision_no: 1,
      requires,
      bindings: { contracts: ['contracts'], conversation: ['alpha-queue'], model: ['local/alpha-chat'] },
      problems: [],
      customized: true,
      runtime: 'dify',
      external: {
        data_class: 'confidential',
        chosen: null,
        runtime_ceiling: 'confidential',
        runs: 4,
        uncorrelated: 1,
      },
    },
  } as unknown as AgentInfo
}
const KEY: DeploymentKeyInfo = {
  id: 'k1',
  prefix: 'yrd_AbCdEfGh',
  created_at: '2026-11-28T08:00:00Z',
  expires_at: null,
  revoked_at: null,
  last_used_at: '2026-11-28T09:00:00Z',
  last_used_from: '198.51.100.7',
  live: true,
}

describe('External runtime card', () => {
  it('an agent on Dify shows the runtime, what Yorath controls and does not see, keys and a curl example', async () => {
    const api = stubApi({ 'GET /api/deployments/d1/keys': [KEY] })
    render(<DeploymentSection agent={agent(SUPPORT)} onEdit={() => {}} />)
    const card = within(await screen.findByRole('region', { name: 'External runtime' }))
    expect(card.getByRole('heading', { name: 'Dify · control: gateway' })).toBeInTheDocument()
    expect(card.getByText('the model and the data')).toBeInTheDocument()
    expect(
      card.getByText(
        'triggers, the workflow logic, other data sources and connections set up in the runtime itself',
      ),
    ).toBeInTheDocument()
    expect(card.getByText('25% of the calls came without X-Yorath-Run')).toBeInTheDocument()
    expect(card.getByLabelText('Example call')).toHaveTextContent(
      `curl https://${window.location.host}/api/v1/slots/contracts/search`,
    )
    const keys = within(await card.findByRole('list', { name: 'Keys' }))
    expect(keys.getByRole('listitem')).toHaveTextContent('yrd_AbCdEfGh… live')
    expect(keys.getByRole('listitem')).toHaveTextContent('from 198.51.100.7')
    api.assertAllAnswered()
  })

  it('issues a key and shows its value once; revoking reloads the list', async () => {
    let listed = [KEY]
    const api = stubApi({
      'GET /api/deployments/d1/keys': () => ({ status: 200, body: listed }),
      'POST /api/deployments/d1/keys': () => {
        listed = [KEY, { ...KEY, id: 'k2', prefix: 'yrd_ZyXwVuTs' }]
        return {
          status: 201,
          body: { ...KEY, id: 'k2', prefix: 'yrd_ZyXwVuTs', key: 'yrd_ZyXwVuTs-the-whole-value' },
        }
      },
      'DELETE /api/deployments/d1/keys/k1': () => {
        listed = [{ ...KEY, live: false, revoked_at: '2026-11-28T10:00:00Z' }, listed[1]]
        return new Response(null, { status: 204 })
      },
    })
    render(<DeploymentSection agent={agent(SUPPORT)} onEdit={() => {}} />)
    const card = within(await screen.findByRole('region', { name: 'External runtime' }))
    await userEvent.click(card.getByRole('button', { name: 'Issue a key' }))
    expect(await card.findByLabelText('New key')).toHaveTextContent('yrd_ZyXwVuTs-the-whole-value')
    expect(api.bodyOf('POST /api/deployments/d1/keys')).toEqual({ expires_at: null })
    await userEvent.click(card.getByRole('button', { name: 'Revoke yrd_AbCdEfGh' }))
    const keys = within(card.getByRole('list', { name: 'Keys' }))
    expect(await keys.findByText('revoked', { exact: false })).toBeInTheDocument()
    expect(keys.getAllByRole('listitem').map((li) => li.textContent?.split(',')[0])).toEqual([
      'yrd_AbCdEfGh… revoked',
      'yrd_ZyXwVuTs… live',
    ])
    api.assertAllAnswered()
  })

  it('a revision with only a model slot: Yorath controls the model', async () => {
    stubApi({ 'GET /api/deployments/d1/keys': [] })
    render(<DeploymentSection agent={agent(MODEL_ONLY)} onEdit={() => {}} />)
    const card = within(await screen.findByRole('region', { name: 'External runtime' }))
    expect(card.getByText('the model')).toBeInTheDocument()
    expect(card.queryByText('the model and the data')).not.toBeInTheDocument()
    expect(await card.findByText('No key: the workflow cannot call Yorath yet.')).toBeInTheDocument()
  })
})
