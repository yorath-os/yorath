import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { stubApi } from '../../test/stub-api'
import type { NamespaceInfo, NamespaceModel } from '../api'
import Models from './Models'

const ALPHA: NamespaceInfo = {
  id: 'n1',
  name: 'alpha',
  enabled: true,
  roles: ['admin'],
  created_at: '2026-11-28T00:00:00Z',
}
const LOCAL: NamespaceModel = {
  id: 'm1',
  name: 'local/default',
  provider: 'ollama',
  external: false,
  data_classes: ['public', 'internal', 'confidential', 'restricted'],
  context_length: 8192,
  grant_id: 'g1',
}
const OUTSIDE: NamespaceModel = {
  id: 'm2',
  name: 'openrouter/default',
  provider: 'openrouter',
  external: true,
  data_classes: ['public', 'internal'],
  context_length: 128000,
  grant_id: null,
}
const HELPDESK = {
  id: 'd1',
  namespace: 'alpha',
  agent: 'icq-helpdesk',
  status: 'active',
  revision_policy: 'latest',
  revision_no: 1,
  latest_revision_no: 1,
  requires: {
    model: { kind: 'model', operations: [], max_class: 'internal', optional: false },
    docs: { kind: 'data', operations: ['search'], max_class: 'internal', optional: false },
  },
  bindings: { model: ['local/default'], docs: ['local/default'] },
  problems: [],
  customized: true,
}

const show = (owner: boolean) => {
  const report = vi.fn()
  render(<Models owner={owner} current={ALPHA} report={report} />)
  return report
}

describe('Models of a Namespace', () => {
  it('the owner grants a model of the installation to the Namespace', async () => {
    let granted = false
    const api = stubApi({
      'GET /api/grants/models': () => ({
        status: 200,
        body: [LOCAL, granted ? { ...OUTSIDE, grant_id: 'g2' } : OUTSIDE],
      }),
      'GET /api/deployments': [],
      'POST /api/grants': () => {
        granted = true
        return { status: 201, body: { id: 'g2', resource_name: 'openrouter/default' } }
      },
    })
    const report = show(true)
    const table = await screen.findByRole('table', { name: 'Models of alpha' })
    expect(within(table).queryByText('openrouter/default')).not.toBeInTheDocument()
    expect(screen.getByText(/call only the models granted to it/)).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Model of the installation'), 'm2')
    await userEvent.click(screen.getByRole('button', { name: 'Grant to alpha' }))
    expect(api.bodyOf('POST /api/grants')).toEqual({
      resource_kind: 'model_resource',
      resource_id: 'm2',
      to_namespace: 'alpha',
      operations: ['invoke'],
    })
    const row = (await within(table).findByText('openrouter/default')).closest('tr') as HTMLElement
    expect(within(row).getByText('external: the request leaves the server')).toBeInTheDocument()
    expect(within(row).getByText('Public')).toBeInTheDocument()
    expect(within(row).getByText('Internal')).toBeInTheDocument()
    expect(within(row).queryByText('Confidential')).not.toBeInTheDocument()
    expect(report).toHaveBeenCalledWith('openrouter/default granted to alpha')
    expect(screen.queryByRole('button', { name: 'Grant to alpha' })).not.toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('an admin who is not the owner reads the list and has no grant or take-back button', async () => {
    const api = stubApi({ 'GET /api/grants/models': [LOCAL], 'GET /api/deployments': [HELPDESK] })
    show(false)
    const table = await screen.findByRole('table', { name: 'Models of alpha' })
    const row = within(table).getByText('local/default').closest('tr') as HTMLElement
    expect(within(row).getByText('icq-helpdesk')).toBeInTheDocument()
    expect(within(row).getByText('ollama')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Take back/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Grant/ })).not.toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('taking back a bound model names the Deployment before the confirmation', async () => {
    let revoked = false
    const api = stubApi({
      'GET /api/grants/models': () => ({ status: 200, body: revoked ? [] : [LOCAL] }),
      'GET /api/deployments': [HELPDESK],
      'DELETE /api/grants/g1': () => {
        revoked = true
        return new Response(null, { status: 204 })
      },
    })
    const report = show(true)
    await userEvent.click(await screen.findByRole('button', { name: 'Take back: local/default' }))
    expect(screen.getByText(/Bound in the Deployment of icq-helpdesk/)).toBeInTheDocument()
    expect(api.calls.filter((c) => c.key === 'DELETE /api/grants/g1')).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Take back local/default' }))
    expect(await screen.findByText(/its keys cannot call any model/)).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Models of alpha' })).not.toBeInTheDocument()
    expect(api.calls.filter((c) => c.key === 'DELETE /api/grants/g1')).toHaveLength(1)
    expect(report).toHaveBeenCalledWith('local/default taken back from alpha')
  })
})
