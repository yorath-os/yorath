import { useCallback, useState, type FormEvent } from 'react'
import {
  createGrant,
  fetchDeployments,
  fetchNamespaceModels,
  refusalText,
  revokeGrant,
  type DeploymentInfo,
  type NamespaceModel,
} from '../api'
import { asDataClass } from '../format'
import { Button } from '../ui/Controls'
import { DataTable } from '../ui/DataTable'
import { Field } from '../ui/Forms'
import { DataClassBadge } from '../ui/Indicators'
import { Notice } from '../ui/Lists'
import { ScreenStateGate, StateView } from '../ui/StateView'
import { Card } from '../ui/Wizard'
import { Confirm, type TabProps } from './common'
import { okBody, useLoad } from './load'

/** Agents whose Deployment here has the model bound in a model slot. */
function usersOf(model: string, deployments: DeploymentInfo[]): string[] {
  return deployments
    .filter((d) =>
      Object.entries(d.requires).some(
        ([slot, need]) => need.kind === 'model' && (d.bindings[slot] ?? []).includes(model),
      ),
    )
    .map((d) => d.agent)
}

// Models granted to the chosen Namespace. The owner grants a model of the installation and takes
// it back; an admin of the Namespace reads the list.
export default function Models({ owner, current, report }: TabProps) {
  const [models, setModels] = useState<NamespaceModel[]>([])
  const [deployments, setDeployments] = useState<DeploymentInfo[]>([])
  const [revoking, setRevoking] = useState<NamespaceModel | null>(null)

  const read = useCallback(async () => {
    const [m, d] = await Promise.all([fetchNamespaceModels(), fetchDeployments()])
    setModels(okBody(m))
    setDeployments(okBody(d))
  }, [])
  const { state, reload } = useLoad(read)

  const granted = models.filter((m) => m.grant_id !== null)
  const free = models.filter((m) => m.grant_id === null)

  const onGrant = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const id = String(new FormData(e.currentTarget).get('model_id') ?? '')
    const model = free.find((m) => m.id === id)
    if (!model) return
    const r = await createGrant({
      resource_kind: 'model_resource',
      resource_id: model.id,
      to_namespace: current.name,
      operations: ['invoke'],
    })
    report(
      r.status === 201
        ? `${model.name} granted to ${current.name}`
        : `${model.name}: ${refusalText(r.status, r.body)}`,
    )
    await reload()
  }
  const revoke = async (model: NamespaceModel) => {
    setRevoking(null)
    const r = await revokeGrant(model.grant_id as string)
    report(
      r.status === 204 ? `${model.name} taken back from ${current.name}` : `${model.name}: HTTP ${r.status}`,
    )
    await reload()
  }

  return (
    <ScreenStateGate state={state} skeletonRows={3} emptyTitle="Nothing here">
      <div className="a3-stack">
        <Notice tone="info">
          The keys of this Namespace — Deployment keys and API keys — call only the models granted to it.
        </Notice>
        {granted.length === 0 ? (
          <StateView
            kind="empty"
            title="No models"
            description="No model is granted to this Namespace: its keys cannot call any model."
          />
        ) : (
          <Card title={`Models of ${current.name}`}>
            <DataTable
              caption={`Models of ${current.name}`}
              rows={granted}
              rowKey={(m) => m.id}
              columns={[
                {
                  id: 'name',
                  header: 'Model',
                  weight: 2,
                  render: (m) => (
                    <span className="a3-cell-stack">
                      <code>{m.name}</code>
                      {m.external && <small>external: the request leaves the server</small>}
                    </span>
                  ),
                },
                { id: 'provider', header: 'Provider', render: (m) => m.provider },
                {
                  id: 'classes',
                  header: 'Data classes',
                  weight: 2.5,
                  render: (m) => (
                    <span className="a3-form-row">
                      {m.data_classes.map((c) => {
                        const known = asDataClass(c)
                        return known ? <DataClassBadge key={c} dataClass={known} /> : <span key={c}>{c}</span>
                      })}
                    </span>
                  ),
                },
                {
                  id: 'used',
                  header: 'Bound in',
                  weight: 1.5,
                  render: (m) => usersOf(m.name, deployments).join(', ') || '—',
                },
                ...(owner
                  ? [
                      {
                        id: 'revoke',
                        header: '',
                        render: (m: NamespaceModel) => (
                          <Button
                            size="sm"
                            variant="danger"
                            aria-label={`Take back: ${m.name}`}
                            onClick={() => setRevoking(m)}
                          >
                            Take back
                          </Button>
                        ),
                      },
                    ]
                  : []),
              ]}
            />
            {revoking && (
              <Confirm
                confirmLabel={`Take back ${revoking.name}`}
                onConfirm={() => void revoke(revoking)}
                onCancel={() => setRevoking(null)}
              >
                {usersOf(revoking.name, deployments).length > 0
                  ? `Bound in the Deployment of ${usersOf(revoking.name, deployments).join(', ')}: its calls of this model will be refused.`
                  : 'No Deployment of this Namespace has the model bound.'}{' '}
                The keys of {current.name} stop calling {revoking.name} at once.
              </Confirm>
            )}
          </Card>
        )}
        {owner && free.length > 0 && (
          <Card title="Grant a model">
            <form className="a3-form" onSubmit={onGrant}>
              <div className="a3-form-row">
                <Field label="Model of the installation">
                  {({ id }) => (
                    <select id={id} className="a3-input" name="model_id" required>
                      {free.map((m) => (
                        <option key={m.id} value={m.id}>
                          {m.name}
                          {m.external ? ' — external' : ''}
                        </option>
                      ))}
                    </select>
                  )}
                </Field>
              </div>
              <div>
                <Button variant="primary" type="submit">
                  Grant to {current.name}
                </Button>
              </div>
            </form>
          </Card>
        )}
      </div>
    </ScreenStateGate>
  )
}
