import { useEffect, useState } from 'react'
import {
  activateDeployment,
  createDeployment,
  fetchAgentOptions,
  namespaceOf,
  setDeploymentBindings,
  type AgentInfo,
  type AgentOptions,
  type AgentSlot,
  type CheckProblem,
  type DeploymentInfo,
} from './api'
import { ExternalRuntime } from './ExternalRuntime'
import { Button } from './ui/Controls'
import { StatusBadge } from './ui/Indicators'
import { KeyValueList, Notice } from './ui/Lists'
import { StateView } from './ui/StateView'
import type { Tone } from './ui/types'
import { slotHint } from './slots'

// The Deployment of an agent in the chosen Namespace (decision 48): the slots of its revision bound
// to resources of the Namespace, the status and the problems of the activation check.

const STATUS: Record<DeploymentInfo['status'], { tone: Tone; label: string }> = {
  draft: { tone: 'neutral', label: 'Draft' },
  active: { tone: 'ok', label: 'Active' },
  degraded: { tone: 'error', label: 'Needs attention' },
  disabled: { tone: 'neutral', label: 'Disabled' },
}

function Problems({ problems }: { problems: CheckProblem[] }) {
  if (!problems.length) return null
  return (
    <Notice tone="error">
      <ul aria-label="Check problems">
        {problems.map((p, i) => (
          <li key={`${p.slot}-${p.code}-${i}`}>
            slot <b>{p.slot}</b>: {p.code} — {p.detail}
          </li>
        ))}
      </ul>
    </Notice>
  )
}

export function DeploymentSection({ agent, onEdit }: { agent: AgentInfo; onEdit: () => void }) {
  const d = agent.deployment
  const requires = d?.requires ?? agent.revision?.card.requires ?? {}
  if (!d)
    return (
      <section aria-label="Deployment">
        <h3 className="a3-section-label">Deployment in {namespaceOf()}</h3>
        <p>Not deployed in this Namespace: its slots are not bound to any resource here.</p>
        <Button onClick={onEdit}>Deploy here</Button>
      </section>
    )
  const status = STATUS[d.status]
  return (
    <section aria-label="Deployment">
      <h3 className="a3-section-label">Deployment in {d.namespace}</h3>
      <KeyValueList
        items={[
          { key: 'Status', value: <StatusBadge tone={status.tone} label={status.label} /> },
          {
            key: 'Revision',
            value: `r${d.revision_no} (${d.revision_policy})`,
            hint: d.latest_revision_no !== d.revision_no ? `latest r${d.latest_revision_no}` : undefined,
          },
          ...Object.entries(requires).map(([slot, s]) => ({
            key: `Slot ${slot}`,
            value: d.bindings[slot]?.join(', ') || 'not bound',
            hint: slotHint(s),
          })),
        ]}
      />
      <Problems problems={d.problems} />
      <div className="a3-agent-actions">
        <Button onClick={onEdit}>Change bindings</Button>
      </div>
      {d.external && <ExternalRuntime agent={agent} deployment={d} />}
    </section>
  )
}

type Choice = { ref: string; label: string; note: string }

function choicesFor(slot: AgentSlot, options: AgentOptions, agents: string[]): Choice[] {
  if (slot.kind === 'data') {
    const kind = slot.operations.includes('query') ? 'records' : 'documents'
    return options.assets
      .filter((a) => a.kind === kind)
      .map((a) => ({
        // an own source by name, a granted one by id: a name repeats across Namespaces
        ref: a.granted ? a.id : a.name,
        label: a.granted ? `${a.namespace}/${a.name}` : a.name,
        note: `${a.data_class}${a.granted ? ', granted' : ''}`,
      }))
  }
  if (slot.kind === 'model')
    return options.models.map((m) => ({
      ref: m.name,
      label: m.name,
      note: m.external ? 'external' : m.model_id,
    }))
  if (slot.kind === 'agent') return agents.map((a) => ({ ref: a, label: a, note: 'agent' }))
  // a connection of this Namespace: the channel of the slot, or the one a tool's provider needs
  const connections = (providers: string[] | null) =>
    options.connections
      .filter((c) => providers === null || providers.includes(c.provider))
      .map((c) => ({
        ref: c.name,
        label: c.name,
        note: `connection of ${c.provider}: ${c.allowed_operations.join(', ') || 'no operation'}${c.enabled ? '' : ', disabled'}`,
      }))
  if (slot.kind === 'channel') return connections(null)
  // a tool slot: catalog operations (the ones the header names, when it names any)
  const ops = options.operations.filter((o) => !slot.operations.length || slot.operations.includes(o.name))
  const needing = [...new Set(ops.filter((o) => o.requires_connection).map((o) => o.provider))]
  return [
    ...ops.map((o) => ({ ref: o.ref, label: o.ref, note: o.effect })),
    ...(needing.length ? connections(needing) : []),
  ]
}

// Bound names (as the core shows them) → refs the API takes
function initial(d: DeploymentInfo | null | undefined, choices: Record<string, Choice[]>) {
  const out: Record<string, string[]> = {}
  for (const [slot, list] of Object.entries(choices)) {
    const bound = d?.bindings[slot] ?? []
    out[slot] = bound
      .map(
        (name) => list.find((c) => c.ref === name || c.label === name || c.label.endsWith(`/${name}`))?.ref,
      )
      .filter((r): r is string => !!r)
  }
  return out
}

// The deployment wizard: bind every slot, save, and see the check report; an empty report activates.
export function BindingsEditor({
  agent,
  agents,
  onDone,
}: {
  agent: AgentInfo
  agents: string[]
  onDone: () => void
}) {
  const requires = agent.deployment?.requires ?? agent.revision?.card.requires ?? {}
  const [options, setOptions] = useState<AgentOptions | null>(null)
  const [chosen, setChosen] = useState<Record<string, string[]>>({})
  const [result, setResult] = useState<Pick<DeploymentInfo, 'status' | 'problems'> | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const load = async () => {
      const o = await fetchAgentOptions()
      if (o.status !== 200) {
        setError(`Could not load the options: HTTP ${o.status}`)
        return
      }
      const choices = Object.fromEntries(
        Object.entries(requires).map(([slot, s]) => [slot, choicesFor(s, o.body, agents)]),
      )
      setOptions(o.body)
      setChosen(initial(agent.deployment, choices))
    }
    void load()
    // the slots of the revision do not change while the editor is open
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agent.name])

  const toggle = (slot: string, ref: string) =>
    setChosen((c) => {
      const list = c[slot] ?? []
      return { ...c, [slot]: list.includes(ref) ? list.filter((x) => x !== ref) : [...list, ref] }
    })

  const save = async () => {
    setBusy(true)
    setError(null)
    let id = agent.deployment?.id
    if (!id) {
      const made = await createDeployment(agent.name, chosen)
      if (made.status !== 201) {
        setBusy(false)
        setError(`Not deployed: ${reason(made.body)}`)
        return
      }
      id = (made.body as DeploymentInfo).id
    } else {
      const saved = await setDeploymentBindings(id, chosen)
      if (saved.status !== 200) {
        setBusy(false)
        setError(`Bindings not saved: ${reason(saved.body)}`)
        return
      }
      if ((saved.body as DeploymentInfo).status !== 'draft') {
        setBusy(false)
        setResult(saved.body as DeploymentInfo)
        return
      }
    }
    const activated = await activateDeployment(id)
    setBusy(false)
    if (activated.status === 200) setResult(activated.body as DeploymentInfo)
    else setResult({ status: 'draft', problems: problemsOf(activated.body) })
  }

  if (!options) return error ? <Notice tone="error">{error}</Notice> : <StateView kind="loading" />
  return (
    <section aria-label="Bindings" className="a3-stack">
      <h3 className="a3-section-label">Bindings in {namespaceOf()}</h3>
      {Object.entries(requires).map(([slot, s]) => (
        <fieldset className="a3-choices" key={slot}>
          <legend className="a3-field__label">
            Slot {slot} <small>{slotHint(s)}</small>
          </legend>
          {choicesFor(s, options, agents).map((c) => (
            <label className="a3-check" key={c.ref}>
              <input
                type="checkbox"
                checked={(chosen[slot] ?? []).includes(c.ref)}
                onChange={() => toggle(slot, c.ref)}
              />{' '}
              {c.label} <small>{c.note}</small>
              {s.kind === 'model' && chosen[slot]?.[0] === c.ref && <small> (default)</small>}
            </label>
          ))}
        </fieldset>
      ))}
      {error && <Notice tone="error">{error}</Notice>}
      {result && (
        <section aria-label="Check report">
          {result.problems.length ? (
            <Problems problems={result.problems} />
          ) : (
            <Notice tone="ok">
              Check passed: the Deployment is {STATUS[result.status].label.toLowerCase()}.
            </Notice>
          )}
        </section>
      )}
      <div className="a3-agent-actions">
        <Button variant="primary" loading={busy} onClick={() => void save()}>
          Save and check
        </Button>
        <Button onClick={onDone}>Done</Button>
      </div>
    </section>
  )
}

function reason(body: unknown): string {
  const d = (body as { detail?: unknown } | null)?.detail
  if (d && typeof d === 'object' && 'message' in d) return String((d as { message: unknown }).message)
  return typeof d === 'string' ? d : 'the core refused'
}

function problemsOf(body: unknown): CheckProblem[] {
  const d = (body as { detail?: { problems?: CheckProblem[] } } | null)?.detail
  return d && typeof d === 'object' && Array.isArray(d.problems) ? d.problems : []
}
