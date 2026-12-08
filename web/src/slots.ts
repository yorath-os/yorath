import type { AgentInfo, AgentSlot } from './api'

// Slots of a revision and their bindings in the chosen Namespace, as the screens show them (decision 48).

const CLASSES = ['public', 'internal', 'confidential', 'restricted']

// The class ceiling of a run: the highest max_class of the data and model slots (internal by default)
export function ceilingOf(requires: Record<string, AgentSlot>): string {
  const ranked = Object.values(requires)
    .filter((s) => s.kind === 'data' || (s.kind === 'model' && s.max_class))
    .map((s) => CLASSES.indexOf(s.max_class ?? 'internal'))
  return CLASSES[ranked.length ? Math.max(...ranked) : 1]
}

// What the agent reaches in the chosen Namespace: each slot with its bound resources
export function boundSlots(agent: AgentInfo): { slot: string; value: string; hint: string }[] {
  const requires = agent.deployment?.requires ?? agent.revision?.card.requires ?? {}
  return Object.entries(requires).map(([slot, s]) => ({
    slot,
    value: agent.deployment?.bindings[slot]?.join(', ') || 'not bound',
    hint: slotHint(s),
  }))
}

export const slotHint = (s: AgentSlot) =>
  [s.kind, s.operations.join(', '), s.max_class ? `ceiling ${s.max_class}` : '', s.optional ? 'optional' : '']
    .filter(Boolean)
    .join(' · ')
