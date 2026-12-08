import { useState } from 'react'
import type { NamespaceInfo } from './api'
import { countLabel } from './format'
import Grants from './namespace/Grants'
import Keys from './namespace/Keys'
import Members from './namespace/Members'
import Models from './namespace/Models'
import Network from './namespace/Network'
import Overview from './namespace/Overview'
import Requests from './namespace/Requests'
import { Notice } from './ui/Lists'
import { Window } from './ui/Window'

const NAMESPACE_TABS = ['overview', 'models', 'keys', 'network', 'requests', 'grants', 'members'] as const
export type NamespaceTab = (typeof NAMESPACE_TABS)[number]
const LABELS: Record<NamespaceTab, string> = {
  overview: 'Overview',
  models: 'Models',
  keys: 'Keys',
  network: 'Network',
  requests: 'Requests',
  grants: 'Grants',
  members: 'Members',
}

// The "Namespaces" page (decisions 47 and 51): the list for everyone; for an admin of the chosen
// Namespace its models, keys, gateway, resource requests, grants and members, one tab each. The
// open tab is part of the address, so a link and a reload come back to it.
export default function Namespaces({
  owner,
  current,
  namespaces,
  tab,
  pendingRequests,
  onTab,
  onCreated,
  onRequestsDecided,
}: {
  owner: boolean
  current: NamespaceInfo
  namespaces: NamespaceInfo[]
  /** The tab of the address; an unknown one or none opens Overview. */
  tab: string | undefined
  /** Resource requests waiting for a decision: the number beside the Requests tab. */
  pendingRequests: number
  onTab: (tab: NamespaceTab) => void
  onCreated: () => void
  /** A resource request was approved or dismissed: the menu counter is read again. */
  onRequestsDecided: () => void
}) {
  const admin = owner || current.roles.includes('admin')
  const tabs: NamespaceTab[] = admin ? [...NAMESPACE_TABS] : ['overview']
  const open = tabs.find((t) => t === tab) ?? 'overview'
  const [log, setLog] = useState<string[]>([])
  const report = (message: string) => setLog((l) => [message, ...l])
  const common = { owner, current, report }

  return (
    <div className="a3-desk__pad a3-desk__pad--app">
      <Window variant="app" title={admin ? `Namespace ${current.name}` : 'Namespaces'} flush>
        <div className="a3-stack">
          <Notice tone="info">
            A Namespace is an isolation boundary: its sources, agents, policies and journal are not visible
            from another one. A source is shared by a grant, without a copy.
          </Notice>
          {tabs.length > 1 && (
            <div className="a3-segmented a3-segmented--dark" role="tablist" aria-label="Namespace sections">
              {tabs.map((t) => (
                <button
                  key={t}
                  type="button"
                  role="tab"
                  id={`namespace-tab-${t}`}
                  aria-selected={t === open}
                  className={t === open ? 'is-active' : undefined}
                  onClick={() => onTab(t)}
                >
                  {LABELS[t]}
                  {t === 'requests' && pendingRequests > 0 && (
                    <span className="a3-tab-count" aria-label={`${pendingRequests} waiting for a decision`}>
                      {countLabel(pendingRequests)}
                    </span>
                  )}
                </button>
              ))}
            </div>
          )}
          {log.length > 0 && (
            <ul className="a3-plain-list" aria-label="Results">
              {log.map((l, i) => (
                <li key={i}>{l}</li>
              ))}
            </ul>
          )}
          <div
            role={tabs.length > 1 ? 'tabpanel' : undefined}
            aria-labelledby={tabs.length > 1 ? `namespace-tab-${open}` : undefined}
          >
            {open === 'overview' && <Overview {...common} namespaces={namespaces} onCreated={onCreated} />}
            {open === 'models' && <Models {...common} />}
            {open === 'keys' && <Keys {...common} />}
            {open === 'network' && <Network {...common} />}
            {open === 'requests' && <Requests {...common} onDecided={onRequestsDecided} />}
            {open === 'grants' && <Grants {...common} />}
            {open === 'members' && <Members {...common} />}
          </div>
        </div>
      </Window>
    </div>
  )
}
