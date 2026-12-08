import { useCallback, useState, type FormEvent } from 'react'
import {
  createGrant,
  fetchAssets,
  fetchGrants,
  GRANT_OPERATIONS,
  refusalText,
  revokeGrant,
  type Asset,
  type GrantInfo,
} from '../api'
import { dateTime } from '../format'
import { Button } from '../ui/Controls'
import { DataTable } from '../ui/DataTable'
import { Field } from '../ui/Forms'
import { ScreenStateGate } from '../ui/StateView'
import { Card } from '../ui/Wizard'
import type { TabProps } from './common'
import { okBody, useLoad } from './load'

// Grants of the chosen Namespace: its sources given to others, sources and models it received
export default function Grants({ owner, current, report }: TabProps) {
  const [grants, setGrants] = useState<GrantInfo[]>([])
  const [assets, setAssets] = useState<Asset[]>([])
  const read = useCallback(async () => {
    const [g, a] = await Promise.all([fetchGrants(), fetchAssets()])
    setGrants(okBody(g))
    setAssets(okBody(a))
  }, [])
  const { state, reload } = useLoad(read)

  const onGrant = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const f = new FormData(form)
    const operations = GRANT_OPERATIONS.data_asset.filter((o) => f.get(`op-${o}`))
    const to = String(f.get('to') ?? '')
    const r = await createGrant({
      resource_kind: 'data_asset',
      resource_id: String(f.get('asset_id') ?? ''),
      to_namespace: to,
      operations,
    })
    if (r.status === 201) {
      report(`${r.body?.resource_name} → ${to}: ${operations.join(', ')}`)
      form.reset()
      await reload()
    } else report(`grant to ${to}: ${refusalText(r.status, r.body)}`)
  }

  return (
    <ScreenStateGate state={state} skeletonRows={3} emptyTitle="Nothing here">
      <Card title="Grants">
        <DataTable
          caption="Grants"
          rows={grants}
          rowKey={(g) => g.id}
          columns={[
            {
              id: 'resource',
              header: 'Resource',
              weight: 2,
              render: (g) => `${g.from_namespace ? `${g.from_namespace}/` : ''}${g.resource_name}`,
            },
            { id: 'to', header: 'To', render: (g) => g.to_namespace },
            { id: 'ops', header: 'Operations', weight: 1.5, render: (g) => g.operations.join(', ') },
            {
              id: 'state',
              header: 'State',
              weight: 1.5,
              render: (g) => (g.revoked_at ? `revoked ${dateTime(g.revoked_at)}` : 'live'),
            },
            {
              id: 'revoke',
              header: '',
              render: (g) =>
                !g.revoked_at && (g.from_namespace === current.name || (owner && !g.from_namespace)) ? (
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={async () => {
                      const r = await revokeGrant(g.id)
                      report(r.status === 204 ? `grant to ${g.to_namespace} revoked` : `HTTP ${r.status}`)
                      await reload()
                    }}
                  >
                    Revoke
                  </Button>
                ) : null,
            },
          ]}
        />
        <form className="a3-form" onSubmit={onGrant}>
          <div className="a3-form-row">
            <Field label="Source">
              {({ id }) => (
                <select id={id} className="a3-input" name="asset_id" required>
                  {assets.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
                </select>
              )}
            </Field>
            <Field label="To Namespace">
              {({ id }) => <input id={id} className="a3-input" name="to" required />}
            </Field>
          </div>
          <div className="a3-form-row">
            {GRANT_OPERATIONS.data_asset.map((o) => (
              <label className="a3-check" key={o}>
                <input type="checkbox" name={`op-${o}`} /> {o}
              </label>
            ))}
          </div>
          <div>
            <Button variant="primary" type="submit">
              Grant
            </Button>
          </div>
        </form>
      </Card>
    </ScreenStateGate>
  )
}
