import { useEffect, useState, type FormEvent } from 'react'
import { fetchProviderKeys, setOpenRouter, setOpenRouterModel, setTavily, type ProviderKeys } from './api'
import { Button } from './ui/Controls'
import { Field } from './ui/Forms'
import { StatusBadge } from './ui/Indicators'
import { Notice } from './ui/Lists'
import { StateView } from './ui/StateView'
import { Window } from './ui/Window'
import { Card } from './ui/Wizard'

const providers = {
  openrouter: {
    name: 'OpenRouter',
    consent:
      'I agree to send request text and selected Public and Internal document fragments to OpenRouter.',
    save: setOpenRouter,
  },
  tavily: {
    name: 'Tavily',
    consent: 'I agree to send web search query text to Tavily.',
    save: setTavily,
  },
}

type SaveResult =
  { kind: 'saving' } | { kind: 'error'; message: string } | { kind: 'saved'; warnings: string[] }

function saveError(detail: unknown, provider: string) {
  if (detail === 'invalid_api_key') return `${provider} rejected the key. Check that it is valid.`
  if (detail === 'invalid_key_input') return 'Enter a key between 10 and 500 characters without spaces.'
  if (detail === 'consent_required') return 'Confirm consent before saving.'
  if (detail === 'secret_store_unavailable') return 'The secret store is unavailable.'
  if (detail === 'openrouter_unreachable') return 'OpenRouter could not be reached from this server.'
  if (
    typeof detail === 'object' &&
    detail !== null &&
    'code' in detail &&
    detail.code === 'provider_access_denied'
  )
    return 'OpenRouter refused access from this server. This may be a regional restriction.'
  return 'Could not save the key. Try again.'
}

function openRouterWarnings(warnings: string[] = []) {
  const messages: string[] = []
  if (warnings.includes('pricing_unavailable'))
    messages.push('OpenRouter model prices could not be refreshed.')
  if (warnings.includes('window_unavailable'))
    messages.push('The OpenRouter model context window could not be refreshed.')
  return messages
}

function ProviderKeyForm({
  provider,
  configured,
  onModel,
}: {
  provider: keyof typeof providers
  configured: boolean
  onModel?: (model: string) => void
}) {
  const { name, consent, save } = providers[provider]
  const [result, setResult] = useState<SaveResult>()
  const [stored, setStored] = useState(configured)
  const saving = result?.kind === 'saving'

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const form = event.currentTarget
    const fields = new FormData(form)
    const key = String(fields.get('api_key') ?? '').trim()
    if (!key || fields.get('consent') !== 'on') {
      setResult({ kind: 'error', message: 'Enter a key and confirm consent before saving.' })
      return
    }
    setResult({ kind: 'saving' })
    try {
      const { status, body } = await save(key, true)
      if (status !== 200) {
        setResult({ kind: 'error', message: saveError(body.detail, name) })
        return
      }
      const warnings: string[] = []
      if ('warning' in body && body.warning) warnings.push(body.warning)
      if ('warnings' in body) warnings.push(...openRouterWarnings(body.warnings))
      if ('model' in body && body.model) onModel?.(body.model.model_id)
      form.reset()
      setStored(true)
      setResult({ kind: 'saved', warnings })
    } catch {
      setResult({ kind: 'error', message: 'Could not confirm whether the key was saved. Try again.' })
    }
  }

  return (
    <Card
      title={name}
      titleExtra={
        <StatusBadge tone={stored ? 'ok' : 'neutral'} label={stored ? 'Configured' : 'Not configured'} />
      }
    >
      <form className="a3-form" aria-label={name} onSubmit={submit}>
        <Field label={`${name} API key`}>
          {({ id }) => (
            <input
              id={id}
              className="a3-input"
              name="api_key"
              type="password"
              autoComplete="off"
              required
              minLength={10}
              maxLength={500}
              disabled={saving}
            />
          )}
        </Field>
        <label className="a3-check">
          <input type="checkbox" name="consent" required disabled={saving} /> {consent}
        </label>
        <div>
          <Button type="submit" disabled={saving}>
            {saving ? 'Saving…' : 'Save key'}
          </Button>
        </div>
        {result?.kind === 'error' && <Notice tone="error">{result.message}</Notice>}
        {result?.kind === 'saved' && (
          <>
            <Notice tone="info">{name} key saved.</Notice>
            {result.warnings.map((warning) => (
              <Notice key={warning} tone="warn">
                {warning}
              </Notice>
            ))}
          </>
        )}
      </form>
    </Card>
  )
}

function OpenRouterModelForm({ currentModel }: { currentModel: string }) {
  const [savedModel, setSavedModel] = useState(currentModel)
  const [result, setResult] = useState<SaveResult>()
  const saving = result?.kind === 'saving'

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    const model = String(new FormData(event.currentTarget).get('model_id') ?? '').trim()
    if (!model) return
    setResult({ kind: 'saving' })
    try {
      const { status, body } = await setOpenRouterModel(model)
      if (status === 200 && body?.model_id) {
        setSavedModel(body.model_id)
        setResult({ kind: 'saved', warnings: openRouterWarnings(body.warnings) })
      } else {
        const message =
          body?.detail === 'openrouter_model_not_found'
            ? 'OpenRouter does not list this model ID.'
            : body?.detail === 'openrouter_catalog_unavailable'
              ? 'The OpenRouter model catalog could not be reached.'
              : 'Could not save the OpenRouter model.'
        setResult({ kind: 'error', message })
      }
    } catch {
      setResult({ kind: 'error', message: 'Could not confirm whether the OpenRouter model was saved.' })
    }
  }

  return (
    <Card title="OpenRouter model">
      <form className="a3-form" aria-label="OpenRouter model" onSubmit={submit}>
        <Field
          label="OpenRouter model ID"
          hint="Clients call openrouter/default. Enter the ID from the OpenRouter catalog."
        >
          {({ id, describedBy }) => (
            <input
              id={id}
              aria-describedby={describedBy}
              className="a3-input"
              name="model_id"
              defaultValue={currentModel}
              placeholder="openai/gpt-5.5"
              maxLength={200}
              required
              disabled={saving}
            />
          )}
        </Field>
        <p className="a3-text-xs">
          Current model: <span className="a3-mono">{savedModel}</span>
        </p>
        <div>
          <Button type="submit" disabled={saving}>
            {saving ? 'Saving…' : 'Save model'}
          </Button>
        </div>
        {result?.kind === 'error' && <Notice tone="error">{result.message}</Notice>}
        {result?.kind === 'saved' && (
          <>
            <Notice tone="info">OpenRouter model saved.</Notice>
            {result.warnings.map((warning) => (
              <Notice key={warning} tone="warn">
                {warning}
              </Notice>
            ))}
          </>
        )}
      </form>
    </Card>
  )
}

export default function Configuration() {
  const [keys, setKeys] = useState<ProviderKeys | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let active = true
    void fetchProviderKeys()
      .then(({ status, body }) => {
        if (!active) return
        if (status === 200) setKeys(body)
        else setFailed(true)
      })
      .catch(() => {
        if (active) setFailed(true)
      })
    return () => {
      active = false
    }
  }, [attempt])

  return (
    <Window title="Configuration">
      {keys ? (
        <div className="a3-card-row">
          <ProviderKeyForm
            provider="openrouter"
            configured={keys.openrouter}
            onModel={(model) => {
              if (!keys.openrouter_model) setKeys({ ...keys, openrouter: true, openrouter_model: model })
            }}
          />
          {keys.openrouter && keys.openrouter_model && (
            <OpenRouterModelForm currentModel={keys.openrouter_model} />
          )}
          <ProviderKeyForm provider="tavily" configured={keys.tavily} />
        </div>
      ) : failed ? (
        <StateView
          kind="error"
          title="Could not load key status"
          actionLabel="Retry"
          onAction={() => {
            setFailed(false)
            setAttempt((previous) => previous + 1)
          }}
        />
      ) : (
        <StateView kind="loading" title="Loading key status…" />
      )}
    </Window>
  )
}
