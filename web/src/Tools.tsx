import { useCallback, useEffect, useState, type FormEvent } from 'react'
import {
  confirmOperation,
  EFFECTS,
  fetchCatalog,
  refreshProvider,
  registerProvider,
  setOperationEnabled,
  setProviderEnabled,
  type Effect,
  type OperationInfo,
  type ProviderInfo,
} from './api'
import { Button } from './ui/Controls'
import { DataTable } from './ui/DataTable'
import { Field } from './ui/Forms'
import { StatusBadge } from './ui/Indicators'
import { Notice } from './ui/Lists'
import { ScreenStateGate } from './ui/StateView'
import type { ScreenState, Tone } from './ui/types'
import { Card } from './ui/Wizard'
import { Window } from './ui/Window'

const problem = (body: unknown) => {
  const detail = (body as { detail?: { message?: string } | string } | null)?.detail
  return typeof detail === 'string' ? detail : (detail?.message ?? 'refused')
}

const STATE: Record<OperationInfo['state'], { tone: Tone; label: string }> = {
  pending: { tone: 'warn', label: 'waits for confirmation' },
  confirmed: { tone: 'ok', label: 'confirmed' },
  contract_changed: { tone: 'error', label: 'contract changed' },
  removed: { tone: 'neutral', label: 'removed by the server' },
}

// The owner reviews what an untrusted server says about an operation before anything may call it.
function Confirm({ op, onDone }: { op: OperationInfo; onDone: (message: string) => void }) {
  const [effect, setEffect] = useState<Effect>(op.suggested_effect)
  return (
    <span className="a3-form-row">
      <select
        className="a3-input"
        aria-label={`Effect of ${op.ref}`}
        value={effect}
        onChange={(e) => setEffect(e.target.value as Effect)}
      >
        {EFFECTS.map((e) => (
          <option key={e} value={e}>
            {e}
          </option>
        ))}
      </select>
      <Button
        size="sm"
        variant="primary"
        onClick={async () => {
          const r = await confirmOperation(op.id, effect)
          onDone(r.status === 200 ? `${op.ref} confirmed as ${effect}` : `${op.ref}: ${problem(r.body)}`)
        }}
      >
        Confirm {op.name}
      </Button>
    </span>
  )
}

// The "Tools" page (decision 49): Tool Providers (MCP servers) and their operations with the kind of
// effect and the contract version. Registering a server gives no agent anything: an operation reaches
// an agent only through a slot binding of its Deployment.
export default function Tools({ owner }: { owner: boolean }) {
  const [providers, setProviders] = useState<ProviderInfo[]>([])
  const [state, setState] = useState<ScreenState>({ kind: 'loading' })
  const [log, setLog] = useState<string[]>([])
  const [attempt, setAttempt] = useState(0)
  const report = (message: string) => setLog((l) => [message, ...l])

  const load = useCallback(async () => {
    try {
      const r = await fetchCatalog()
      if (r.status !== 200) throw new Error(`HTTP ${r.status}`)
      setProviders(r.body)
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

  const done = async (message: string) => {
    report(message)
    await load()
  }

  const onRegister = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const f = new FormData(form)
    const name = String(f.get('name') ?? '')
    const r = await registerProvider({
      name,
      url: String(f.get('url') ?? ''),
      requires_connection: f.get('requires_connection') === 'on',
    })
    if (r.status === 201) {
      form.reset()
      await done(`${name} registered: ${r.body?.operations.length ?? 0} operation(s) wait for confirmation`)
    } else report(`${name}: ${problem(r.body)}`)
  }

  return (
    <div className="a3-desk__pad a3-desk__pad--app">
      <Window variant="app" title="Tools" flush>
        <ScreenStateGate state={state} skeletonRows={4} emptyTitle="No tools">
          <div className="a3-stack">
            <Notice tone="info">
              A tool is an MCP server; each of its tools is an operation with a kind of effect. An agent gets
              an operation only through a slot of its Deployment. A new operation of an external server stays
              off until the owner reads its description and confirms it.
            </Notice>
            {log.length > 0 && (
              <ul className="a3-plain-list" aria-label="Results">
                {log.map((l, i) => (
                  <li key={i}>{l}</li>
                ))}
              </ul>
            )}
            {providers.map((p) => (
              <Card key={p.id} title={`${p.name} · ${p.kind === 'builtin' ? 'built-in' : (p.url ?? '')}`}>
                <div className="a3-form-row">
                  <StatusBadge
                    tone={p.enabled ? 'ok' : 'neutral'}
                    label={p.enabled ? 'enabled' : 'disabled'}
                  />
                  {p.server_version && <small>server {p.server_version}</small>}
                  {p.requires_connection && <small>needs a connection</small>}
                  {p.refresh_error && <small role="alert">{p.refresh_error}</small>}
                  {owner && p.kind === 'external' && (
                    <>
                      <Button
                        size="sm"
                        onClick={async () => {
                          const r = await refreshProvider(p.id)
                          const b = r.body
                          await done(
                            r.status === 200 && b
                              ? `${p.name}: ${b.changed.length} changed, ${b.updated.length} updated, ${b.added.length} added, ${b.removed.length} removed`
                              : `${p.name}: ${problem(r.body)}`,
                          )
                        }}
                      >
                        Refresh {p.name}
                      </Button>
                      <Button
                        size="sm"
                        variant={p.enabled ? 'danger' : 'primary'}
                        onClick={async () => {
                          const r = await setProviderEnabled(p.id, !p.enabled)
                          await done(
                            r.status === 200
                              ? `${p.name} ${p.enabled ? 'disabled' : 'enabled'}`
                              : `HTTP ${r.status}`,
                          )
                        }}
                      >
                        {p.enabled ? 'Disable' : 'Enable'} {p.name}
                      </Button>
                    </>
                  )}
                </div>
                <DataTable
                  caption={`Operations of ${p.name}`}
                  rows={p.operations}
                  rowKey={(o) => o.id}
                  columns={[
                    {
                      id: 'op',
                      header: 'Operation',
                      weight: 2.5,
                      render: (o) => (
                        <>
                          <code>{o.ref}</code>
                          <br />
                          <small>{o.description}</small>
                        </>
                      ),
                    },
                    { id: 'effect', header: 'Effect', render: (o) => o.effect },
                    {
                      id: 'state',
                      header: 'State',
                      weight: 1.5,
                      render: (o) => (
                        <StatusBadge
                          tone={o.enabled ? STATE[o.state].tone : 'neutral'}
                          label={o.enabled ? STATE[o.state].label : 'disabled'}
                        />
                      ),
                    },
                    {
                      id: 'contract',
                      header: 'Contract',
                      hideOnMobile: true,
                      render: (o) => (
                        <code title={o.contract_version}>{o.contract_version.slice(0, 12)}</code>
                      ),
                    },
                    {
                      id: 'actions',
                      header: '',
                      weight: 2,
                      render: (o) =>
                        owner ? (
                          <>
                            {p.kind === 'external' &&
                              (o.state === 'pending' || o.state === 'contract_changed') && (
                                <Confirm op={o} onDone={(m) => void done(m)} />
                              )}
                            <Button
                              size="sm"
                              variant={o.enabled ? 'danger' : 'primary'}
                              onClick={async () => {
                                const r = await setOperationEnabled(o.id, !o.enabled)
                                await done(
                                  r.status === 200
                                    ? `${o.ref} ${o.enabled ? 'disabled' : 'enabled'}`
                                    : `HTTP ${r.status}`,
                                )
                              }}
                            >
                              {o.enabled ? 'Disable' : 'Enable'} {o.name}
                            </Button>
                          </>
                        ) : null,
                    },
                  ]}
                />
              </Card>
            ))}
            {owner && (
              <Card title="Connect an MCP server">
                <form className="a3-form" onSubmit={onRegister}>
                  <div className="a3-form-row">
                    <Field label="Name" hint="a-z, 0-9 and _: the agent sees <name>__<operation>">
                      {({ id, describedBy }) => (
                        <input
                          id={id}
                          className="a3-input"
                          name="name"
                          pattern="[a-z][a-z0-9_]{0,39}"
                          aria-describedby={describedBy}
                          required
                        />
                      )}
                    </Field>
                    <Field label="Address" hint="Streamable HTTP, e.g. https://mcp.example/mcp">
                      {({ id, describedBy }) => (
                        <input
                          id={id}
                          className="a3-input"
                          name="url"
                          type="url"
                          aria-describedby={describedBy}
                          required
                        />
                      )}
                    </Field>
                  </div>
                  <label className="a3-check">
                    <input type="checkbox" name="requires_connection" /> every call needs a connection (a
                    mailbox, a queue)
                  </label>
                  <div>
                    <Button variant="primary" type="submit">
                      Register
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
