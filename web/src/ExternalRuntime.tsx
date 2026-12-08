import { useCallback, useEffect, useState } from 'react'
import {
  createDeploymentKey,
  fetchDeploymentKeys,
  revokeDeploymentKey,
  type AgentInfo,
  type AgentSlot,
  type DeploymentInfo,
  type DeploymentKeyInfo,
} from './api'
import { Button } from './ui/Controls'
import { KeyValueList, Notice } from './ui/Lists'

// An agent on Dify or another runtime outside Yorath (decision 50): what Yorath controls and what
// it does not see, the operations API with an example, and the Deployment keys of the workflow.

const RUNTIMES: Record<string, string> = { dify: 'Dify', external: 'External workflow' }
const NOT_SEEN =
  'triggers, the workflow logic, other data sources and connections set up in the runtime itself'

function controlled(requires: Record<string, AgentSlot>): string {
  const data = Object.values(requires).some((s) => s.kind !== 'model' && s.kind !== 'agent')
  return data ? 'the model and the data' : 'the model'
}

function example(d: DeploymentInfo): string {
  const entry = Object.entries(d.requires).find(([, s]) => s.kind !== 'model' && s.operations.length)
  if (!entry)
    return [
      `curl https://${window.location.host}/v1/chat/completions \\`,
      '  -H "Authorization: Bearer $YORATH_KEY" -H "X-Yorath-Run: $RUN_ID" \\',
      `  -d '{"messages": [{"role": "user", "content": "Hello"}]}'`,
    ].join('\n')
  const [slot, spec] = entry
  const op = spec.operations[0]
  const body = op === 'search' ? '{"query": "response time"}' : '{}'
  return [
    `curl https://${window.location.host}/api/v1/slots/${slot}/${op} \\`,
    '  -H "Authorization: Bearer $YORATH_KEY" -H "X-Yorath-Run: $RUN_ID" \\',
    `  -H "Content-Type: application/json" -d '${body}'`,
  ].join('\n')
}

function when(at: string | null): string {
  return at ? new Date(at).toLocaleString() : 'never'
}

export function ExternalRuntime({ agent, deployment }: { agent: AgentInfo; deployment: DeploymentInfo }) {
  const ext = deployment.external
  const [keys, setKeys] = useState<DeploymentKeyInfo[] | null>(null)
  const [shown, setShown] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(
    () =>
      fetchDeploymentKeys(deployment.id).then((r) =>
        r.status === 200 ? setKeys(r.body) : setError('The keys could not be read.'),
      ),
    [deployment.id],
  )
  useEffect(() => {
    void load()
  }, [load])
  if (!ext) return null
  const issue = async () => {
    const r = await createDeploymentKey(deployment.id, null)
    if (r.status === 201 && r.body) {
      setShown(r.body.key)
      setError(null)
      await load()
    } else {
      const detail = (r.body as unknown as { detail?: { message?: string } } | null)?.detail
      setError(detail?.message ?? 'The key was not issued.')
    }
  }
  const revoke = async (id: string) => {
    if ((await revokeDeploymentKey(deployment.id, id)) === 204) await load()
  }
  const runtime = RUNTIMES[deployment.runtime ?? agent.runtime] ?? agent.runtime
  const share = ext.runs ? Math.round((100 * ext.uncorrelated) / ext.runs) : 0
  return (
    <section aria-label="External runtime">
      <h3 className="a3-section-label">
        {runtime} · control: {agent.control_level}
      </h3>
      <KeyValueList
        items={[
          { key: 'Yorath controls', value: controlled(deployment.requires) },
          { key: 'Yorath does not see', value: NOT_SEEN },
          {
            key: 'Class ceiling',
            value: ext.data_class,
            hint: `the owner allows ${runtime} up to ${ext.runtime_ceiling}`,
          },
          {
            key: 'Runs',
            value: String(ext.runs),
            hint: ext.runs ? `${share}% of the calls came without X-Yorath-Run` : undefined,
          },
          { key: 'Operations API', value: `https://${window.location.host}/api/v1/slots` },
        ]}
      />
      <pre className="a3-code" aria-label="Example call" tabIndex={0}>
        <code>{example(deployment)}</code>
      </pre>
      <h4 className="a3-section-label">Deployment keys</h4>
      {shown && (
        <Notice tone="warn">
          <p>Copy the key now: it is not shown again.</p>
          <code aria-label="New key">{shown}</code>
        </Notice>
      )}
      {error && <Notice tone="error">{error}</Notice>}
      {keys && keys.length === 0 && <p>No key: the workflow cannot call Yorath yet.</p>}
      {keys && keys.length > 0 && (
        <ul aria-label="Keys">
          {keys.map((k) => (
            <li key={k.id}>
              <code>{k.prefix}…</code> {k.live ? 'live' : k.revoked_at ? 'revoked' : 'expired'}
              {k.expires_at ? `, expires ${when(k.expires_at)}` : ''}, last call {when(k.last_used_at)}
              {k.last_used_from ? ` from ${k.last_used_from}` : ''}{' '}
              {k.live && (
                <Button size="sm" variant="danger" onClick={() => void revoke(k.id)}>
                  Revoke {k.prefix}
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <Button onClick={() => void issue()}>Issue a key</Button>
    </section>
  )
}
