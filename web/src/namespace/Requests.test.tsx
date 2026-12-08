import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { stubApi } from '../../test/stub-api'
import type { GatewayRequest, NamespaceInfo } from '../api'
import Requests from './Requests'

const ALPHA: NamespaceInfo = {
  id: 'n1',
  name: 'alpha',
  enabled: true,
  roles: ['admin'],
  created_at: '2026-11-28T00:00:00Z',
}
const HTTPBIN: GatewayRequest = {
  id: 'q1',
  host: 'httpbin.org',
  port: 443,
  protocol: 'http',
  state: 'pending',
  hits: 3,
  first_seen: '2026-12-07T08:00:00Z',
  last_seen: '2026-12-07T09:00:00Z',
  resource: null,
  template: null,
}
const OTEL: GatewayRequest = { ...HTTPBIN, id: 'q2', host: 'otel.dify.ai', state: 'dismissed', hits: 40 }
const PYPI: GatewayRequest = { ...HTTPBIN, id: 'q3', host: 'pypi.org', hits: 2, template: 'pypi' }
const REFUSALS = [
  { at: '2026-12-07T09:00:00Z', method: 'GET', path: '/get', reason: 'no_resource', trace_id: null },
  { at: '2026-12-07T08:00:00Z', method: 'GET', path: '/get', reason: 'no_resource', trace_id: null },
]

const show = () => {
  const report = vi.fn()
  const decided = vi.fn()
  render(<Requests owner={false} current={ALPHA} report={report} onDecided={decided} />)
  return { report, decided }
}
const openRequest = async (address: string) =>
  userEvent.click(await screen.findByRole('row', { name: `Open the request ${address}` }))

describe('Requests', () => {
  it('lists the pending ones first and the others under their own filter', async () => {
    const api = stubApi({ 'GET /api/egress/requests': [HTTPBIN, OTEL] })
    show()
    const table = await screen.findByRole('table', { name: 'Resource requests' })
    const row = within(table).getByText('httpbin.org:443').closest('tr') as HTMLElement
    expect(within(row).getByText('3')).toBeInTheDocument()
    expect(within(table).queryByText('otel.dify.ai:443')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pending · 1', pressed: true })).toBeInTheDocument()
    expect(screen.getByText(/stays closed in\s+mode Learn too/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Dismissed · 1' }))
    const dismissed = within(screen.getByRole('table', { name: 'Resource requests' }))
    expect(dismissed.getByText('otel.dify.ai:443')).toBeInTheDocument()
    expect(dismissed.queryByText('httpbin.org:443')).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Learned · 0' }))
    expect(screen.getByText('No address was let through in mode Learn.')).toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('an empty list says where requests come from', async () => {
    stubApi({ 'GET /api/egress/requests': [] })
    show()
    expect(
      await screen.findByText(/A request appears when a runtime of this Namespace calls/),
    ).toBeInTheDocument()
  })

  it('the card of a request shows its last refusals', async () => {
    const api = stubApi({
      'GET /api/egress/requests': [HTTPBIN],
      'GET /api/egress/requests/q1/events': REFUSALS,
    })
    show()
    await openRequest('httpbin.org:443')
    const refusals = await screen.findByRole('table', { name: 'Last refusals' })
    const rows = within(refusals).getAllByRole('row').slice(1)
    expect(rows).toHaveLength(2)
    for (const row of rows) {
      expect(within(row).getByText('GET')).toBeInTheDocument()
      expect(within(row).getByText('/get')).toBeInTheDocument()
      expect(within(row).getByText('no_resource')).toBeInTheDocument()
    }
    expect(screen.getByText('First call')).toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('a request a template would open names it and offers to apply it', async () => {
    const api = stubApi({
      'GET /api/egress/requests': [PYPI],
      'GET /api/egress/requests/q3/events': [],
      'POST /api/egress/resources': { status: 201, body: { name: 'pypi' } },
    })
    const { report, decided } = show()
    expect(await screen.findByText('template pypi')).toBeInTheDocument()
    await openRequest('pypi.org:443')
    await userEvent.click(await screen.findByRole('button', { name: 'Apply the template pypi' }))
    expect(api.bodyOf('POST /api/egress/resources')).toEqual({ template: 'pypi' })
    await vi.waitFor(() => expect(decided).toHaveBeenCalledTimes(1))
    expect(report).toHaveBeenCalledWith('resource pypi added from the template, read only')
  })

  it('approval needs the right chosen explicitly and makes the request a resource', async () => {
    let approved = false
    const api = stubApi({
      'GET /api/egress/requests': () => ({
        status: 200,
        body: [approved ? { ...HTTPBIN, state: 'approved', resource: 'httpbin' } : HTTPBIN],
      }),
      'GET /api/egress/requests/q1/events': REFUSALS,
      'POST /api/egress/requests/q1/approve': () => {
        approved = true
        return { status: 201, body: { name: 'httpbin' } }
      },
    })
    const { report, decided } = show()
    await openRequest('httpbin.org:443')
    await userEvent.click(await screen.findByRole('button', { name: 'Approve…' }))
    const form = screen.getByRole('form', { name: 'Approve httpbin.org:443' })
    expect(within(form).getByLabelText('Address the runtime called')).toHaveValue('httpbin.org:443')
    expect(within(form).getByRole('radio', { name: /^read/ })).not.toBeChecked()
    expect(within(form).getByRole('radio', { name: /^write/ })).not.toBeChecked()
    await userEvent.type(within(form).getByLabelText(/^Name/), 'httpbin')
    await userEvent.click(within(form).getByRole('button', { name: 'Approve' }))
    expect(within(form).getByRole('alert')).toHaveTextContent('Choose read or write')
    expect(api.calls.filter((c) => c.key === 'POST /api/egress/requests/q1/approve')).toEqual([])

    await userEvent.click(within(form).getByRole('radio', { name: /^read/ }))
    await userEvent.click(within(form).getByRole('button', { name: 'Approve' }))
    expect(api.bodyOf('POST /api/egress/requests/q1/approve')).toEqual({
      name: 'httpbin',
      kind: 'external_service',
      upstream: null,
      auth_scheme: 'none',
      auth_header: null,
      auth_prefix: null,
      access: 'read',
      paths: [],
    })
    await vi.waitFor(() => expect(decided).toHaveBeenCalledTimes(1))
    expect(report).toHaveBeenCalledWith('httpbin.org:443 approved as the resource httpbin, read')
    expect(await screen.findByRole('button', { name: 'Pending · 0', pressed: true })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Approved · 1' }))
    expect(screen.getByText('resource httpbin')).toBeInTheDocument()
    await openRequest('httpbin.org:443')
    expect(await screen.findByRole('link', { name: 'httpbin' })).toHaveAttribute(
      'href',
      '#namespaces/network',
    )
    expect(screen.queryByRole('button', { name: 'Approve…' })).not.toBeInTheDocument()
  })

  it('a taken name keeps the form open, says why and decides nothing', async () => {
    const api = stubApi({
      'GET /api/egress/requests': [HTTPBIN],
      'GET /api/egress/requests/q1/events': [],
      'POST /api/egress/requests/q1/approve': {
        status: 409,
        body: { detail: { code: 'conflict', message: 'a resource crm already exists here' } },
      },
    })
    const { decided } = show()
    await openRequest('httpbin.org:443')
    await userEvent.click(await screen.findByRole('button', { name: 'Approve…' }))
    const form = screen.getByRole('form', { name: 'Approve httpbin.org:443' })
    await userEvent.type(within(form).getByLabelText(/^Name/), 'crm')
    await userEvent.click(within(form).getByRole('radio', { name: /^write/ }))
    await userEvent.click(within(form).getByRole('button', { name: 'Approve' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('a resource crm already exists here')
    expect(api.calls.filter((c) => c.key === 'POST /api/egress/requests/q1/approve')).toHaveLength(1)
    expect(within(form).getByLabelText(/^Name/)).toHaveValue('crm')
    expect(screen.getByRole('button', { name: 'Pending · 1', pressed: true })).toBeInTheDocument()
    expect(decided).not.toHaveBeenCalled()
  })

  it('a request is dismissed only after a confirmation', async () => {
    let dismissed = false
    const api = stubApi({
      'GET /api/egress/requests': () => ({
        status: 200,
        body: [dismissed ? { ...HTTPBIN, state: 'dismissed' } : HTTPBIN],
      }),
      'GET /api/egress/requests/q1/events': [],
      'POST /api/egress/requests/q1/dismiss': () => {
        dismissed = true
        return new Response(null, { status: 204 })
      },
    })
    const { decided } = show()
    await openRequest('httpbin.org:443')
    await userEvent.click(await screen.findByRole('button', { name: 'Dismiss…' }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(api.calls.filter((c) => c.key === 'POST /api/egress/requests/q1/dismiss')).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss…' }))
    await userEvent.click(screen.getByRole('button', { name: 'Dismiss httpbin.org' }))
    await vi.waitFor(() => expect(decided).toHaveBeenCalledTimes(1))
    expect(await screen.findByRole('button', { name: 'Dismissed · 1' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pending · 0', pressed: true })).toBeInTheDocument()
    expect(screen.queryByText('httpbin.org:443')).not.toBeInTheDocument()
  })
})
