import { useCallback, useEffect, useState } from 'react'
import {
  createGatewayResource,
  createGatewayResourceFromTemplate,
  deleteGatewayResource,
  fetchGatewayCa,
  fetchGatewayFlows,
  fetchGatewayResources,
  fetchGatewayStatus,
  fetchGatewayTemplates,
  GATEWAY_MODES,
  issueGatewayToken,
  refusalText,
  setGatewayMode,
  setGatewayResourceEnabled,
  updateGatewayResource,
  type GatewayFlow,
  type GatewayModeName,
  type GatewayResource,
  type GatewayStatus,
  type GatewayTemplate,
  type ResourceBody,
} from '../api'
import { dateTime, lastCallText } from '../format'
import { Button, SegmentedControl } from '../ui/Controls'
import { CopyBlock } from '../ui/CopyBlock'
import { DataTable } from '../ui/DataTable'
import { StatusBadge } from '../ui/Indicators'
import { KeyValueList, Notice } from '../ui/Lists'
import { ScreenStateGate } from '../ui/StateView'
import { Card } from '../ui/Wizard'
import { Confirm, type TabProps } from './common'
import { okBody, useLoad } from './load'
import { ResourceForm } from './ResourceForm'

const MODE_LABELS: Record<GatewayModeName, string> = { off: 'Off', enforce: 'Enforce', learn: 'Learn' }
const MODE_TEXT: Record<GatewayModeName, string> = {
  off: 'No gateway: the Namespace network has no way out, and the keys of this Namespace work from anywhere.',
  enforce: 'Only the addresses a resource describes pass. Everything else is refused and becomes a request.',
  learn:
    'Unknown addresses pass and are recorded. Use it to see what a new runtime needs, then go back to Enforce.',
}
const AUTH_SHORT: Record<string, string> = { bearer: 'Bearer', basic: 'Basic', header: 'Header' }
const POLL_MS = 3_000
const POLL_TRIES = 20 // a minute: the node starts the gateway within seconds

type Open =
  | { kind: 'new' }
  | { kind: 'edit'; resource: GatewayResource }
  | { kind: 'delete'; resource: GatewayResource }
  | null

// The gateway of the chosen Namespace (decision 51): its mode, what a runtime needs to get behind
// it, the Namespace token, the resources and the template catalog.
export default function Network({ current, report }: TabProps) {
  const [status, setStatus] = useState<GatewayStatus | null>(null)
  const [resources, setResources] = useState<GatewayResource[]>([])
  const [templates, setTemplates] = useState<GatewayTemplate[]>([])
  const [flows, setFlows] = useState<GatewayFlow[]>([])
  const [ca, setCa] = useState<string | null>(null)
  const [askLearn, setAskLearn] = useState(false)
  const [modeError, setModeError] = useState<string | null>(null)
  const [askToken, setAskToken] = useState(false)
  const [token, setToken] = useState<string | null>(null) // lives until the tab is left
  const [open, setOpen] = useState<Open>(null)
  const [formError, setFormError] = useState<string | undefined>()
  const [tries, setTries] = useState(0)

  const read = useCallback(async () => {
    const [s, r, t, f] = await Promise.all([
      fetchGatewayStatus(),
      fetchGatewayResources(),
      fetchGatewayTemplates(),
      fetchGatewayFlows(),
    ])
    const now = okBody(s)
    setStatus(now)
    setResources(okBody(r))
    setTemplates(okBody(t))
    setFlows(okBody(f))
    if (now.ca_ready) {
      const pem = await fetchGatewayCa()
      setCa(pem.status === 200 ? pem.text : null)
    } else setCa(null)
  }, [])
  const { state, reload } = useLoad(read)

  // after the gateway is switched on the node needs a moment: ask until it reports "running"
  const waiting = status !== null && status.mode !== 'off' && status.state !== 'running'
  useEffect(() => {
    if (!waiting || tries >= POLL_TRIES) return
    const t = setTimeout(() => {
      setTries((n) => n + 1)
      void reload()
    }, POLL_MS)
    return () => clearTimeout(t)
  }, [waiting, tries, reload])

  const applyMode = async (mode: GatewayModeName) => {
    setAskLearn(false)
    const r = await setGatewayMode(mode)
    if (r.status === 200) {
      setModeError(null)
      setTries(0)
      report(`gateway of ${current.name}: ${mode}`)
      await reload()
    } else setModeError(refusalText(r.status, r.body))
  }
  const chooseMode = (mode: GatewayModeName) => {
    if (!status || mode === status.mode) return
    if (mode === 'learn') setAskLearn(true)
    else void applyMode(mode)
  }

  const issueToken = async () => {
    setAskToken(false)
    const r = await issueGatewayToken()
    if (r.status === 201 && r.body) {
      setToken(r.body.token)
      await reload()
    } else report(`Namespace token: ${refusalText(r.status, r.body)}`)
  }

  const save = async (body: ResourceBody) => {
    const editing = open?.kind === 'edit' ? open.resource : null
    const r = editing
      ? await updateGatewayResource(editing.name, {
          kind: body.kind,
          hosts: body.hosts,
          upstream: body.upstream,
          auth_scheme: body.auth_scheme,
          auth_header: body.auth_header,
          auth_prefix: body.auth_prefix,
          ...(body.secret ? { secret: body.secret } : {}),
          access: body.access,
          paths: body.paths,
        })
      : await createGatewayResource(body)
    if (r.status === 200 || r.status === 201) {
      report(`resource ${body.name} ${editing ? 'changed' : 'added'}`)
      setOpen(null)
      setFormError(undefined)
      await reload()
    } else setFormError(refusalText(r.status, r.body))
  }
  const toggle = async (resource: GatewayResource) => {
    const r = await setGatewayResourceEnabled(resource.name, !resource.enabled)
    report(
      r.status === 200
        ? `resource ${resource.name} ${resource.enabled ? 'disabled' : 'enabled'}`
        : `resource ${resource.name}: ${refusalText(r.status, r.body)}`,
    )
    await reload()
  }
  const remove = async (resource: GatewayResource) => {
    setOpen(null)
    const r = await deleteGatewayResource(resource.name)
    report(
      r.status === 204
        ? `resource ${resource.name} deleted`
        : `resource ${resource.name}: ${refusalText(r.status, r.body)}`,
    )
    await reload()
  }
  const applyTemplate = async (template: GatewayTemplate) => {
    const r = await createGatewayResourceFromTemplate(template.name)
    report(
      r.status === 201
        ? `resource ${template.name} added from the template, read only`
        : `template ${template.name}: ${refusalText(r.status, r.body)}`,
    )
    await reload()
  }

  const reads = (name: string) => {
    const mine = flows.filter((f) => f.resource === name)
    if (mine.length === 0) return 'none'
    const total = mine.reduce((n, f) => n + f.requests, 0)
    const last = mine
      .map((f) => f.last_at)
      .sort()
      .at(-1) as string
    return `${total} · ${lastCallText(last)}`
  }
  const on = status !== null && status.mode !== 'off'

  return (
    <ScreenStateGate state={state} skeletonRows={4} emptyTitle="Nothing here">
      {status && (
        <div className="a3-stack">
          <Card title="Gateway mode">
            <SegmentedControl
              label="Gateway mode"
              options={GATEWAY_MODES.map((m) => ({ value: m, label: MODE_LABELS[m] }))}
              value={status.mode}
              onChange={chooseMode}
            />
            <p>{MODE_TEXT[status.mode]}</p>
            {askLearn && (
              <Confirm
                confirmLabel="Switch to Learn"
                onConfirm={() => void applyMode('learn')}
                onCancel={() => setAskLearn(false)}
              >
                In Learn every address the runtime calls starts to pass, also the ones nobody has looked at.
                Dismissed addresses stay closed.
              </Confirm>
            )}
            {modeError && <Notice tone="error">{modeError}</Notice>}
            {status.mode === 'learn' && (
              <Notice tone="warn">
                The Namespace is open: unknown addresses pass. Go back to Enforce when the requests are
                decided.
              </Notice>
            )}
            {on && (
              <KeyValueList
                items={[
                  {
                    key: 'Gateway',
                    value: (
                      <StatusBadge tone={status.state === 'running' ? 'ok' : 'warn'} label={status.state} />
                    ),
                    hint: status.reported_at
                      ? `the node reported ${dateTime(status.reported_at)}`
                      : 'the node has not reported the gateway yet',
                  },
                ]}
              />
            )}
            {on && status.state !== 'running' && (
              <Notice tone="warn">The runtime has no way out until the gateway is running.</Notice>
            )}
          </Card>

          {on ? (
            <Card title="Connecting a runtime">
              <KeyValueList
                items={[
                  { key: 'Docker network', value: status.network, mono: true },
                  {
                    key: 'Root certificate',
                    value: ca ? (
                      <a
                        href={`data:application/x-pem-file;charset=utf-8,${encodeURIComponent(ca)}`}
                        download={`yorath-ns-${current.name}.pem`}
                      >
                        Download the certificate
                      </a>
                    ) : (
                      'not ready: the gateway has not started yet'
                    ),
                    hint: 'The runtime must trust it to call HTTPS addresses through the gateway',
                  },
                  {
                    key: 'Namespace token',
                    value: status.token_set ? 'issued' : 'not issued',
                    hint: 'The runtime sends it instead of the real secret of a resource',
                  },
                ]}
              />
              <CopyBlock label="Proxy address" text={status.proxy} where="Proxy for the runtime containers" />
              {token && (
                <>
                  <CopyBlock label="Namespace token" text={token} />
                  <Notice tone="warn">
                    Copy the token now: it is not stored and will not be shown again.
                  </Notice>
                </>
              )}
              {askToken ? (
                <Confirm
                  confirmLabel="Issue the token"
                  onConfirm={() => void issueToken()}
                  onCancel={() => setAskToken(false)}
                >
                  The previous token stops working at once: every runtime of this Namespace needs the new one.
                </Confirm>
              ) : (
                <div>
                  <Button
                    variant="secondary"
                    onClick={() => (status.token_set ? setAskToken(true) : void issueToken())}
                  >
                    Issue a new token
                  </Button>
                </div>
              )}
            </Card>
          ) : (
            <Notice tone="info">
              The gateway is off. Choose Enforce to give the runtime of this Namespace a network with one way
              out; the connection details and the token appear here.
            </Notice>
          )}

          <Card title="Resources">
            <DataTable
              caption="Resources"
              rows={resources}
              rowKey={(r) => r.id}
              columns={[
                {
                  id: 'name',
                  header: 'Name',
                  weight: 1.2,
                  render: (r) => (
                    <span className="a3-cell-stack">
                      <code>{r.name}</code>
                      <small>
                        {[
                          r.managed && 'made by Yorath',
                          !r.enabled && 'disabled',
                          r.protocol !== 'http' && `${r.protocol}, managed from the CLI`,
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </small>
                    </span>
                  ),
                },
                {
                  id: 'hosts',
                  header: 'Address in the scenario',
                  weight: 2,
                  render: (r) =>
                    r.protocol === 'http' ? r.hosts.join(', ') : `gateway:${r.listen_port ?? ''}`,
                },
                { id: 'upstream', header: 'Real address', weight: 2, render: (r) => r.upstream ?? '—' },
                { id: 'access', header: 'Access', render: (r) => r.access },
                {
                  id: 'secret',
                  header: 'Secret',
                  render: (r) =>
                    r.auth_scheme === 'none'
                      ? 'none'
                      : `${AUTH_SHORT[r.auth_scheme]} · ${r.secret_set ? 'set' : 'not set'}`,
                },
                { id: 'reads', header: 'Reads, 24 h', weight: 1.2, render: (r) => reads(r.name) },
                {
                  id: 'actions',
                  header: '',
                  weight: 2,
                  render: (r) => (
                    <span className="a3-form-row">
                      {r.protocol === 'http' && (
                        <Button
                          size="sm"
                          variant="secondary"
                          aria-label={`${r.managed ? 'Open' : 'Edit'}: ${r.name}`}
                          onClick={() => {
                            setFormError(undefined)
                            setOpen({ kind: 'edit', resource: r })
                          }}
                        >
                          {r.managed ? 'Open' : 'Edit'}
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="secondary"
                        aria-label={`${r.enabled ? 'Disable' : 'Enable'}: ${r.name}`}
                        onClick={() => void toggle(r)}
                      >
                        {r.enabled ? 'Disable' : 'Enable'}
                      </Button>
                      {!r.managed && r.protocol === 'http' && (
                        <Button
                          size="sm"
                          variant="danger"
                          aria-label={`Delete: ${r.name}`}
                          onClick={() => setOpen({ kind: 'delete', resource: r })}
                        >
                          Delete
                        </Button>
                      )}
                    </span>
                  ),
                },
              ]}
            />
            <p className="a3-text-xs">
              Reads are counted by the hour; every allowed write is its own event in the{' '}
              <a href="#journal">Journal</a>.
            </p>
            {open?.kind === 'delete' && (
              <Confirm
                confirmLabel={`Delete ${open.resource.name}`}
                onConfirm={() => void remove(open.resource)}
                onCancel={() => setOpen(null)}
              >
                The runtime loses the address {open.resource.hosts.join(', ')} at once, and its secret is
                erased.
              </Confirm>
            )}
            {open?.kind === 'edit' && (
              <ResourceForm
                key={open.resource.id}
                title={
                  open.resource.managed
                    ? `Resource ${open.resource.name}, made by Yorath`
                    : `Change ${open.resource.name}`
                }
                submitLabel="Save resource"
                resource={open.resource}
                namespace={current.name}
                readOnly={open.resource.managed}
                error={formError}
                onSubmit={(body) => void save(body)}
                onCancel={() => setOpen(null)}
              />
            )}
            {open?.kind === 'new' && (
              <ResourceForm
                title="New resource"
                submitLabel="Add resource"
                namespace={current.name}
                error={formError}
                onSubmit={(body) => void save(body)}
                onCancel={() => setOpen(null)}
              />
            )}
            {open === null && (
              <div>
                <Button
                  variant="primary"
                  onClick={() => {
                    setFormError(undefined)
                    setOpen({ kind: 'new' })
                  }}
                >
                  Add a resource
                </Button>
              </div>
            )}
          </Card>

          <Card title="Templates">
            <Notice tone="info">
              A template makes a resource for a well-known service. Such a resource is open for reading only;
              change it afterwards if the runtime has to write.
            </Notice>
            <DataTable
              caption="Templates"
              rows={templates}
              rowKey={(t) => t.name}
              columns={[
                { id: 'title', header: 'Service', weight: 2, render: (t) => t.title },
                { id: 'name', header: 'Template', render: (t) => <code>{t.name}</code> },
                { id: 'hosts', header: 'Addresses', weight: 3, render: (t) => t.hosts.join(', ') },
                {
                  id: 'apply',
                  header: '',
                  render: (t) => {
                    const applied = resources.some((r) => r.template === t.name)
                    return (
                      <Button
                        size="sm"
                        variant="secondary"
                        aria-label={`Apply: ${t.name}`}
                        disabled={applied}
                        onClick={() => void applyTemplate(t)}
                      >
                        {applied ? 'Applied' : 'Apply'}
                      </Button>
                    )
                  },
                },
              ]}
            />
          </Card>
        </div>
      )}
    </ScreenStateGate>
  )
}
