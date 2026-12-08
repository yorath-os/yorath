import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { stubApi } from '../test/stub-api'
import Namespaces from './Namespaces'
import type { NamespaceInfo } from './api'

// The screen with its tab kept where the shell keeps it: outside, as the address does
function Screen({
  owner = false,
  current,
  tab: first,
  pending = 0,
  onCreated = () => {},
}: {
  owner?: boolean
  current: NamespaceInfo
  tab?: string
  pending?: number
  onCreated?: () => void
}) {
  const [tab, setTab] = useState<string | undefined>(first)
  return (
    <Namespaces
      owner={owner}
      current={current}
      namespaces={[ALPHA]}
      tab={tab}
      pendingRequests={pending}
      onTab={setTab}
      onCreated={onCreated}
      onRequestsDecided={() => {}}
    />
  )
}
const openTab = (name: string) => userEvent.click(screen.getByRole('tab', { name }))

const ALPHA: NamespaceInfo = {
  id: 'n1',
  name: 'alpha',
  enabled: true,
  roles: ['admin'],
  created_at: '2026-11-28T00:00:00Z',
}
const MEMBERS = [{ user_id: 'u2', login: 'eve', display_name: 'Eve', roles: ['editor'] }]
const GRANT = {
  id: 'g1',
  resource_kind: 'data_asset',
  resource_id: 'a1',
  resource_name: 'contracts',
  from_namespace: 'alpha',
  to_namespace: 'beta',
  operations: ['search'],
  granted_by: 'u1',
  created_at: '2026-11-28T00:00:00Z',
  revoked_at: null,
}
const ASSET = {
  id: 'a1',
  name: 'contracts',
  kind: 'documents',
  description: null,
  data_class: 'confidential',
  access_rules: {},
  enabled: true,
  documents: 1,
  records: 0,
}
const ROUTES = {
  'GET /api/namespaces/alpha/members': MEMBERS,
  'GET /api/grants': [GRANT],
  'GET /api/data/assets': [ASSET],
}

describe('Namespaces', () => {
  it('an admin adds a member with roles and grants a source of its Namespace', async () => {
    const api = stubApi({
      ...ROUTES,
      'PUT /api/namespaces/alpha/members/noah': { login: 'noah', roles: ['editor', 'operator'] },
      'POST /api/grants': { status: 201, body: { ...GRANT, id: 'g2', operations: ['read', 'search'] } },
    })
    render(<Screen current={ALPHA} />)
    await openTab('Members')
    const members = await screen.findByRole('table', { name: 'Members of alpha' })
    expect(within(members).getByText('editor')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create' })).not.toBeInTheDocument() // the owner's

    await userEvent.type(screen.getByLabelText(/^Login/), 'noah')
    await userEvent.click(screen.getByRole('checkbox', { name: 'editor' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'operator' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save member' }))
    expect(api.bodyOf('PUT /api/namespaces/alpha/members/noah')).toEqual({ roles: ['editor', 'operator'] })

    await openTab('Grants')
    await userEvent.type(await screen.findByLabelText('To Namespace'), 'beta')
    await userEvent.click(screen.getByRole('checkbox', { name: 'search' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'read' }))
    await userEvent.click(screen.getByRole('button', { name: 'Grant' }))
    expect(api.bodyOf('POST /api/grants')).toEqual({
      resource_kind: 'data_asset',
      resource_id: 'a1',
      to_namespace: 'beta',
      operations: ['search', 'read'],
    })
    expect(await screen.findByText('contracts → beta: search, read')).toBeInTheDocument()
    api.assertAllAnswered()
  })

  it('a refused grant says why and a live grant is revoked', async () => {
    const api = stubApi({
      ...ROUTES,
      'POST /api/grants': {
        status: 409,
        body: { detail: { code: 'grant_exists', message: 'revoke the live grant to change its operations' } },
      },
      'DELETE /api/grants/g1': new Response(null, { status: 204 }),
    })
    render(<Screen current={ALPHA} tab="grants" />)
    await screen.findByRole('table', { name: 'Grants' })
    await userEvent.type(screen.getByLabelText('To Namespace'), 'beta')
    await userEvent.click(screen.getByRole('checkbox', { name: 'search' }))
    await userEvent.click(screen.getByRole('button', { name: 'Grant' }))
    expect(
      await screen.findByText('grant to beta: revoke the live grant to change its operations'),
    ).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Revoke' }))
    expect(await screen.findByText('grant to beta revoked')).toBeInTheDocument()
    expect(api.calls.filter((c) => c.key === 'DELETE /api/grants/g1')).toHaveLength(1)
    api.assertAllAnswered()
  })

  it('the owner creates a Namespace; a plain member sees no members or grants', async () => {
    const created = vi.fn()
    const api = stubApi({
      ...ROUTES,
      'POST /api/namespaces': { status: 201, body: { ...ALPHA, name: 'gamma' } },
    })
    const { unmount } = render(<Screen owner current={{ ...ALPHA, roles: [] }} onCreated={created} />)
    await userEvent.type(await screen.findByLabelText(/^New Namespace/), 'gamma')
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    expect(api.bodyOf('POST /api/namespaces')).toEqual({ name: 'gamma' })
    expect(await screen.findByText('Namespace gamma created with the default policies')).toBeInTheDocument()
    expect(created).toHaveBeenCalledTimes(1)
    unmount()

    const member = stubApi({})
    render(<Screen current={{ ...ALPHA, roles: [] }} />)
    expect(await screen.findByRole('table', { name: 'Namespaces' })).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Members of alpha' })).not.toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Grants' })).not.toBeInTheDocument()
    expect(member.calls).toEqual([])
  })

  it('a link to a tab opens that tab of the Namespace', async () => {
    const api = stubApi({ 'GET /api/egress/requests': [] })
    render(<Screen current={ALPHA} tab="requests" />)
    expect(await screen.findByText('No requests')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Requests' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'false')
    expect(api.calls.map((c) => [c.key, c.namespace])).toEqual([['GET /api/egress/requests', 'default']])
    api.assertAllAnswered()
  })

  it('an editor gets no gateway tabs and no gateway call, even by the address of one', async () => {
    const api = stubApi({})
    render(<Screen current={{ ...ALPHA, roles: ['editor'] }} tab="network" />)
    expect(await screen.findByRole('table', { name: 'Namespaces' })).toBeInTheDocument()
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument()
    expect(screen.queryByText('Gateway mode')).not.toBeInTheDocument()
    expect(api.calls).toEqual([])
    // the same address for the admin of the Namespace does open the tab and asks the gateway
    const admin = stubApi({})
    render(<Screen current={ALPHA} tab="network" />)
    expect(await screen.findByRole('tab', { name: 'Network' })).toHaveAttribute('aria-selected', 'true')
    await vi.waitFor(() => expect(admin.calls.map((c) => c.key)).toContain('GET /api/egress/status'))
  })

  it('the Requests tab carries the number of waiting requests, 99+ at most, and none at zero', async () => {
    stubApi({})
    const few = render(<Screen current={ALPHA} pending={3} />)
    const tab = await screen.findByRole('tab', { name: /^Requests/ })
    expect(within(tab).getByLabelText('3 waiting for a decision')).toHaveTextContent('3')
    few.unmount()
    const many = render(<Screen current={ALPHA} pending={250} />)
    expect(
      within(screen.getByRole('tab', { name: /^Requests/ })).getByLabelText(/250 waiting/),
    ).toHaveTextContent('99+')
    many.unmount()
    render(<Screen current={ALPHA} pending={0} />)
    expect(screen.getByRole('tab', { name: /^Requests/ }).textContent).toBe('Requests')
    expect(screen.getByRole('tab', { name: 'Network' }).textContent).toBe('Network')
  })
})
