import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { stubApi } from '../../test/stub-api'
import type { GatewayResource, GatewayStatus, NamespaceInfo } from '../api'
import Network from './Network'

const ALPHA: NamespaceInfo = {
  id: 'n1',
  name: 'alpha',
  enabled: true,
  roles: ['admin'],
  created_at: '2026-11-28T00:00:00Z',
}
const OFF: GatewayStatus = {
  mode: 'off',
  open: false,
  state: 'off',
  token_set: false,
  ca_ready: false,
  network: 'yorath_ns_alpha',
  proxy: 'http://gateway:3128',
  reported_at: null,
}
const RUNNING: GatewayStatus = {
  ...OFF,
  mode: 'enforce',
  state: 'running',
  token_set: true,
  ca_ready: true,
  reported_at: '2026-12-07T10:00:00Z',
}
const YORATH: GatewayResource = {
  id: 'r0',
  name: 'yorath',
  kind: 'local_data',
  protocol: 'http',
  hosts: ['yorath.alpha.yorath.internal'],
  upstream: 'http://core:8000',
  listen_port: null,
  auth_scheme: 'none',
  auth_header: null,
  auth_prefix: null,
  secret_set: false,
  access: 'write',
  paths: ['/api/v1/', '/v1/'],
  managed: true,
  enabled: true,
  template: null,
  created_at: '2026-12-07T09:00:00Z',
}
const CRM: GatewayResource = {
  ...YORATH,
  id: 'r1',
  name: 'crm',
  kind: 'external_service',
  hosts: ['crm.alpha.yorath.internal'],
  upstream: 'https://crm.example.com',
  auth_scheme: 'bearer',
  secret_set: true,
  access: 'read',
  paths: [],
  managed: false,
}
const PYPI = {
  name: 'pypi',
  title: 'Python Package Index',
  kind: 'external_service',
  hosts: ['pypi.org'],
  access: 'read',
}
const SECRET = 'crm-s3cr3t-value-41'
const TOKEN = 'yns_token-value-73'
const PEM = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n'

const routes = (status: GatewayStatus, resources: GatewayResource[]) => ({
  'GET /api/egress/status': status,
  'GET /api/egress/resources': resources,
  'GET /api/egress/templates': [PYPI],
  'GET /api/egress/flows?hours=24': [
    { resource: 'crm', host: 'crm.example.com', requests: 7, bytes: 10, last_at: '2026-12-07T09:30:00Z' },
    { resource: 'crm', host: 'crm.example.com', requests: 5, bytes: 10, last_at: '2026-12-07T08:30:00Z' },
  ],
  'GET /api/egress/ca': () => new Response(PEM),
})
const show = (report = vi.fn()) => {
  const view = render(<Network owner={false} current={ALPHA} report={report} />)
  return { ...view, report }
}
const mode = (name: string) => screen.getByRole('button', { name, pressed: true })

describe('Network: mode and state of the gateway', () => {
  it('switching the gateway on shows the resource yorath and follows the state until it runs', async () => {
    let status: GatewayStatus = OFF
    let asked = 0
    const api = stubApi({
      ...routes(OFF, []),
      'GET /api/egress/status': () => {
        // the node needs a moment: the first answer after the switch is still "pending"
        if (status.mode === 'enforce' && ++asked > 1) status = { ...status, state: 'running' }
        return { status: 200, body: status }
      },
      'GET /api/egress/resources': () => ({ status: 200, body: status.mode === 'off' ? [] : [YORATH] }),
      'PUT /api/egress/mode': () => {
        status = { ...OFF, mode: 'enforce', state: 'pending' }
        return { status: 200, body: { mode: 'enforce', token_set: false, open: false } }
      },
    })
    const { report } = show()
    expect(await screen.findByRole('button', { name: 'Off', pressed: true })).toBeInTheDocument()
    expect(screen.getByText(/The gateway is off\. Choose Enforce/)).toBeInTheDocument()
    expect(screen.queryByText('Connecting a runtime')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Issue a new token' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Enforce' }))
    expect(api.bodyOf('PUT /api/egress/mode')).toEqual({ mode: 'enforce' })
    expect(await screen.findByText('pending')).toBeInTheDocument()
    expect(mode('Enforce')).toBeInTheDocument()
    expect(screen.getByText('The runtime has no way out until the gateway is running.')).toBeInTheDocument()
    expect(within(screen.getByRole('table', { name: 'Resources' })).getByText('yorath')).toBeInTheDocument()
    // no reload of the page: the tab asks again by itself
    expect(await screen.findByText('running', {}, { timeout: 4500 })).toBeInTheDocument()
    expect(
      screen.queryByText('The runtime has no way out until the gateway is running.'),
    ).not.toBeInTheDocument()
    expect(report).toHaveBeenCalledWith('gateway of alpha: enforce')
    api.assertAllAnswered()
  }, 10_000)

  it('Learn is not sent without a confirmation, and a refusal of the core leaves the mode as it was', async () => {
    const api = stubApi({
      ...routes(RUNNING, [YORATH]),
      'PUT /api/egress/mode': {
        status: 409,
        body: { detail: { code: 'no_node', message: 'no node can run the gateway' } },
      },
    })
    show()
    await screen.findByRole('button', { name: 'Enforce', pressed: true })
    await userEvent.click(screen.getByRole('button', { name: 'Learn' }))
    expect(screen.getByText(/every address the runtime calls starts to pass/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(api.calls.filter((c) => c.key === 'PUT /api/egress/mode')).toEqual([])
    expect(mode('Enforce')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Learn' }))
    await userEvent.click(screen.getByRole('button', { name: 'Switch to Learn' }))
    expect(api.bodyOf('PUT /api/egress/mode')).toEqual({ mode: 'learn' })
    expect(await screen.findByRole('alert')).toHaveTextContent('no node can run the gateway')
    expect(mode('Enforce')).toBeInTheDocument()
  })

  it('mode Learn carries a warning for as long as it is on', async () => {
    stubApi(routes({ ...RUNNING, mode: 'learn', open: true }, [YORATH]))
    show()
    expect(await screen.findByText(/The Namespace is open: unknown addresses pass/)).toBeInTheDocument()
    expect(mode('Learn')).toBeInTheDocument()
  })
})

describe('Network: connecting a runtime and the token', () => {
  it('shows the network, the proxy and the certificate, and a new token once', async () => {
    const api = stubApi({
      ...routes(RUNNING, [YORATH]),
      'POST /api/egress/token': { status: 201, body: { token: TOKEN } },
    })
    const first = show()
    expect(await screen.findByText('yorath_ns_alpha')).toBeInTheDocument()
    expect(screen.getByLabelText('Proxy address')).toHaveTextContent('http://gateway:3128')
    const link = screen.getByRole('link', { name: 'Download the certificate' })
    expect(link).toHaveAttribute('download', 'yorath-ns-alpha.pem')
    expect(decodeURIComponent(link.getAttribute('href') ?? '')).toContain(PEM)
    expect(screen.getByText('issued')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Issue a new token' }))
    expect(screen.getByText(/The previous token stops working at once/)).toBeInTheDocument()
    expect(api.calls.filter((c) => c.key === 'POST /api/egress/token')).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Issue the token' }))
    expect(await screen.findByLabelText('Namespace token')).toHaveTextContent(TOKEN)
    expect(screen.getByText(/it is not stored and will not be shown again/)).toBeInTheDocument()
    expect(JSON.stringify({ ...localStorage })).not.toContain(TOKEN)
    expect(JSON.stringify({ ...sessionStorage })).not.toContain(TOKEN)
    expect(window.location.href).not.toContain(TOKEN)

    // leaving the tab and coming back: the value is gone, only "issued" is left
    first.unmount()
    show()
    expect(await screen.findByText('issued')).toBeInTheDocument()
    expect(document.body.textContent).not.toContain(TOKEN)
    expect(screen.queryByLabelText('Namespace token')).not.toBeInTheDocument()
  })
})

describe('Network: resources', () => {
  const fillCrm = async (upstream: string) => {
    await userEvent.click(screen.getByRole('button', { name: 'Add a resource' }))
    await userEvent.type(screen.getByLabelText(/^Name/), 'crm')
    await userEvent.type(screen.getByLabelText(/^Addresses in the scenario/), 'crm.alpha.yorath.internal')
    await userEvent.type(screen.getByLabelText(/^Real address/), upstream)
    await userEvent.click(screen.getByRole('radio', { name: /^read/ }))
    await userEvent.selectOptions(screen.getByLabelText('Authorization'), 'bearer')
    await userEvent.type(screen.getByLabelText(/^Secret/), SECRET)
    await userEvent.click(screen.getByRole('button', { name: 'Add resource' }))
  }

  it('a new resource appears with its right and "set", and the secret is nowhere on the page', async () => {
    let made = false
    const api = stubApi({
      ...routes(RUNNING, []),
      'GET /api/egress/resources': () => ({ status: 200, body: made ? [YORATH, CRM] : [YORATH] }),
      'POST /api/egress/resources': () => {
        made = true
        return { status: 201, body: CRM }
      },
    })
    show()
    await screen.findByRole('table', { name: 'Resources' })
    await fillCrm('https://crm.example.com')
    expect(api.bodyOf('POST /api/egress/resources')).toEqual({
      name: 'crm',
      kind: 'external_service',
      hosts: ['crm.alpha.yorath.internal'],
      upstream: 'https://crm.example.com',
      auth_scheme: 'bearer',
      auth_header: null,
      auth_prefix: null,
      secret: SECRET,
      access: 'read',
      paths: [],
    })
    const row = (await screen.findByText('Bearer · set')).closest('tr') as HTMLElement
    expect(within(row).getByText('crm')).toBeInTheDocument()
    expect(within(row).getByText('read')).toBeInTheDocument()
    expect(within(row).getByText(/^12 · /)).toBeInTheDocument() // 7 + 5 reads of the two hours
    expect(screen.queryByRole('form', { name: 'New resource' })).not.toBeInTheDocument()
    expect(document.body.innerHTML).not.toContain(SECRET)
  })

  it('a refusal of the core keeps the form open with what was typed and says why', async () => {
    stubApi({
      ...routes(RUNNING, [YORATH]),
      'POST /api/egress/resources': {
        status: 422,
        body: {
          detail: { code: 'upstream_denied', message: 'the address 169.254.169.254 is never allowed' },
        },
      },
    })
    show()
    await screen.findByRole('table', { name: 'Resources' })
    await fillCrm('http://169.254.169.254')
    const form = await screen.findByRole('form', { name: 'New resource' })
    expect(within(form).getByRole('alert')).toHaveTextContent('the address 169.254.169.254 is never allowed')
    expect(within(form).getByLabelText(/^Name/)).toHaveValue('crm')
    expect(within(form).getByLabelText(/^Real address/)).toHaveValue('http://169.254.169.254')
    expect(
      within(screen.getByRole('table', { name: 'Resources' })).queryByText('crm'),
    ).not.toBeInTheDocument()
  })

  it('a change without a secret keeps the stored one', async () => {
    const api = stubApi({
      ...routes(RUNNING, [YORATH, CRM]),
      'PATCH /api/egress/resources/crm': { ...CRM, access: 'write' },
    })
    show()
    await userEvent.click(await screen.findByRole('button', { name: 'Edit: crm' }))
    const form = screen.getByRole('form', { name: 'Change crm' })
    expect(within(form).getByLabelText(/^Secret/)).toHaveValue('')
    expect(within(form).getByLabelText(/^Name/)).toBeDisabled()
    await userEvent.click(within(form).getByRole('radio', { name: /^write/ }))
    await userEvent.click(within(form).getByRole('button', { name: 'Save resource' }))
    expect(api.bodyOf('PATCH /api/egress/resources/crm')).toEqual({
      kind: 'external_service',
      hosts: ['crm.alpha.yorath.internal'],
      upstream: 'https://crm.example.com',
      auth_scheme: 'bearer',
      auth_header: null,
      auth_prefix: null,
      access: 'write',
      paths: [],
    })
  })

  it('the resource yorath is only looked at and switched off; another one is deleted after a confirmation', async () => {
    const api = stubApi({
      ...routes(RUNNING, [YORATH, CRM]),
      'PUT /api/egress/resources/yorath/enabled': { ...YORATH, enabled: false },
      'DELETE /api/egress/resources/crm': new Response(null, { status: 204 }),
    })
    const { report } = show()
    await userEvent.click(await screen.findByRole('button', { name: 'Open: yorath' }))
    const form = screen.getByRole('form', { name: 'Resource yorath, made by Yorath' })
    expect(within(form).getByLabelText(/^Real address/)).toBeDisabled()
    expect(within(form).getByRole('radio', { name: /^write/ })).toBeDisabled()
    expect(within(form).queryByRole('button', { name: 'Save resource' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete: yorath' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Disable: yorath' }))
    expect(api.bodyOf('PUT /api/egress/resources/yorath/enabled')).toEqual({ enabled: false })

    await userEvent.click(screen.getByRole('button', { name: 'Delete: crm' }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(api.calls.filter((c) => c.key === 'DELETE /api/egress/resources/crm')).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Delete: crm' }))
    await userEvent.click(screen.getByRole('button', { name: 'Delete crm' }))
    await vi.waitFor(() => expect(report).toHaveBeenCalledWith('resource crm deleted'))
    expect(api.calls.filter((c) => c.key === 'DELETE /api/egress/resources/crm')).toHaveLength(1)
  })

  it('a mail resource is shown without a form: it is managed from the CLI', async () => {
    const mail = { ...CRM, id: 'r2', name: 'inbox', protocol: 'imap' as const, hosts: [], listen_port: 1143 }
    stubApi(routes(RUNNING, [YORATH, mail]))
    show()
    expect(await screen.findByText('imap, managed from the CLI')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Edit: inbox' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open: yorath' })).toBeInTheDocument()
  })
})

describe('Network: templates', () => {
  it('applying a template makes a read-only resource and marks the template as applied', async () => {
    let made = false
    const pypi = {
      ...CRM,
      id: 'r3',
      name: 'pypi',
      hosts: ['pypi.org'],
      upstream: null,
      auth_scheme: 'none' as const,
      secret_set: false,
      template: 'pypi',
    }
    const api = stubApi({
      ...routes(RUNNING, []),
      'GET /api/egress/resources': () => ({ status: 200, body: made ? [YORATH, pypi] : [YORATH] }),
      'POST /api/egress/resources': () => {
        made = true
        return { status: 201, body: pypi }
      },
    })
    show()
    expect(await screen.findByText(/open for reading\s+only/)).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: 'Apply: pypi' }))
    expect(api.bodyOf('POST /api/egress/resources')).toEqual({ template: 'pypi' })
    const applied = await screen.findByRole('button', { name: 'Apply: pypi' })
    await vi.waitFor(() => expect(applied).toBeDisabled())
    expect(applied).toHaveTextContent('Applied')
    const table = within(screen.getByRole('table', { name: 'Resources' }))
    const row = table.getAllByText('pypi')[0].closest('tr') as HTMLElement
    expect(within(row).getByText('read')).toBeInTheDocument()
  })
})
