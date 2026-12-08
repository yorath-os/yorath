import { useCallback, useState, type FormEvent } from 'react'
import {
  createApiKey,
  fetchDeploymentKeys,
  fetchDeployments,
  fetchGatewayStatus,
  fetchNamespaceKeys,
  fetchNamespaceModels,
  refusalText,
  revokeNamespaceKey,
  type ApiKey,
  type ApiKeyCreated,
  type DeploymentKeyInfo,
  type GatewayStatus,
  type NamespaceModel,
  type Refusal,
} from '../api'
import { ModelsPicker } from '../ApiKeys'
import { dateTime, lastCallText } from '../format'
import { Button } from '../ui/Controls'
import { CopyBlock } from '../ui/CopyBlock'
import { DataTable } from '../ui/DataTable'
import { Field } from '../ui/Forms'
import { KeyValueList, Notice } from '../ui/Lists'
import { ScreenStateGate } from '../ui/StateView'
import { Card } from '../ui/Wizard'
import { Confirm, type TabProps } from './common'
import { okBody, useLoad } from './load'

type DeploymentKey = DeploymentKeyInfo & { agent: string }
const modelsText = (models: string[] | null | undefined) =>
  !models ? 'every granted model' : models.map((m) => (m === 'local/*' ? 'local models' : m)).join(', ')

// Every key of the chosen Namespace in one place: the gateway token, the Deployment keys and the
// API keys issued here. A key value is shown only in the answer to issuing it.
export default function Keys({ current, report }: TabProps) {
  const [gateway, setGateway] = useState<GatewayStatus | null>(null)
  const [deploymentKeys, setDeploymentKeys] = useState<DeploymentKey[]>([])
  const [keys, setKeys] = useState<ApiKey[]>([])
  const [models, setModels] = useState<NamespaceModel[]>([])
  const [picked, setPicked] = useState<string[] | null>(null)
  const [created, setCreated] = useState<ApiKeyCreated | null>(null) // lives until the tab is left
  const [error, setError] = useState<string | null>(null)
  const [revoking, setRevoking] = useState<ApiKey | null>(null)

  const read = useCallback(async () => {
    const [g, d, k, m] = await Promise.all([
      fetchGatewayStatus(),
      fetchDeployments(),
      fetchNamespaceKeys(),
      fetchNamespaceModels(),
    ])
    setGateway(okBody(g))
    setKeys(okBody(k).filter((key) => key.revoked_at === null))
    setModels(okBody(m).filter((model) => model.grant_id !== null))
    const perDeployment = await Promise.all(
      okBody(d).map(async (deployment) =>
        okBody(await fetchDeploymentKeys(deployment.id))
          .filter((key) => key.live)
          .map((key) => ({ ...key, agent: deployment.agent })),
      ),
    )
    setDeploymentKeys(perDeployment.flat())
  }, [])
  const { state, reload } = useLoad(read)

  const onCreate = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const name = String(new FormData(form).get('name') ?? '').trim()
    if (picked !== null && picked.length === 0) {
      setError('Tick at least one model, or choose "All models".')
      return
    }
    const r = await createApiKey(name, null, picked)
    if (r.status === 201 && r.body) {
      setCreated(r.body)
      setError(null)
      setPicked(null)
      form.reset()
      await reload()
    } else setError(refusalText(r.status, r.body as Refusal | null))
  }
  const revoke = async (key: ApiKey) => {
    setRevoking(null)
    const r = await revokeNamespaceKey(key.id)
    report(
      r.status === 204
        ? `API key ${key.name} of ${key.login} revoked`
        : `API key ${key.name}: ${refusalText(r.status, r.body)}`,
    )
    if (created?.id === key.id) setCreated(null)
    await reload()
  }

  return (
    <ScreenStateGate state={state} skeletonRows={4} emptyTitle="Nothing here">
      <div className="a3-stack">
        {gateway && gateway.mode !== 'off' && (
          <Notice tone="warn">
            The gateway of this Namespace is on: its keys are accepted only from the Namespace network,
            through the gateway. A call from anywhere else is refused. See{' '}
            <a href="#namespaces/network">Network</a>.
          </Notice>
        )}
        <Card title="Gateway token">
          <KeyValueList
            items={[
              {
                key: 'Namespace token',
                value: gateway?.token_set ? 'issued' : 'not issued',
                hint: 'One per Namespace; the runtime sends it to the gateway instead of real secrets',
              },
            ]}
          />
          <p className="a3-text-xs">
            A new token is issued on the <a href="#namespaces/network">Network</a> tab.
          </p>
        </Card>
        <Card title="Deployment keys">
          {deploymentKeys.length === 0 ? (
            <p className="a3-text-xs">
              No Deployment of this Namespace has a live key. A key is issued on the page of the agent.
            </p>
          ) : (
            <DataTable
              caption="Deployment keys"
              rows={deploymentKeys}
              rowKey={(k) => k.id}
              columns={[
                { id: 'agent', header: 'Deployment', weight: 1.5, render: (k) => k.agent },
                { id: 'prefix', header: 'Key', weight: 1.5, render: (k) => <code>{k.prefix}…</code> },
                {
                  id: 'expires',
                  header: 'Expires',
                  weight: 1.5,
                  render: (k) => (k.expires_at ? dateTime(k.expires_at) : 'never'),
                },
                {
                  id: 'used',
                  header: 'Last call',
                  weight: 2,
                  render: (k) =>
                    `${lastCallText(k.last_used_at)}${k.last_used_from ? ` from ${k.last_used_from}` : ''}`,
                },
              ]}
            />
          )}
        </Card>
        <Card title="API keys">
          {keys.length === 0 ? (
            <p className="a3-text-xs">No API key is issued in this Namespace.</p>
          ) : (
            <DataTable
              caption="API keys"
              rows={keys}
              rowKey={(k) => k.id}
              columns={[
                { id: 'name', header: 'Name', weight: 1.2, render: (k) => k.name },
                { id: 'prefix', header: 'Key', weight: 1.5, render: (k) => <code>{k.prefix}…</code> },
                { id: 'login', header: 'Owner', render: (k) => k.login },
                {
                  id: 'models',
                  header: 'Models',
                  weight: 2,
                  render: (k) => (k.agent ? `agent ${k.agent}` : modelsText(k.models)),
                },
                { id: 'created', header: 'Created', weight: 1.5, render: (k) => dateTime(k.created_at) },
                { id: 'used', header: 'Last call', render: (k) => lastCallText(k.last_used_at) },
                {
                  id: 'revoke',
                  header: '',
                  render: (k) => (
                    <Button
                      size="sm"
                      variant="danger"
                      aria-label={`Revoke: ${k.name} of ${k.login}`}
                      onClick={() => setRevoking(k)}
                    >
                      Revoke
                    </Button>
                  ),
                },
              ]}
            />
          )}
          {revoking && (
            <Confirm
              confirmLabel={`Revoke ${revoking.name}`}
              onConfirm={() => void revoke(revoking)}
              onCancel={() => setRevoking(null)}
            >
              The key {revoking.prefix}… of {revoking.login} stops working at once and cannot be restored.
            </Confirm>
          )}
          {created && (
            <>
              <CopyBlock label="Key" text={created.key} where={`Key "${created.name}"`} />
              <Notice tone="warn">Copy the key now: it is not stored and will not be shown again.</Notice>
            </>
          )}
          <form className="a3-form" aria-label="New API key" onSubmit={onCreate}>
            <div className="a3-form-row">
              <Field
                label="New API key"
                hint={`Your key in ${current.name}: it calls only the models granted here`}
              >
                {({ id, describedBy }) => (
                  <input
                    id={id}
                    className="a3-input"
                    name="name"
                    maxLength={100}
                    aria-describedby={describedBy}
                    required
                  />
                )}
              </Field>
            </div>
            <ModelsPicker legend="Models of the key" catalog={models} value={picked} onChange={setPicked} />
            {error && <Notice tone="error">{error}</Notice>}
            <div>
              <Button variant="primary" type="submit">
                Issue the key
              </Button>
            </div>
          </form>
        </Card>
      </div>
    </ScreenStateGate>
  )
}
