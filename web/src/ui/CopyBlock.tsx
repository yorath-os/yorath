import { useState } from 'react'
import { Icon } from './Icon'

// A command or value with a copy button in its corner, as code blocks on documentation sites have
export function CopyBlock({ label, text, where }: { label: string; text: string; where?: string }) {
  const [done, setDone] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text)
      setDone(true)
      setTimeout(() => setDone(false), 2000)
    } catch {
      setDone(false)
    }
  }
  return (
    <div className="a3-stack">
      {where && <p className="a3-text-xs">{where}</p>}
      <div className="a3-code-block">
        <pre className="a3-code" aria-label={label}>
          {text}
        </pre>
        <button
          type="button"
          className="a3-code-copy"
          onClick={() => void copy()}
          aria-label={`Copy: ${label}`}
          title="Copy"
        >
          <Icon name={done ? 'check' : 'copy'} size="sm" />
          <span>{done ? 'Copied' : 'Copy'}</span>
        </button>
      </div>
    </div>
  )
}
