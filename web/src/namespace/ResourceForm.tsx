import { useState, type FormEvent } from 'react'
import {
  AUTH_SCHEMES,
  RESOURCE_GROUPS,
  type AuthScheme,
  type GatewayResource,
  type ResourceAccess,
  type ResourceBody,
  type ResourceGroup,
} from '../api'
import { Button } from '../ui/Controls'
import { Field } from '../ui/Forms'
import { Notice } from '../ui/Lists'

const AUTH_LABELS: Record<AuthScheme, string> = {
  none: 'No secret',
  bearer: 'Bearer token',
  basic: 'Basic (user:password)',
  header: 'Own header',
}
const GROUP_LABELS: Record<ResourceGroup, string> = {
  external_service: 'External service',
  local_data: 'Local data',
  local_model: 'Local model',
}
const list = (text: string) => text.split(/[\s,]+/).filter(Boolean)

/**
 * One form for a resource of the gateway: a new one, a change, a look at the one the product made,
 * and the approval of a resource request (its address is fixed, the right is chosen explicitly).
 */
export function ResourceForm({
  title,
  submitLabel,
  resource,
  address,
  namespace,
  readOnly = false,
  error,
  onSubmit,
  onCancel,
}: {
  title: string
  submitLabel: string
  /** The resource being changed or shown; none for a new one. */
  resource?: GatewayResource
  /** Approval of a request: the address the runtime called, not editable. */
  address?: string
  namespace: string
  readOnly?: boolean
  /** The refusal of the core: the form stays open with what was typed. */
  error?: string
  onSubmit: (body: ResourceBody) => void
  onCancel: () => void
}) {
  const [name, setName] = useState(resource?.name ?? '')
  const [hosts, setHosts] = useState(resource ? resource.hosts.join(', ') : '')
  const [upstream, setUpstream] = useState(resource?.upstream ?? '')
  const [access, setAccess] = useState<ResourceAccess | null>(resource?.access ?? null)
  const [scheme, setScheme] = useState<AuthScheme>(resource?.auth_scheme ?? 'none')
  const [header, setHeader] = useState(resource?.auth_header ?? '')
  const [prefix, setPrefix] = useState(resource?.auth_prefix ?? '')
  const [secret, setSecret] = useState('')
  const [paths, setPaths] = useState(resource ? resource.paths.join(', ') : '')
  const [kind, setKind] = useState<ResourceGroup>(resource?.kind ?? 'external_service')
  const [accessError, setAccessError] = useState(false)

  const submit = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault()
    if (access === null) {
      setAccessError(true)
      return
    }
    onSubmit({
      name,
      kind,
      hosts: list(hosts),
      upstream: upstream.trim() || null,
      auth_scheme: scheme,
      auth_header: scheme === 'header' ? header.trim() || null : null,
      auth_prefix: scheme === 'header' ? prefix || null : null,
      ...(secret ? { secret } : {}),
      access,
      paths: list(paths),
    })
  }

  return (
    <form className="a3-form" aria-label={title} onSubmit={submit}>
      <p className="a3-section-label">{title}</p>
      {error && <Notice tone="error">{error}</Notice>}
      <div className="a3-form-row">
        <Field label="Name" hint="a-z, 0-9 and -; the name in the journal and in the CLI">
          {({ id, describedBy }) => (
            <input
              id={id}
              className="a3-input"
              value={name}
              onChange={(e) => setName(e.target.value)}
              aria-describedby={describedBy}
              disabled={readOnly || (resource !== undefined && !address)}
              required
            />
          )}
        </Field>
        {address ? (
          <Field label="Address the runtime called">
            {({ id }) => <input id={id} className="a3-input" value={address} disabled />}
          </Field>
        ) : (
          <Field
            label="Addresses in the scenario"
            hint={`What the runtime calls, for example crm.${namespace}.yorath.internal; several through a comma`}
          >
            {({ id, describedBy }) => (
              <input
                id={id}
                className="a3-input"
                value={hosts}
                onChange={(e) => setHosts(e.target.value)}
                aria-describedby={describedBy}
                disabled={readOnly}
                required
              />
            )}
          </Field>
        )}
      </div>
      <div className="a3-form-row">
        <Field
          label="Real address"
          hint="Where the gateway sends the call, for example https://crm.example.com; empty: the address itself"
        >
          {({ id, describedBy }) => (
            <input
              id={id}
              className="a3-input"
              value={upstream}
              onChange={(e) => setUpstream(e.target.value)}
              aria-describedby={describedBy}
              disabled={readOnly}
            />
          )}
        </Field>
        <Field label="Group">
          {({ id }) => (
            <select
              id={id}
              className="a3-input"
              value={kind}
              onChange={(e) => setKind(e.target.value as ResourceGroup)}
              disabled={readOnly}
            >
              {RESOURCE_GROUPS.map((g) => (
                <option key={g} value={g}>
                  {GROUP_LABELS[g]}
                </option>
              ))}
            </select>
          )}
        </Field>
      </div>
      <fieldset className="a3-stack" aria-describedby={accessError ? 'resource-access-error' : undefined}>
        <legend className="a3-section-label">Access</legend>
        <div className="a3-form-row">
          <label className="a3-check">
            <input
              type="radio"
              name="access"
              checked={access === 'read'}
              onChange={() => {
                setAccess('read')
                setAccessError(false)
              }}
              disabled={readOnly}
            />{' '}
            read — GET, HEAD, OPTIONS only
          </label>
          <label className="a3-check">
            <input
              type="radio"
              name="access"
              checked={access === 'write'}
              onChange={() => {
                setAccess('write')
                setAccessError(false)
              }}
              disabled={readOnly}
            />{' '}
            write — every method
          </label>
        </div>
        {accessError && (
          <p id="resource-access-error" className="a3-field__error" role="alert">
            Choose read or write: the gateway has no default right
          </p>
        )}
      </fieldset>
      <div className="a3-form-row">
        <Field label="Authorization">
          {({ id }) => (
            <select
              id={id}
              className="a3-input"
              value={scheme}
              onChange={(e) => setScheme(e.target.value as AuthScheme)}
              disabled={readOnly}
            >
              {AUTH_SCHEMES.map((s) => (
                <option key={s} value={s}>
                  {AUTH_LABELS[s]}
                </option>
              ))}
            </select>
          )}
        </Field>
        {scheme !== 'none' && !readOnly && (
          <Field
            label="Secret"
            hint={
              resource?.secret_set
                ? 'A secret is stored and is never shown; empty keeps it'
                : 'Stored encrypted; the gateway puts it into the call, the runtime never sees it'
            }
          >
            {({ id, describedBy }) => (
              <input
                id={id}
                className="a3-input"
                type="password"
                autoComplete="off"
                value={secret}
                onChange={(e) => setSecret(e.target.value)}
                aria-describedby={describedBy}
              />
            )}
          </Field>
        )}
      </div>
      {scheme === 'header' && (
        <div className="a3-form-row">
          <Field label="Header name">
            {({ id }) => (
              <input
                id={id}
                className="a3-input"
                value={header}
                onChange={(e) => setHeader(e.target.value)}
                disabled={readOnly}
                required
              />
            )}
          </Field>
          <Field label="Value prefix" hint="Put before the secret, for example Token">
            {({ id, describedBy }) => (
              <input
                id={id}
                className="a3-input"
                value={prefix}
                onChange={(e) => setPrefix(e.target.value)}
                aria-describedby={describedBy}
                disabled={readOnly}
              />
            )}
          </Field>
        </div>
      )}
      <div className="a3-form-row">
        <Field label="Path prefixes" hint="Empty: every path; several through a comma, for example /api/v1/">
          {({ id, describedBy }) => (
            <input
              id={id}
              className="a3-input"
              value={paths}
              onChange={(e) => setPaths(e.target.value)}
              aria-describedby={describedBy}
              disabled={readOnly}
            />
          )}
        </Field>
      </div>
      <div className="a3-form-row">
        {!readOnly && (
          <Button variant="primary" type="submit">
            {submitLabel}
          </Button>
        )}
        <Button variant="secondary" onClick={onCancel}>
          {readOnly ? 'Close' : 'Cancel'}
        </Button>
      </div>
    </form>
  )
}
