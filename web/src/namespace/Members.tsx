import { useCallback, useState, type FormEvent } from 'react'
import {
  fetchMembers,
  NAMESPACE_ROLES,
  refusalText,
  removeMember,
  setMember,
  type MemberInfo,
  type NamespaceRole,
} from '../api'
import { Button } from '../ui/Controls'
import { DataTable } from '../ui/DataTable'
import { Field } from '../ui/Forms'
import { ScreenStateGate } from '../ui/StateView'
import { Card } from '../ui/Wizard'
import type { TabProps } from './common'
import { okBody, useLoad } from './load'

// Members of the chosen Namespace and their roles, for its admin
export default function Members({ current, report }: TabProps) {
  const [members, setMembers] = useState<MemberInfo[]>([])
  const read = useCallback(async () => {
    setMembers(okBody(await fetchMembers(current.name)))
  }, [current.name])
  const { state, reload } = useLoad(read)

  const onMember = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    const form = e.currentTarget
    const f = new FormData(form)
    const login = String(f.get('login') ?? '')
    const roles = NAMESPACE_ROLES.filter((r) => f.get(`role-${r}`))
    const r = await setMember(current.name, login, roles as NamespaceRole[])
    if (r.status === 200) {
      report(`${login}: ${roles.join(', ') || 'member'}`)
      form.reset()
      await reload()
    } else report(`${login}: ${refusalText(r.status, r.body)}`)
  }

  return (
    <ScreenStateGate state={state} skeletonRows={3} emptyTitle="Nothing here">
      <Card title={`Members of ${current.name}`}>
        <DataTable
          caption={`Members of ${current.name}`}
          rows={members}
          rowKey={(m) => m.user_id}
          columns={[
            { id: 'login', header: 'Login', weight: 1.5, render: (m) => <code>{m.login}</code> },
            { id: 'name', header: 'Name', weight: 1.5, render: (m) => m.display_name },
            { id: 'roles', header: 'Roles', weight: 2, render: (m) => m.roles.join(', ') || 'member' },
            {
              id: 'remove',
              header: '',
              render: (m) => (
                <Button
                  size="sm"
                  variant="danger"
                  onClick={async () => {
                    const r = await removeMember(current.name, m.login)
                    report(r.status === 204 ? `${m.login} removed` : `${m.login}: HTTP ${r.status}`)
                    await reload()
                  }}
                >
                  Remove
                </Button>
              ),
            },
          ]}
        />
        <form className="a3-form" onSubmit={onMember}>
          <div className="a3-form-row">
            <Field label="Login" hint="Adds the user or replaces their roles">
              {({ id, describedBy }) => (
                <input id={id} className="a3-input" name="login" aria-describedby={describedBy} required />
              )}
            </Field>
          </div>
          <div className="a3-form-row">
            {NAMESPACE_ROLES.map((r) => (
              <label className="a3-check" key={r}>
                <input type="checkbox" name={`role-${r}`} /> {r}
              </label>
            ))}
          </div>
          <div>
            <Button variant="primary" type="submit">
              Save member
            </Button>
          </div>
        </form>
      </Card>
    </ScreenStateGate>
  )
}
