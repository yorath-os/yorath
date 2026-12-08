import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, test, vi } from 'vitest'
import App from './App'
import { stubApi } from '../test/stub-api'

const OWNER = {
  authenticated: true,
  id: 'u1',
  login: 'alex',
  display_name: 'Alex',
  role: 'owner',
  department: null,
  is_active: true,
}
const MEMBER = { ...OWNER, login: 'anna', display_name: 'Anna', role: 'member' }
const DEFAULT_NS = { id: 'n0', name: 'default', enabled: true, created_at: '2026-11-28T00:00:00Z' }
const CHAT = {
  'GET /api/chat/agents': [],
  'GET /api/chat/conversations': [],
  'GET /api/namespaces': [{ ...DEFAULT_NS, roles: [] }],
}
const GATEWAY = {
  mode: 'off',
  open: false,
  state: 'off',
  token_set: false,
  ca_ready: false,
  network: 'yorath_ns_default',
  proxy: 'http://gateway:3128',
  reported_at: null,
}
const SETUP_DONE = {
  'GET /api/setup/status': { setup_completed: true },
  'GET /api/egress/status': GATEWAY, // the menu asks for the gateway of the Namespace: it is off
  'GET /api/desk/summary': { status: 500, body: {} },
  'GET /api/namespaces': [{ ...DEFAULT_NS, roles: ['admin', 'approver', 'editor', 'operator'] }],
}

beforeEach(() => {
  window.location.hash = ''
})

const nav = () => screen.findByRole('navigation', { name: 'Main navigation' })

test('a member sees chat and none of the owner sections', async () => {
  stubApi({ 'GET /api/auth/me': MEMBER, ...CHAT })
  render(<App />)
  const menu = within(await nav())
  expect(menu.getByRole('link', { name: 'Chat' })).toBeInTheDocument()
  expect(menu.queryByRole('link', { name: 'Journal' })).not.toBeInTheDocument()
  expect(menu.queryByRole('link', { name: 'Data' })).not.toBeInTheDocument()
  expect(await screen.findByRole('heading', { name: /^Chat/ })).toBeInTheDocument()
})

test('a closed section opened by address shows a denial, not the content', async () => {
  window.location.hash = 'journal'
  const api = stubApi({ 'GET /api/auth/me': MEMBER, ...CHAT })
  render(<App />)
  expect(await screen.findByText('No access')).toBeInTheDocument()
  api.assertAllAnswered()
})

test('the section survives a page reload', async () => {
  window.location.hash = 'system'
  stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/health': { status: 'ok', checks: {} },
    'GET /api/version': {
      distribution: { name: 'yorath', version: '0.1.0', schema_version: 'x' },
      core: '0.1.0',
      build: 'b',
      schema_head: 'x',
      schema_matches_manifest: true,
      images: {},
      runtimes: {},
      models: {},
      plugins: [],
    },
  })
  render(<App />)
  expect(await screen.findByRole('heading', { name: 'System' })).toBeInTheDocument()
})

test('no search and no notifications: there is no feature behind them', async () => {
  stubApi({ 'GET /api/auth/me': MEMBER, ...CHAT })
  render(<App />)
  await nav()
  expect(screen.queryByRole('search')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Notifications/ })).not.toBeInTheDocument()
})

test('a wrong password keeps the sign-in window and shows an error', async () => {
  stubApi({
    'GET /api/auth/me': { authenticated: false, setup_required: false },
    'POST /api/auth/login': { status: 401, body: { detail: 'bad' } },
  })
  render(<App />)
  await userEvent.type(await screen.findByLabelText('Login'), 'anna')
  await userEvent.type(screen.getByLabelText('Password'), 'wrong-pass')
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Wrong login or password')
  expect(screen.getByRole('heading', { name: 'Yorath · Sign in' })).toBeInTheDocument()
})

const SETUP = {
  'GET /api/auth/me': { authenticated: false, setup_required: true },
  'POST /api/auth/setup': { status: 201, body: OWNER },
}

const fillOwner = async (password: string, confirm: string) => {
  await userEvent.type(await screen.findByLabelText('Name'), 'Alex')
  await userEvent.type(screen.getByLabelText('Login'), 'alex')
  await userEvent.type(screen.getByLabelText('Password'), password)
  await userEvent.type(screen.getByLabelText('Confirm password'), confirm)
  await userEvent.click(screen.getByRole('button', { name: 'Create and sign in' }))
}

test('owner creation: mismatched passwords are not sent', async () => {
  const api = stubApi(SETUP)
  render(<App />)
  await fillOwner('stand-pass-123', 'stand-pass-124')
  expect(await screen.findByText('Passwords do not match')).toBeInTheDocument()
  expect(api.calls.filter((c) => c.key === 'POST /api/auth/setup')).toHaveLength(0)
  expect(screen.getByRole('heading', { name: 'Yorath · Create the owner' })).toBeInTheDocument()
})

test('owner creation: matching passwords create the owner', async () => {
  const api = stubApi(SETUP)
  render(<App />)
  await fillOwner('stand-pass-123', 'stand-pass-123')
  await vi.waitFor(() =>
    expect(api.bodyOf('POST /api/auth/setup')).toEqual({
      login: 'alex',
      password: 'stand-pass-123',
      display_name: 'Alex',
      code: '',
    }),
  )
  expect(screen.queryByText('Passwords do not match')).not.toBeInTheDocument()
})

test('core unavailable: an error and retry', async () => {
  const api = stubApi({ 'GET /api/auth/me': { status: 500, body: {} } })
  render(<App />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Yorath core is not responding')
  await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(api.calls.filter((c) => c.key === 'GET /api/auth/me')).toHaveLength(2)
})

test('an unfinished setup takes the owner to the wizard', async () => {
  stubApi({
    'GET /api/auth/me': OWNER,
    'GET /api/setup/status': { setup_completed: false, models: {}, resources: [] },
    'GET /api/desk/summary': { status: 500, body: {} },
    'GET /api/setup/hardware': { status: 500, body: {} },
    'GET /api/setup/models': { status: 500, body: {} },
  })
  render(<App />)
  expect(await screen.findByText('Setup wizard')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'Data' })).not.toBeInTheDocument()
})

test('a screen crash keeps the menu', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  window.location.hash = 'data'
  stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/data/assets': [{ id: 'a', name: 'x', access_rules: {} }],
    'GET /api/data/documents': [{ id: 'd', status: 'new-status', filename: 'f' }],
  })
  render(<App />)
  expect(await screen.findByText('This screen failed to open')).toBeInTheDocument()
  expect(await nav()).toBeInTheDocument()
})

test('the top bar carries the Fork mark next to the word "yorath" in lower case (brand-green)', async () => {
  stubApi({ 'GET /api/auth/me': MEMBER, ...CHAT })
  render(<App />)
  await nav()
  const logo = within(screen.getByRole('banner')).getByText('yorath')
  expect(logo.closest('.a3-menubar__logo')?.querySelector('svg.a3-menubar__mark')).not.toBeNull()
})

test('the owner can replace provider keys after setup and sees the stored status on reload', async () => {
  let tavily = false
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/setup/provider-keys': () => ({ status: 200, body: { openrouter: true, tavily } }),
    'PUT /api/setup/openrouter': { warnings: ['pricing_unavailable'] },
    'PUT /api/setup/tavily': () => {
      tavily = true
      return { status: 200, body: { warning: 'Tavily is not reachable from this server' } }
    },
  })
  const app = render(<App />)
  // a section with sub-items is closed until it is opened or one of its pages is
  expect(within(await nav()).queryByRole('list', { name: 'System' })).not.toBeInTheDocument()
  await userEvent.click(within(await nav()).getByRole('button', { name: 'Expand: System' }))
  const system = within(await nav()).getByRole('list', { name: 'System' })
  await userEvent.click(within(system).getByRole('link', { name: 'Configuration' }))

  const openRouter = within(await screen.findByRole('form', { name: 'OpenRouter' }))
  const openRouterKey = openRouter.getByLabelText('OpenRouter API key')
  expect(openRouterKey).toHaveValue('')
  expect(openRouterKey).toHaveAttribute('type', 'password')
  expect(screen.getByText('Configured')).toBeInTheDocument()
  expect(screen.getByText('Not configured')).toBeInTheDocument()
  await userEvent.type(openRouterKey, 'sk-or-replacement')
  await userEvent.click(openRouter.getByRole('checkbox'))
  await userEvent.click(openRouter.getByRole('button', { name: 'Save key' }))
  expect(await screen.findByText('OpenRouter key saved.')).toBeInTheDocument()
  expect(screen.getByText('OpenRouter model prices could not be refreshed.')).toBeInTheDocument()
  expect(openRouterKey).toHaveValue('')
  expect(api.bodyOf('PUT /api/setup/openrouter')).toEqual({
    api_key: 'sk-or-replacement',
    consent: true,
  })
  expect(api.bodyOf('PUT /api/setup/tavily')).toBeUndefined()

  const search = within(screen.getByRole('form', { name: 'Tavily' }))
  await userEvent.type(search.getByLabelText('Tavily API key'), 'tvly-replacement')
  await userEvent.click(search.getByRole('checkbox'))
  await userEvent.click(search.getByRole('button', { name: 'Save key' }))
  expect(await screen.findByText('Tavily key saved.')).toBeInTheDocument()
  expect(screen.getByText('Tavily is not reachable from this server')).toBeInTheDocument()
  expect(screen.getAllByText('Configured')).toHaveLength(2)

  app.unmount()
  render(<App />)
  expect(await screen.findAllByText('Configured')).toHaveLength(2)
  expect(screen.getByLabelText('Tavily API key')).toHaveValue('')
  api.assertAllAnswered()
})

test('the owner can save an OpenRouter model with the existing provider key', async () => {
  window.location.hash = 'system-configuration'
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/setup/provider-keys': {
      openrouter: true,
      openrouter_model: 'openai/gpt-5.6-luna',
      tavily: false,
    },
    'PUT /api/setup/openrouter/model': { model_id: 'openai/gpt-5.5', warnings: [] },
  })
  render(<App />)
  const form = within(await screen.findByRole('form', { name: 'OpenRouter model' }))
  const model = form.getByLabelText('OpenRouter model ID')
  expect(model).toHaveValue('openai/gpt-5.6-luna')
  await userEvent.clear(model)
  await userEvent.type(model, 'openai/gpt-5.5')
  await userEvent.click(form.getByRole('button', { name: 'Save model' }))
  expect(await form.findByText('OpenRouter model saved.')).toBeInTheDocument()
  expect(form.getByText('openai/gpt-5.5')).toBeInTheDocument()
  expect(api.bodyOf('PUT /api/setup/openrouter/model')).toEqual({ model_id: 'openai/gpt-5.5' })
  expect(api.bodyOf('PUT /api/setup/openrouter')).toBeUndefined()
  api.assertAllAnswered()
})

test('a rejected replacement keeps the configured status and gives a specific error', async () => {
  window.location.hash = 'system-configuration'
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/setup/provider-keys': { openrouter: true, tavily: false },
    'PUT /api/setup/openrouter': { status: 422, body: { detail: 'invalid_api_key' } },
  })
  render(<App />)
  const openRouter = within(await screen.findByRole('form', { name: 'OpenRouter' }))
  await userEvent.type(openRouter.getByLabelText('OpenRouter API key'), 'sk-or-invalid-example')
  await userEvent.click(openRouter.getByRole('checkbox'))
  await userEvent.click(openRouter.getByRole('button', { name: 'Save key' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('OpenRouter rejected the key.')
  expect(screen.getByText('Configured')).toBeInTheDocument()
  api.assertAllAnswered()
})

test('a member cannot open Configuration directly or through the menu', async () => {
  window.location.hash = 'system-configuration'
  const api = stubApi({ 'GET /api/auth/me': MEMBER, 'GET /api/namespaces': CHAT['GET /api/namespaces'] })
  render(<App />)
  expect(await screen.findByText('No access')).toBeInTheDocument()
  expect(within(await nav()).queryByRole('link', { name: 'Configuration' })).not.toBeInTheDocument()
  api.assertAllAnswered()
})

test('a pending key save disables only its own form', async () => {
  window.location.hash = 'system-configuration'
  let finish!: () => void
  const reply = new ReadableStream<Uint8Array>({
    start(controller) {
      finish = () => {
        controller.enqueue(new TextEncoder().encode('{}'))
        controller.close()
      }
    },
  })
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/setup/provider-keys': { openrouter: false, tavily: false },
    'PUT /api/setup/openrouter': new Response(reply),
  })
  render(<App />)
  const openRouter = within(await screen.findByRole('form', { name: 'OpenRouter' }))
  const tavily = within(screen.getByRole('form', { name: 'Tavily' }))
  await userEvent.type(openRouter.getByLabelText('OpenRouter API key'), 'sk-or-replacement')
  await userEvent.click(openRouter.getByRole('checkbox'))
  await userEvent.click(openRouter.getByRole('button', { name: 'Save key' }))
  expect(openRouter.getByRole('button', { name: 'Saving…' })).toBeDisabled()
  expect(tavily.getByRole('button', { name: 'Save key' })).toBeEnabled()
  finish()
  expect(await openRouter.findByText('OpenRouter key saved.')).toBeInTheDocument()
  api.assertAllAnswered()
})

test('an admin of a Namespace gets Agents there; a member without the role does not', async () => {
  window.localStorage.removeItem('yorath.namespace')
  stubApi({
    'GET /api/auth/me': MEMBER,
    ...CHAT,
    'GET /api/namespaces': [
      { ...DEFAULT_NS, roles: [] },
      { ...DEFAULT_NS, id: 'n2', name: 'beta', roles: ['admin'] },
    ],
  })
  render(<App />)
  const menu = within(await nav())
  expect(menu.queryByRole('link', { name: 'Agents' })).not.toBeInTheDocument()
  await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Namespace' }), 'beta')
  expect(await menu.findByRole('link', { name: 'Agents' })).toBeInTheDocument()
  await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Namespace' }), 'default')
  window.localStorage.removeItem('yorath.namespace')
})

test('a member gets the menu of its roles in the chosen Namespace and its requests carry it', async () => {
  window.localStorage.removeItem('yorath.namespace')
  const api = stubApi({
    'GET /api/auth/me': MEMBER,
    ...CHAT,
    'GET /api/namespaces': [
      { ...DEFAULT_NS, roles: [] },
      { ...DEFAULT_NS, id: 'n1', name: 'alpha', roles: ['editor'] },
    ],
  })
  render(<App />)
  const menu = within(await nav())
  expect(menu.queryByRole('link', { name: 'Data' })).not.toBeInTheDocument()
  await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Namespace' }), 'alpha')
  expect(await menu.findByRole('link', { name: 'Data' })).toBeInTheDocument()
  expect(menu.queryByRole('link', { name: 'Journal' })).not.toBeInTheDocument()
  expect(menu.queryByRole('link', { name: 'Namespaces' })).not.toBeInTheDocument()
  expect(window.localStorage.getItem('yorath.namespace')).toBe('alpha')
  const chats = api.calls.filter((c) => c.key === 'GET /api/chat/agents').map((c) => c.namespace)
  expect(chats[0]).toBe('default')
  expect(chats[chats.length - 1]).toBe('alpha')
  window.localStorage.removeItem('yorath.namespace')
})

// ---- the gateway of a Namespace in the menu (change namespace-egress-ui) ---------------------------

const ENFORCE = { ...GATEWAY, mode: 'enforce', state: 'running', token_set: true }
const request = (id: string, host: string, state: string) => ({
  id,
  host,
  port: 443,
  protocol: 'http',
  state,
  hits: 1,
  first_seen: '2026-12-07T08:00:00Z',
  last_seen: '2026-12-07T09:00:00Z',
  resource: null,
  template: null,
})
const QUEUE = [
  request('q1', 'a.example.org', 'pending'),
  request('q2', 'b.example.org', 'pending'),
  request('q3', 'c.example.org', 'pending'),
  request('q4', 'otel.example.org', 'dismissed'),
  request('q5', 'tmpl.example.org', 'dismissed'),
]
const requestsLink = async () =>
  within(within(await nav()).getByRole('list', { name: 'Namespaces' })).getByRole('link', {
    name: /^Requests/,
  })

test('the menu counts the requests waiting for a decision and follows a decision', async () => {
  window.location.hash = 'namespaces/requests'
  let queue = QUEUE
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/egress/status': ENFORCE,
    'GET /api/egress/requests': () => ({ status: 200, body: queue }),
    'GET /api/egress/requests/q1/events': [],
    'POST /api/egress/requests/q1/dismiss': () => {
      queue = queue.map((r) => (r.id === 'q1' ? { ...r, state: 'dismissed' } : r))
      return new Response(null, { status: 204 })
    },
  })
  render(<App />)
  // three pending and two dismissed: the number is the pending ones
  expect(await within(await requestsLink()).findByText('3')).toBeInTheDocument()
  const tab = screen.getByRole('tab', { name: /^Requests/ })
  expect(tab).toHaveAttribute('aria-selected', 'true')
  expect(within(tab).getByLabelText('3 waiting for a decision')).toHaveTextContent('3')
  expect(await requestsLink()).toHaveAttribute('aria-current', 'page')

  await userEvent.click(await screen.findByRole('row', { name: 'Open the request a.example.org:443' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Dismiss…' }))
  await userEvent.click(screen.getByRole('button', { name: 'Dismiss a.example.org' }))
  expect(await within(await requestsLink()).findByText('2')).toBeInTheDocument()
  expect(
    within(screen.getByRole('tab', { name: /^Requests/ })).getByLabelText(/^2 waiting/),
  ).toBeInTheDocument()
  api.assertAllAnswered()
})

test('no number in the menu when nothing waits', async () => {
  window.location.hash = 'namespaces/requests'
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/egress/status': ENFORCE,
    'GET /api/egress/requests': [request('q4', 'otel.example.org', 'dismissed')],
  })
  render(<App />)
  expect(await screen.findByRole('button', { name: 'Dismissed · 1' })).toBeInTheDocument()
  await vi.waitFor(() =>
    expect(api.calls.filter((c) => c.key === 'GET /api/egress/requests').length).toBeGreaterThanOrEqual(2),
  )
  expect((await requestsLink()).textContent).toBe('Requests')
})

test('the menu does not ask for requests while the gateway is off, and an editor asks nothing', async () => {
  const off = stubApi({ 'GET /api/auth/me': OWNER, ...SETUP_DONE })
  const first = render(<App />)
  await userEvent.click(within(await nav()).getByRole('button', { name: 'Expand: Namespaces' }))
  expect((await requestsLink()).textContent).toBe('Requests')
  await vi.waitFor(() => expect(off.calls.map((c) => c.key)).toContain('GET /api/egress/status'))
  expect(off.calls.filter((c) => c.key === 'GET /api/egress/requests')).toEqual([])
  first.unmount()

  window.localStorage.setItem('yorath.namespace', 'alpha')
  const editor = stubApi({
    'GET /api/auth/me': MEMBER,
    ...CHAT,
    'GET /api/namespaces': [{ ...DEFAULT_NS, id: 'n1', name: 'alpha', roles: ['editor'] }],
  })
  render(<App />)
  expect(await within(await nav()).findByRole('link', { name: 'Data' })).toBeInTheDocument()
  expect(within(await nav()).queryByRole('link', { name: /^Requests/ })).not.toBeInTheDocument()
  expect(editor.calls.filter((c) => c.key.includes('/api/egress/'))).toEqual([])
  window.localStorage.removeItem('yorath.namespace')
})

test('choosing another Namespace keeps the Network tab and shows the gateway of that Namespace', async () => {
  window.location.hash = 'namespaces/network'
  const api = stubApi({
    'GET /api/auth/me': OWNER,
    ...SETUP_DONE,
    'GET /api/namespaces': [
      { ...DEFAULT_NS, roles: ['admin'] },
      { ...DEFAULT_NS, id: 'n2', name: 'beta', roles: ['admin'] },
    ],
    'GET /api/egress/resources': [],
    'GET /api/egress/templates': [],
    'GET /api/egress/flows?hours=24': [],
  })
  render(<App />)
  expect(await screen.findByRole('tab', { name: 'Network' })).toHaveAttribute('aria-selected', 'true')
  await screen.findByRole('button', { name: 'Off', pressed: true })
  await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Namespace' }), 'beta')
  expect(await screen.findByRole('heading', { name: 'Namespace beta' })).toBeInTheDocument()
  expect(screen.getByRole('tab', { name: 'Network' })).toHaveAttribute('aria-selected', 'true')
  await vi.waitFor(() =>
    expect(api.calls.filter((c) => c.key === 'GET /api/egress/resources').map((c) => c.namespace)).toEqual([
      'default',
      'beta',
    ]),
  )
  expect(api.calls.findLast((c) => c.key === 'GET /api/egress/status')?.namespace).toBe('beta')
  window.localStorage.removeItem('yorath.namespace')
})

test('a menu section with sub-items opens and closes by its arrow and opens with its own page', async () => {
  stubApi({ 'GET /api/auth/me': OWNER, ...SETUP_DONE })
  render(<App />)
  const menu = within(await nav())
  expect(menu.queryByRole('link', { name: 'Tasks' })).not.toBeInTheDocument()
  const arrow = menu.getByRole('button', { name: 'Expand: Agents' })
  expect(arrow).toHaveAttribute('aria-expanded', 'false')
  await userEvent.click(arrow)
  expect(menu.getByRole('link', { name: 'Tasks' })).toBeInTheDocument()
  // the arrow only opens the list: the page stays where it was
  expect(window.location.hash).toBe('')
  await userEvent.click(menu.getByRole('button', { name: 'Collapse: Agents' }))
  expect(menu.queryByRole('link', { name: 'Tasks' })).not.toBeInTheDocument()

  window.location.hash = 'system-models'
  expect(await menu.findByRole('link', { name: 'Configuration' })).toBeInTheDocument()
  expect(menu.getByRole('button', { name: 'Collapse: System' })).toHaveAttribute('aria-expanded', 'true')
})
