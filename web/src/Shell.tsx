import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  fetchDeskSummary,
  fetchGatewayRequests,
  fetchGatewayStatus,
  fetchNamespaces,
  fetchSetupStatus,
  namespaceOf,
  setNamespace,
  type DeskSummary,
  type Me,
  type NamespaceInfo,
} from './api'
import Agents from './Agents'
import ApiKeys from './ApiKeys'
import { plural } from './format'
import Chat from './Chat'
import Configuration from './Configuration'
import Data from './Data'
import Desk from './Desk'
import Journal from './Journal'
import Models from './Models'
import Namespaces from './Namespaces'
import Tools from './Tools'
import Connections from './Connections'
import Policies from './Policies'
import ScreenBoundary from './ScreenBoundary'
import Status from './Status'
import Tasks from './Tasks'
import Users from './Users'
import Wizard from './Wizard'
import { AppShell } from './ui/AppShell'
import { Button } from './ui/Controls'
import { StateView } from './ui/StateView'
import type { NavItem, ScreenState } from './ui/types'
import { PRODUCT } from './brand'

const POLL_MS = 15_000
const REQUESTS_POLL_MS = 30_000

// The gateway of a Namespace under its menu item; the number of requests waiting for the admin
const namespaceItems = (pending: number): NavItem => ({
  id: 'namespaces',
  label: 'Namespaces',
  icon: 'users',
  children: [
    { id: 'namespaces/network', label: 'Network' },
    { id: 'namespaces/requests', label: 'Requests', count: pending > 0 ? pending : undefined },
  ],
})

const ownerNav = (pending: number): NavItem[] => [
  { id: 'desk', label: 'Desk', icon: 'desk' },
  { id: 'chat', label: 'Chat', icon: 'send' },
  {
    id: 'agents',
    label: 'Agents',
    icon: 'agent',
    children: [
      { id: 'agents-list', label: 'All agents' },
      { id: 'agents-tasks', label: 'Tasks' },
    ],
  },
  { id: 'journal', label: 'Journal', icon: 'log' },
  { id: 'data', label: 'Data', icon: 'folder' },
  { id: 'policies', label: 'Policies', icon: 'shield' },
  namespaceItems(pending),
  { id: 'tools', label: 'Tools', icon: 'tool' },
  { id: 'connections', label: 'Connections', icon: 'key' },
  { id: 'users', label: 'Users', icon: 'users' },
  { id: 'keys', label: 'API keys', icon: 'key' },
  {
    id: 'system',
    label: 'System',
    icon: 'system',
    children: [
      { id: 'system-models', label: 'Models' },
      { id: 'system-configuration', label: 'Configuration' },
    ],
  },
]
// A member's menu follows its roles in the chosen Namespace: an editor gets Data, an admin also
// the Agents (their Deployments here), Journal, Policies, Namespaces, Tools and Connections of it.
function memberNav(roles: string[], pending: number): NavItem[] {
  const admin = roles.includes('admin')
  return [
    { id: 'chat', label: 'Chat', icon: 'send' },
    ...(admin
      ? [
          { id: 'agents', label: 'Agents', icon: 'agent' } as NavItem,
          { id: 'journal', label: 'Journal', icon: 'log' } as NavItem,
        ]
      : []),
    ...(admin || roles.includes('editor') ? [{ id: 'data', label: 'Data', icon: 'folder' } as NavItem] : []),
    ...(admin
      ? [
          { id: 'policies', label: 'Policies', icon: 'shield' } as NavItem,
          namespaceItems(pending),
          { id: 'tools', label: 'Tools', icon: 'tool' } as NavItem,
          { id: 'connections', label: 'Connections', icon: 'key' } as NavItem,
        ]
      : []),
    { id: 'keys', label: 'API keys', icon: 'key' },
    { id: 'system', label: 'System', icon: 'system' },
  ]
}

function useNamespaces() {
  const [list, setList] = useState<NamespaceInfo[]>([])
  const [current, setCurrent] = useState(namespaceOf)
  const load = useCallback(async () => {
    const r = await fetchNamespaces()
    if (r.status !== 200) return
    setList(r.body)
    const names = r.body.map((n) => n.name)
    if (names.length && !names.includes(namespaceOf())) {
      const first = names.includes('default') ? 'default' : names[0]
      setNamespace(first)
      setCurrent(first)
    }
  }, [])
  useEffect(() => {
    const first = async () => {
      await load()
    }
    void first()
  }, [load])
  const choose = (name: string) => {
    setNamespace(name)
    setCurrent(name)
  }
  return { list, current, choose, reload: load }
}

const SECTIONS: Record<string, string> = {
  desk: 'Desk',
  chat: 'Chat',
  agents: 'Agents',
  'agents-list': 'Agents · All agents',
  'agents-tasks': 'Agents · Tasks',
  journal: 'Journal',
  data: 'Data',
  policies: 'Policies',
  namespaces: 'Namespaces',
  tools: 'Tools',
  connections: 'Connections',
  users: 'Users',
  keys: 'API keys',
  system: 'System',
  'system-models': 'System · Models',
  'system-configuration': 'System · Configuration',
}
const ROLES: Record<string, string> = { owner: 'owner', member: 'member' }

const routeFromHash = () => window.location.hash.slice(1)

function useRoute(fallback: string) {
  const [route, setRoute] = useState(routeFromHash)
  useEffect(() => {
    const sync = () => setRoute(routeFromHash())
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [])
  // a "section/id" address: the task manager and the journal open on a specific record
  const [base, param] = (route || fallback).split('/')
  return [base, param as string | undefined, (id: string) => (window.location.hash = id)] as const
}

// Resource requests waiting for a decision in the chosen Namespace, for its admin: asked every
// 30 seconds and only while the gateway is on. Zero when there is nothing to ask.
function usePendingRequests(enabled: boolean, namespace: string) {
  const [pending, setPending] = useState<{ namespace: string; count: number }>({ namespace, count: 0 })
  const load = useCallback(async () => {
    try {
      const status = await fetchGatewayStatus()
      if (status.status !== 200 || status.body.mode === 'off') {
        setPending({ namespace, count: 0 })
        return
      }
      const r = await fetchGatewayRequests()
      if (r.status === 200)
        setPending({ namespace, count: r.body.filter((x) => x.state === 'pending').length })
    } catch {
      // the menu keeps the last number: the screen itself reports a core that is down
    }
  }, [namespace])
  useEffect(() => {
    if (!enabled) return
    const first = async () => {
      await load()
    }
    void first()
    const t = setInterval(() => void load(), REQUESTS_POLL_MS)
    return () => clearInterval(t)
  }, [enabled, load])
  return { count: enabled && pending.namespace === namespace ? pending.count : 0, reload: load }
}

function useClock() {
  const format = () =>
    new Date()
      .toLocaleString('en-US', {
        weekday: 'short',
        day: 'numeric',
        month: 'short',
        hour: '2-digit',
        minute: '2-digit',
        hourCycle: 'h23',
      })
      .replace(/[.,]/g, '')
  const [clock, setClock] = useState(format)
  useEffect(() => {
    const t = setInterval(() => setClock(format()), 30_000)
    return () => clearInterval(t)
  }, [])
  return clock
}

function useDeskSummary(enabled: boolean) {
  const [summary, setSummary] = useState<DeskSummary | null>(null)
  const [state, setState] = useState<ScreenState>({ kind: 'loading' })
  const load = useCallback(async () => {
    try {
      const r = await fetchDeskSummary()
      if (r.status !== 200) throw new Error(`HTTP ${r.status}`)
      setSummary(r.body)
      setState({ kind: 'ready' })
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      setState({ kind: 'error', message, onRetry: () => void load() })
    }
  }, [])
  useEffect(() => {
    if (!enabled) return
    const first = async () => {
      await load()
    }
    void first()
    const t = setInterval(() => void load(), POLL_MS)
    return () => clearInterval(t)
  }, [enabled, load])
  return { summary, state, reload: load }
}

// The shell after sign-in: menu by role, sections on the hash, the wizard for an owner with an unfinished setup.
export default function Shell({ me, onLogout }: { me: Me; onLogout: () => Promise<void> }) {
  const owner = me.role === 'owner'
  const spaces = useNamespaces()
  const current = spaces.list.find((n) => n.name === spaces.current)
  const roles: string[] = current?.roles ?? []
  const requests = usePendingRequests(
    current !== undefined && (owner || roles.includes('admin')),
    spaces.current,
  )
  const nav = useMemo(
    () => (owner ? ownerNav(requests.count) : memberNav(current?.roles ?? [], requests.count)),
    [owner, current, requests.count],
  )
  const [route, param, navigate] = useRoute(nav[0].id)
  const [setupDone, setSetupDone] = useState<boolean | null>(owner ? null : true)
  const clock = useClock()
  const desk = useDeskSummary(owner)

  useEffect(() => {
    if (!owner) return
    const load = async () => {
      try {
        setSetupDone((await fetchSetupStatus()).body.setup_completed)
      } catch {
        setSetupDone(true)
      }
    }
    void load()
  }, [owner])

  const allowed = useMemo(
    () => new Set(nav.flatMap((n) => [n.id, ...(n.children ?? []).map((c) => c.id)])),
    [nav],
  )
  const agents = (
    <Agents
      selected={param}
      owner={owner}
      onSelect={(name) => navigate(`agents-list${name ? `/${name}` : ''}`)}
    />
  )
  const screens: Record<string, ReactNode> = {
    desk: (
      <Desk
        summary={desk.summary}
        state={desk.state}
        onOpenTasks={() => navigate('agents-tasks')}
        onOpenTask={(id) => navigate(`agents-tasks/${id}`)}
        onChanged={() => void desk.reload()}
      />
    ),
    chat: <Chat />,
    agents,
    'agents-list': agents,
    'agents-tasks': (
      <Tasks
        selectedId={param}
        onSelect={(id) => navigate(`agents-tasks/${id}`)}
        onOpenJournal={(id) => navigate(`journal/${id}`)}
        onCheckAgent={() => navigate('chat')}
      />
    ),
    journal: <Journal executionId={param} owner={owner} namespaces={spaces.list.map((n) => n.name)} />,
    data: (
      <Data canManage={owner || roles.includes('admin')} canDemo={owner && spaces.current === 'default'} />
    ),
    policies: <Policies />,
    namespaces: current ? (
      <Namespaces
        owner={owner}
        current={current}
        namespaces={spaces.list}
        tab={param}
        pendingRequests={requests.count}
        onTab={(tab) => navigate(tab === 'overview' ? 'namespaces' : `namespaces/${tab}`)}
        onCreated={() => void spaces.reload()}
        onRequestsDecided={() => void requests.reload()}
      />
    ) : (
      <StateView kind="loading" surface="dark" />
    ),
    tools: <Tools owner={owner} />,
    connections: <Connections />,
    users: <Users currentUserId={me.id} />,
    keys: <ApiKeys owner={owner} />,
    system: <Status onOpenWizard={owner ? () => setSetupDone(false) : undefined} />,
    'system-models': <Models onOpenWizard={() => setSetupDone(false)} />,
    'system-configuration': <Configuration />,
  }

  const wizard = owner && setupDone === false
  const body = wizard ? (
    <Wizard
      onDone={() => setSetupDone(true)}
      onOpenData={() => {
        setSetupDone(true)
        navigate('data')
      }}
    />
  ) : allowed.has(route) ? (
    screens[route]
  ) : (
    <div className="a3-desk__pad">
      <StateView
        kind="forbidden"
        surface="dark"
        description="Your role doesn't have access to this section."
      />
    </div>
  )

  return (
    <AppShell
      menuBar={{
        section: wizard ? 'Setup wizard' : (SECTIONS[route] ?? PRODUCT),
        backgroundCount: desk.summary ? desk.summary.running + desk.summary.queued : undefined,
        onBackgroundClick: () => navigate('agents-tasks'),
        clusterLabel: desk.summary?.nodes.length
          ? `${desk.summary.nodes.length} ${plural(desk.summary.nodes.length, ['node', 'nodes'])}`
          : undefined,
        clock,
        userName: me.display_name,
        userRole: ROLES[me.role] ?? me.role,
      }}
      sideNav={{
        items: wizard ? [] : nav,
        // a sub-item is an address of its own: "namespaces/requests" lights Requests, not the parent
        activeId: param && allowed.has(`${route}/${param}`) ? `${route}/${param}` : route,
        onNavigate: navigate,
        footer: (
          <>
            {spaces.list.length > 0 && (
              <select
                className="a3-input"
                aria-label="Namespace"
                value={spaces.current}
                onChange={(e) => spaces.choose(e.target.value)}
              >
                {spaces.list.map((n) => (
                  <option key={n.id} value={n.name}>
                    {n.name}
                  </option>
                ))}
              </select>
            )}
            <Button variant="chrome" onClick={() => void onLogout()}>
              Sign out
            </Button>
          </>
        ),
      }}
    >
      <ScreenBoundary key={`${spaces.current}:${route}`}>{body}</ScreenBoundary>
    </AppShell>
  )
}
