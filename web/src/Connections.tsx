import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  createConnection,
  fetchCatalog,
  fetchConnections,
  namespaceOf,
  setConnectionEnabled,
  updateConnection,
  type ConnectionInfo,
  type ProviderInfo,
} from './api'
import { Button } from './ui/Controls'
import { DataTable } from './ui/DataTable'
import { Field } from './ui/Forms'
import { StatusBadge } from './ui/Indicators'
import { Notice } from './ui/Lists'
import { ScreenStateGate } from './ui/StateView'
import type { ScreenState } from './ui/types'
import { Card } from './ui/Wizard'
import { Window } from './ui/Window'

const problem = (body: unknown) => {
  const detail = (body as { detail?: { message?: string } | string } | null)?.detail
  return typeof detail === 'string' ? detail : (detail?.message ?? 'refused')
}

// The "Connections" page (decision 49): a mailbox, queue or account of a provider in the chosen
// Namespace, the operations it allows and its secret. The secret is written here and never shown again.
export default function Connections() {
  const [connections, setConnections] = useState<ConnectionInfo[]>([])
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [provider, setProvider] = useState('')
  const [state, setState] = useState<ScreenState>({ kind: 'loading' })
  const [log, setLog] = useState<string[]>([])
  const [attempt, setAttempt] = useState(0)
  const report = (message: string) => setLog((l) => [message, ...l])

  const load = useCallback(async () => {
    try {
      const [c, p] = await Promise.all([fetchConnections(), fetchCatalog()])
      if (c.status !== 200 || p.status !== 200) throw new Error(`HTTP ${c.status}`)
      setConnections(c.body)
      const external = p.body.filter((x) => x.kind === 'external')
      setProviders(external)
      setProvider((cur) => cur || external[0]?.name || '')
      setState({ kind: 'ready' })
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e)
      setState({ kind: 'error', message, onRetry: () => setAttempt((n) => n + 1) })
    }
  }, [])

  useEffect(() => {
    const first = async () => {
      await load()
    }
    void first()
  }, [load, attempt])

  const chosen = providers.find((p) => p.name === provider)

  const onCreate = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const f = new FormData(form)
    const name = String(f.get('name') ?? '')
    let config: Record<string, unknown>
    try {
      config = JSON.parse(String(f.get('config') || '{}')) as Record<string, unknown>
    } catch {
      report(`${name}: settings are not JSON`)
      return
    }
    const r = await createConnection({
      name,
      provider,
      config,
      secret: String(f.get('secret') ?? '') || null,
      allowed_operations: (chosen?.operations ?? []).map((o) => o.name).filter((o) => f.get(`op-${o}`)),
      data_class: String(f.get('data_class') ?? 'confidential'),
    })
    if (r.status === 201) {
      form.reset()
      report(`${name}: allows ${r.body?.allowed_operations.join(', ') || 'no operation'}`)
      await load()
    } else report(`${name}: ${problem(r.body)}`)
  }

  const toggle = async (c: ConnectionInfo, op: string) => {
    const next = c.allowed_operations.includes(op)
      ? c.allowed_operations.filter((o) => o !== op)
      : [...c.allowed_operations, op]
    const r = await updateConnection(c.id, { allowed_operations: next })
    report(
      r.status === 200
        ? `${c.name}: allows ${next.join(', ') || 'no operation'}`
        : `${c.name}: ${problem(r.body)}`,
    )
    await load()
  }

  return (
    <div className="a3-desk__pad a3-desk__pad--app">
      <Window variant="app" title="Connections" flush>
        <ScreenStateGate state={state} skeletonRows={3} emptyTitle="No connections">
          <div className="a3-stack">
            <Notice tone="info">
              A connection is one mailbox, queue or account of a tool in {namespaceOf()}. It allows only the
              operations ticked here; an agent reaches it through a slot of its Deployment and never sees the
              secret.
            </Notice>
            {log.length > 0 && (
              <ul className="a3-plain-list" aria-label="Results">
                {log.map((l, i) => (
                  <li key={i}>{l}</li>
                ))}
              </ul>
            )}
            <Card title={`Connections of ${namespaceOf()}`}>
              <DataTable
                caption="Connections"
                rows={connections}
                rowKey={(c) => c.id}
                columns={[
                  { id: 'name', header: 'Name', weight: 1.5, render: (c) => <code>{c.name}</code> },
                  { id: 'provider', header: 'Tool', render: (c) => c.provider },
                  {
                    id: 'ops',
                    header: 'Allowed operations',
                    weight: 2.5,
                    render: (c) => {
                      const ops = providers.find((p) => p.name === c.provider)?.operations ?? []
                      return ops.map((o) => (
                        <label className="a3-check" key={o.name}>
                          <input
                            type="checkbox"
                            aria-label={`${c.name}: ${o.name}`}
                            checked={c.allowed_operations.includes(o.name)}
                            onChange={() => void toggle(c, o.name)}
                          />{' '}
                          {o.name}
                        </label>
                      ))
                    },
                  },
                  { id: 'class', header: 'Class', render: (c) => c.data_class },
                  { id: 'secret', header: 'Secret', render: (c) => (c.secret_set ? 'set' : 'none') },
                  {
                    id: 'state',
                    header: '',
                    weight: 1.5,
                    render: (c) => (
                      <>
                        <StatusBadge
                          tone={c.enabled ? 'ok' : 'neutral'}
                          label={c.enabled ? 'enabled' : 'disabled'}
                        />{' '}
                        <Button
                          size="sm"
                          variant={c.enabled ? 'danger' : 'primary'}
                          onClick={async () => {
                            const r = await setConnectionEnabled(c.id, !c.enabled)
                            report(
                              r.status === 200
                                ? `${c.name} ${c.enabled ? 'disabled' : 'enabled'}`
                                : `HTTP ${r.status}`,
                            )
                            await load()
                          }}
                        >
                          {c.enabled ? 'Disable' : 'Enable'} {c.name}
                        </Button>
                      </>
                    ),
                  },
                ]}
              />
            </Card>
            {providers.length > 0 && (
              <Card title="New connection">
                <form className="a3-form" onSubmit={onCreate}>
                  <div className="a3-form-row">
                    <Field label="Name" hint="a-z, 0-9 and -">
                      {({ id, describedBy }) => (
                        <input
                          id={id}
                          className="a3-input"
                          name="name"
                          aria-describedby={describedBy}
                          required
                        />
                      )}
                    </Field>
                    <Field label="Tool">
                      {({ id }) => (
                        <select
                          id={id}
                          className="a3-input"
                          value={provider}
                          onChange={(e) => setProvider(e.target.value)}
                        >
                          {providers.map((p) => (
                            <option key={p.id} value={p.name}>
                              {p.name}
                            </option>
                          ))}
                        </select>
                      )}
                    </Field>
                  </div>
                  <div className="a3-form-row">
                    <Field label="Settings" hint='JSON without secrets, e.g. {"queue": "support"}'>
                      {({ id, describedBy }) => (
                        <input id={id} className="a3-input" name="config" aria-describedby={describedBy} />
                      )}
                    </Field>
                    <Field label="Class" hint="what its operations return; the server cannot change it">
                      {({ id, describedBy }) => (
                        <select
                          id={id}
                          className="a3-input"
                          name="data_class"
                          defaultValue="confidential"
                          aria-describedby={describedBy}
                        >
                          {['public', 'internal', 'confidential', 'restricted'].map((c) => (
                            <option key={c} value={c}>
                              {c}
                            </option>
                          ))}
                        </select>
                      )}
                    </Field>
                    <Field label="Secret" hint="the token of the account; it is never shown again">
                      {({ id, describedBy }) => (
                        <input
                          id={id}
                          className="a3-input"
                          name="secret"
                          type="password"
                          autoComplete="off"
                          aria-describedby={describedBy}
                        />
                      )}
                    </Field>
                  </div>
                  <div className="a3-form-row">
                    {(chosen?.operations ?? []).map((o) => (
                      <label className="a3-check" key={o.name}>
                        <input type="checkbox" name={`op-${o.name}`} /> {o.name} <small>{o.effect}</small>
                      </label>
                    ))}
                  </div>
                  <div>
                    <Button variant="primary" type="submit">
                      Create connection
                    </Button>
                  </div>
                </form>
              </Card>
            )}
          </div>
        </ScreenStateGate>
      </Window>
    </div>
  )
}
