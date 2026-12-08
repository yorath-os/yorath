import type { ReactNode } from 'react'
import type { NamespaceInfo } from '../api'
import { Button } from '../ui/Controls'
import { Notice } from '../ui/Lists'

/** What every tab of the Namespace screen gets. */
export type TabProps = {
  owner: boolean
  current: NamespaceInfo
  /** A line for the result list above the tabs. */
  report: (message: string) => void
}

/** A question asked in place, before an action that cannot be taken back. */
export function Confirm({
  children,
  confirmLabel,
  danger = true,
  onConfirm,
  onCancel,
}: {
  children: ReactNode
  confirmLabel: string
  danger?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <div role="alertdialog" aria-label={confirmLabel}>
      <Notice
        tone="warn"
        actions={
          <>
            <Button size="sm" variant={danger ? 'danger' : 'primary'} onClick={onConfirm}>
              {confirmLabel}
            </Button>
            <Button size="sm" variant="secondary" onClick={onCancel}>
              Cancel
            </Button>
          </>
        }
      >
        {children}
      </Notice>
    </div>
  )
}
