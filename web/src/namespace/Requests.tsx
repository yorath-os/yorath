import { useCallback, useEffect, useState } from 'react'
import {
  approveGatewayRequest,
  createGatewayResourceFromTemplate,
  dismissGatewayRequest,
  fetchGatewayRefusals,
  fetchGatewayRequests,
  refusalText,
  REQUEST_STATES,
  type GatewayRefusal,
  type GatewayRequest,
  type RequestState,
  type ResourceBody,
} from '../api'
import { dateTime, lastCallText } from '../format'
import { Button, SegmentedControl } from '../ui/Controls'
import { DataTable } from '../ui/DataTable'
import { KeyValueList, Notice } from '../ui/Lists'
import { ScreenStateGate, StateView } from '../ui/StateView'
import { Card } from '../ui/Wizard'
import { Confirm, type TabProps } from './common'
import { okBody, useLoad } from './load'
import { ResourceForm } from './ResourceForm'

const STATE_LABELS: Record<RequestState, string> = {
  pending: 'Pending',
  learned: 'Learned',
  approved: 'Approved',
  dismissed: 'Dismissed',
}
const EMPTY: Record<RequestState, string> = {
  pending:
    'Nothing waits for a decision. A request appears when a runtime of this Namespace calls an address no resource describes.',
  learned: 'No address was let through in mode Learn.',
  approved: 'No request was approved yet.',
  dismissed: 'No request was dismissed.',
}
const address = (r: GatewayRequest) => `${r.host}:${r.port}`

// Resource requests of the chosen Namespace: addresses its runtime called and the gateway did not
// know. The admin approves one (it becomes a resource) or dismisses it.
export default function Requests({ current, report, onDecided }: TabProps & { onDecided: () => void }) {
  const [requests, setRequests] = useState<GatewayRequest[]>([])
  const [filter, setFilter] = useState<RequestState>('pending')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [refusals, setRefusals] = useState<GatewayRefusal[] | null>(null)
  const [action, setAction] = useState<'approve' | 'dismiss' | null>(null)
  const [formError, setFormError] = useState<string | undefined>()

  const read = useCallback(async () => {
    setRequests(okBody(await fetchGatewayRequests()))
  }, [])
  const { state, reload } = useLoad(read)

  const shown = requests.filter((r) => r.state === filter)
  const selected = requests.find((r) => r.id === selectedId) ?? null

  useEffect(() => {
    if (!selectedId) return
    let stale = false
    const load = async () => {
      const r = await fetchGatewayRefusals(selectedId)
      if (!stale) setRefusals(r.status === 200 ? r.body : [])
    }
    void load()
    return () => {
      stale = true
    }
  }, [selectedId])

  const select = (r: GatewayRequest) => {
    setRefusals(null)
    setAction(null)
    setFormError(undefined)
    setSelectedId(r.id)
  }
  const decided = async () => {
    setAction(null)
    setFormError(undefined)
    await reload()
    onDecided()
  }
  const approve = async (request: GatewayRequest, body: ResourceBody) => {
    const r = await approveGatewayRequest(request.id, {
      name: body.name,
      kind: body.kind,
      upstream: body.upstream,
      auth_scheme: body.auth_scheme,
      auth_header: body.auth_header,
      auth_prefix: body.auth_prefix,
      ...(body.secret ? { secret: body.secret } : {}),
      access: body.access,
      paths: body.paths,
    })
    if (r.status === 201) {
      report(`${address(request)} approved as the resource ${body.name}, ${body.access}`)
      await decided()
    } else setFormError(refusalText(r.status, r.body))
  }
  const dismiss = async (request: GatewayRequest) => {
    const r = await dismissGatewayRequest(request.id)
    report(
      r.status === 204
        ? `${address(request)} dismissed`
        : `${address(request)}: ${refusalText(r.status, r.body)}`,
    )
    await decided()
  }
  const applyTemplate = async (template: string) => {
    const r = await createGatewayResourceFromTemplate(template)
    report(
      r.status === 201
        ? `resource ${template} added from the template, read only`
        : `template ${template}: ${refusalText(r.status, r.body)}`,
    )
    await decided()
  }

  return (
    <ScreenStateGate state={state} skeletonRows={4} emptyTitle="Nothing here">
      <div className="a3-stack">
        <Notice tone="info">
          A decision applies to every scenario of this Namespace. A dismissed address stays closed in mode
          Learn too.
        </Notice>
        <SegmentedControl
          label="Request state"
          options={REQUEST_STATES.map((s) => ({
            value: s,
            label: STATE_LABELS[s],
            count: requests.filter((r) => r.state === s).length,
          }))}
          value={filter}
          onChange={(s) => {
            setFilter(s)
            setSelectedId(null)
            setAction(null)
          }}
        />
        {shown.length === 0 ? (
          <StateView kind="empty" title="No requests" description={EMPTY[filter]} />
        ) : (
          <Card title="Resource requests">
            <DataTable
              caption="Resource requests"
              rows={shown}
              rowKey={(r) => r.id}
              selectedKey={selectedId ?? undefined}
              onRowClick={select}
              rowLabel={(r) => `Open the request ${address(r)}`}
              columns={[
                {
                  id: 'address',
                  header: 'Address',
                  weight: 2.5,
                  render: (r) => (
                    <span className="a3-cell-stack">
                      <code>{address(r)}</code>
                      {r.template && <small>template {r.template}</small>}
                      {r.resource && <small>resource {r.resource}</small>}
                    </span>
                  ),
                },
                { id: 'protocol', header: 'Protocol', render: (r) => r.protocol },
                { id: 'hits', header: 'Calls', render: (r) => r.hits },
                { id: 'last', header: 'Last call', weight: 1.5, render: (r) => lastCallText(r.last_seen) },
              ]}
            />
          </Card>
        )}
        {selected && selected.state === filter && (
          <Card title={`Request ${address(selected)}`}>
            <KeyValueList
              items={[
                { key: 'First call', value: dateTime(selected.first_seen) },
                { key: 'Last call', value: dateTime(selected.last_seen) },
                { key: 'Calls', value: selected.hits },
                ...(selected.resource
                  ? [
                      {
                        key: 'Resource',
                        value: <a href="#namespaces/network">{selected.resource}</a>,
                      },
                    ]
                  : []),
              ]}
            />
            {refusals === null ? (
              <StateView kind="loading" skeletonRows={2} />
            ) : refusals.length === 0 ? (
              <p className="a3-text-xs">The journal has no refusal of this address.</p>
            ) : (
              <DataTable
                caption="Last refusals"
                captionVisible
                rows={refusals.map((r, i) => ({ ...r, key: `${r.at}-${i}` }))}
                rowKey={(r) => r.key}
                columns={[
                  { id: 'at', header: 'Time', weight: 1.5, render: (r) => dateTime(r.at) },
                  { id: 'method', header: 'Method', render: (r) => r.method ?? '—' },
                  { id: 'path', header: 'Path', weight: 2, render: (r) => <code>{r.path ?? '—'}</code> },
                  { id: 'reason', header: 'Reason', weight: 1.5, render: (r) => r.reason ?? '—' },
                ]}
              />
            )}
            {(selected.state === 'pending' || selected.state === 'learned') && (
              <>
                {selected.template && action === null && (
                  <Notice
                    tone="info"
                    actions={
                      <Button
                        size="sm"
                        variant="primary"
                        onClick={() => void applyTemplate(selected.template as string)}
                      >
                        Apply the template {selected.template}
                      </Button>
                    }
                  >
                    The template {selected.template} opens this address for reading, together with the other
                    addresses of the service. It is simpler than describing the resource by hand.
                  </Notice>
                )}
                {action === 'approve' && (
                  <ResourceForm
                    key={selected.id}
                    title={`Approve ${address(selected)}`}
                    submitLabel="Approve"
                    address={address(selected)}
                    namespace={current.name}
                    error={formError}
                    onSubmit={(body) => void approve(selected, body)}
                    onCancel={() => setAction(null)}
                  />
                )}
                {action === 'dismiss' && (
                  <Confirm
                    confirmLabel={`Dismiss ${selected.host}`}
                    onConfirm={() => void dismiss(selected)}
                    onCancel={() => setAction(null)}
                  >
                    The address stays closed, also in mode Learn, and asks no more.
                  </Confirm>
                )}
                {action === null && (
                  <div className="a3-form-row">
                    <Button variant="primary" onClick={() => setAction('approve')}>
                      Approve…
                    </Button>
                    <Button variant="danger" onClick={() => setAction('dismiss')}>
                      Dismiss…
                    </Button>
                  </div>
                )}
              </>
            )}
          </Card>
        )}
      </div>
    </ScreenStateGate>
  )
}
