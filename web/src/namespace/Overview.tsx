import type { FormEvent } from 'react'
import { createNamespace, refusalText, type NamespaceInfo } from '../api'
import { Button } from '../ui/Controls'
import { DataTable } from '../ui/DataTable'
import { Field } from '../ui/Forms'
import { StatusBadge } from '../ui/Indicators'
import { Card } from '../ui/Wizard'
import type { TabProps } from './common'

// The list of Namespaces and, for the owner, a new one (decision 47)
export default function Overview({
  owner,
  report,
  namespaces,
  onCreated,
}: TabProps & { namespaces: NamespaceInfo[]; onCreated: () => void }) {
  const onCreate = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const name = String(new FormData(form).get('name') ?? '')
    const r = await createNamespace(name)
    if (r.status === 201) {
      report(`Namespace ${name} created with the default policies`)
      form.reset()
      onCreated()
    } else report(`Namespace ${name}: ${refusalText(r.status, r.body)}`)
  }

  return (
    <Card title="Namespaces">
      <DataTable
        caption="Namespaces"
        rows={namespaces}
        rowKey={(n) => n.id}
        columns={[
          { id: 'name', header: 'Name', weight: 1.5, render: (n) => <code>{n.name}</code> },
          {
            id: 'state',
            header: 'State',
            render: (n) => (
              <StatusBadge tone={n.enabled ? 'ok' : 'neutral'} label={n.enabled ? 'enabled' : 'disabled'} />
            ),
          },
          { id: 'roles', header: 'Your roles', weight: 2, render: (n) => n.roles.join(', ') || 'member' },
        ]}
      />
      {owner && (
        <form className="a3-form" onSubmit={onCreate}>
          <div className="a3-form-row">
            <Field label="New Namespace" hint="a-z, 0-9 and -, up to 63">
              {({ id, describedBy }) => (
                <input
                  id={id}
                  className="a3-input"
                  name="name"
                  pattern="[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?"
                  aria-describedby={describedBy}
                  required
                />
              )}
            </Field>
          </div>
          <div>
            <Button variant="primary" type="submit">
              Create
            </Button>
          </div>
        </form>
      )}
    </Card>
  )
}
