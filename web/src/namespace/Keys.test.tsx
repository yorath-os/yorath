import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { stubApi } from '../../test/stub-api'
import type { ApiKey, NamespaceInfo } from '../api'
import Keys from './Keys'

const ALPHA: NamespaceInfo = {
  id: 'n1',
  name: 'alpha',
  enabled: true,
  roles: ['admin'],
  created_at: '2026-11-28T00:00:00Z',
}
const STATUS = {
  mode: 'enforce',
  open: false,
  state: 'running',
  token_set: true,
  ca_ready: true,
  network: 'yorath_ns_alpha',
  proxy: 'http://gateway:3128',
  reported_at: '2026-12-07T10:00:00Z',
}
const DEPLOYMENT = { id: 'd1', namespace: 'alpha', agent: 'icq-helpdesk', requires: {}, bindings: {} }
const dkey = (id: string, prefix: string, live = true) => ({
  id,
  prefix,
  created_at: '2026-12-01T00:00:00Z',
  expires_at: null,
  revoked_at: live ? null : '2026-12-02T00:00:00Z',
  last_used_at: null,
  last_used_from: null,
  live,
})
const MINE: ApiKey = {
  id: 'k1',
  name: 'laptop',
  prefix: 'yorath_key_AbCdEfG',
  user_id: 'u1',
  login: 'alice',
  created_at: '2026-12-01T00:00:00Z',
  last_used_at: null,
  revoked_at: null,
  agent: null,
  models: null,
  namespace_id: 'n1',
}
const EVES: ApiKey = {
  ...MINE,
  id: 'k2',
  name: 'bot',
  prefix: 'yorath_key_HiJkLmN',
  user_id: 'u2',
  login: 'eve',
}
const OLD: ApiKey = {
  ...MINE,
  id: 'k0',
  name: 'old',
  prefix: 'yorath_key_0000000',
  revoked_at: '2026-12-02T00:00:00Z',
}
const LOCAL = {
  id: 'm1',
  name: 'local/default',
  provider: 'ollama',
  external: false,
  data_classes: ['public'],
  context_length: 8192,
  grant_id: 'g1',
}
const VALUE = 'yorath_key_QrStUvW-the-whole-secret-value'
const ROUTES = {
  'GET /api/egress/status': STATUS,
  'GET /api/deployments': [DEPLOYMENT],
  'GET /api/deployments/d1/keys': [
    dkey('dk1', 'yrd_aaaaaaa'),
    dkey('dk2', 'yrd_bbbbbbb'),
    dkey('dk3', 'yrd_ccccccc', false),
  ],
  'GET /api/api-keys/namespace': [MINE, EVES, OLD],
  'GET /api/grants/models': [LOCAL],
}
const show = () => {
  const report = vi.fn()
  const view = render(<Keys owner={false} current={ALPHA} report={report} />)
  return { ...view, report }
}

describe('Keys of a Namespace', () => {
  it('shows the gateway token, the live Deployment keys and the API keys of the Namespace', async () => {
    const api = stubApi(ROUTES)
    show()
    const deployment = within(await screen.findByRole('table', { name: 'Deployment keys' }))
    expect(deployment.getByText('yrd_aaaaaaa…')).toBeInTheDocument()
    expect(deployment.getByText('yrd_bbbbbbb…')).toBeInTheDocument()
    expect(deployment.queryByText('yrd_ccccccc…')).not.toBeInTheDocument() // revoked
    expect(deployment.getAllByText('icq-helpdesk')).toHaveLength(2)
    const keys = within(screen.getByRole('table', { name: 'API keys' }))
    expect(
      within(keys.getByText('laptop').closest('tr') as HTMLElement).getByText('alice'),
    ).toBeInTheDocument()
    expect(within(keys.getByText('bot').closest('tr') as HTMLElement).getByText('eve')).toBeInTheDocument()
    expect(keys.queryByText('old')).not.toBeInTheDocument()
    expect(screen.getByText('issued')).toBeInTheDocument()
    // the gateway is on: the keys work only from the Namespace network
    const notice = screen.getByText(/its keys are accepted only from the Namespace network/)
    expect(within(notice).getByRole('link', { name: 'Network' })).toHaveAttribute(
      'href',
      '#namespaces/network',
    )
    api.assertAllAnswered()
  })

  it('with the gateway off there is no such notice', async () => {
    stubApi({
      ...ROUTES,
      'GET /api/egress/status': { ...STATUS, mode: 'off', state: 'off', token_set: false },
    })
    show()
    expect(await screen.findByText('not issued')).toBeInTheDocument()
    expect(
      screen.queryByText(/its keys are accepted only from the Namespace network/),
    ).not.toBeInTheDocument()
  })

  it('a new API key is shown once and does not stay in the page after the tab is left', async () => {
    const made: ApiKey = {
      ...MINE,
      id: 'k3',
      name: 'codex',
      prefix: 'yorath_key_QrStUvW',
      models: ['local/default'],
    }
    let created = false
    const api = stubApi({
      ...ROUTES,
      'GET /api/api-keys/namespace': () => ({ status: 200, body: created ? [made, MINE] : [MINE] }),
      'POST /api/api-keys': () => {
        created = true
        return { status: 201, body: { ...made, key: VALUE } }
      },
    })
    const first = show()
    await userEvent.type(await screen.findByRole('textbox', { name: /^New API key/ }), 'codex')
    await userEvent.click(screen.getByRole('radio', { name: /Only these/ }))
    await userEvent.click(screen.getByRole('checkbox', { name: /local\/default/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Issue the key' }))
    expect(api.bodyOf('POST /api/api-keys')).toEqual({ name: 'codex', models: ['local/default'] })
    expect(api.calls.findLast((c) => c.key === 'POST /api/api-keys')?.namespace).toBe('default')
    expect(await screen.findByLabelText('Key')).toHaveTextContent(VALUE)
    const row = (await screen.findByText('codex')).closest('tr') as HTMLElement
    expect(within(row).getByText('local/default')).toBeInTheDocument()
    expect(within(row).getByText('alice')).toBeInTheDocument()
    expect(JSON.stringify({ ...localStorage })).not.toContain(VALUE)

    first.unmount()
    show()
    expect(await screen.findByText('codex')).toBeInTheDocument()
    expect(document.body.innerHTML).not.toContain(VALUE)
  })

  it('an admin revokes the key of another member after a confirmation', async () => {
    let revoked = false
    const api = stubApi({
      ...ROUTES,
      'GET /api/api-keys/namespace': () => ({ status: 200, body: revoked ? [MINE] : [MINE, EVES] }),
      'DELETE /api/api-keys/namespace/k2': () => {
        revoked = true
        return new Response(null, { status: 204 })
      },
    })
    const { report } = show()
    await userEvent.click(await screen.findByRole('button', { name: 'Revoke: bot of eve' }))
    expect(screen.getByText(/of eve stops working at once/)).toBeInTheDocument()
    expect(api.calls.filter((c) => c.key === 'DELETE /api/api-keys/namespace/k2')).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Revoke bot' }))
    await vi.waitFor(() => expect(report).toHaveBeenCalledWith('API key bot of eve revoked'))
    await vi.waitFor(() => expect(screen.queryByText('bot')).not.toBeInTheDocument())
    expect(screen.getByText('laptop')).toBeInTheDocument()
  })
})
