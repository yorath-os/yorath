export type Check = { ok: boolean; detail: string }
export type Health = { status: 'ok' | 'degraded'; checks: Record<string, Check> }
export type Version = {
  distribution: { name: string; version: string; schema_version: string }
  core: string
  build: string
  schema_head: string | null
  schema_matches_manifest: boolean
  images: Record<string, string>
  runtimes: Record<string, string | null>
  models: Record<string, string>
  plugins: string[]
}

// Namespace of the requests (decision 47): header X-Yorath-Namespace, `default` when none is chosen.
// The choice is a per-browser convenience: the core checks membership on every request.
export const NAMESPACE_HEADER = 'X-Yorath-Namespace'
const NAMESPACE_KEY = 'yorath.namespace'
let currentNamespace = (() => {
  try {
    return window.localStorage.getItem(NAMESPACE_KEY) || 'default'
  } catch {
    return 'default'
  }
})()
export const namespaceOf = () => currentNamespace
export function setNamespace(name: string) {
  currentNamespace = name
  try {
    window.localStorage.setItem(NAMESPACE_KEY, name)
  } catch {
    // private window: the choice lives until the page is reloaded
  }
}
function apiFetch(url: string, init: RequestInit = {}) {
  const headers = {
    ...(init.headers as Record<string, string> | undefined),
    [NAMESPACE_HEADER]: currentNamespace,
  }
  return fetch(url, { ...init, headers })
}

async function get<T>(path: string): Promise<{ status: number; body: T }> {
  const r = await apiFetch(`/api${path}`)
  return { status: r.status, body: (await r.json()) as T }
}

export const fetchHealth = () => get<Health>('/health')
export const fetchVersion = () => get<Version>('/version')

// Agents outside Yorath (decision 36): the yorath scan report from the host, owner only
export type ForeignAgent = {
  agent: string
  where: 'host' | 'container'
  pid?: number
  user?: string
  root?: boolean
  container?: string
  image?: string
}
export type HostReport = {
  available: boolean
  stale: boolean
  checked_at: string | null
  agents: ForeignAgent[]
  traces: { agent: string; path: string; owner: string }[]
  containers: { name: string; image: string; project: string }[]
  egress: EgressState | null
}
export const fetchHostReport = () => get<HostReport>('/setup/host-report')

// Node network (change node-egress): mode, rules, proxy, alert
export type EgressState = {
  mode: 'on' | 'off' | 'unset'
  table: boolean
  intact: boolean
  proxy: boolean
  service: string | null
  alarm: string | null
  enforced: boolean
}
export type EgressFlow = {
  node: string
  source: string
  domain: string
  requests: number
  blocked: number
  bytes: number
  last_at: string
}
export const fetchEgress = (hours = 24) => get<EgressFlow[]>(`/journal/egress?hours=${hours}`)

export type Me = {
  id: string
  login: string
  display_name: string
  role: string
  department: string | null
  is_active: boolean
}

async function post<T>(path: string, body?: unknown): Promise<{ status: number; body: T | null }> {
  const r = await apiFetch(`/api${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await r.text()
  return { status: r.status, body: text ? (JSON.parse(text) as T) : null }
}

async function put<T>(path: string, body: unknown): Promise<{ status: number; body: T | null }> {
  const r = await apiFetch(`/api${path}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const text = await r.text()
  return { status: r.status, body: text ? (JSON.parse(text) as T) : null }
}

export type MeResponse = (Me & { authenticated: true }) | { authenticated: false; setup_required: boolean }
export const fetchMe = () => get<MeResponse>('/auth/me')
export const login = (login: string, password: string) => post<Me>('/auth/login', { login, password })
export const setup = (login: string, password: string, display_name: string) =>
  post<Me>('/auth/setup', { login, password, display_name })
export const logout = () => post<null>('/auth/logout')

export type SetupStatus = {
  setup_completed: boolean
  models: { chat: string | null; embeddings: string | null; external: string | null }
  resources: {
    name: string
    model_id: string
    provider: string
    classes: string[]
    context_length?: number
    input_price_per_mtok: string | null
    output_price_per_mtok: string | null
  }[]
  openrouter_configured: boolean
  web_search_configured: boolean
  secrets_available: boolean
}
export type Hardware = {
  hardware: {
    vcpu: number
    ram_gb: number
    disk_free_gb: number
    gpu_name: string | null
    vram_gb: number | null
    gpu_count?: number
  }
  tier: { tier: string; model: string | null; expected_answer_seconds: number | null; note: string | null }
  local_mode: boolean
  recommended_model: string
  embeddings_model: string
  expected_answer_seconds: number | null
  minimum: { vcpu: number; ram_gb: number }
  external_model: string
}
export type ModelBudget = {
  model: string
  rss_gb: number | null
  vram_gb: number | null
  estimated: boolean
  basis: string
  limit_gb: number
  fits: boolean | null
}
export type CatalogModel = {
  name: string
  memory_gb: number | null
  estimated: boolean
  fits: boolean | null
  recommended: boolean
  installed: boolean
  current: boolean
  measured: string
}
export type ModelsInfo = {
  recommended: { chat: string; embeddings: string }
  window?: number
  catalog?: CatalogModel[]
  local_mode: boolean
  installed: string[]
  registered: { name: string; model_id: string; provider: string }[]
  budgets: Record<string, ModelBudget>
}
export type PullEvent = {
  status?: string
  total?: number
  completed?: number
  error?: string
  name?: string
  warning?: string
}

// 409 from a pull: by estimate the model won't fit — retry with force
export class PullRefused extends Error {
  readonly status: number
  constructor(status: number) {
    super(status === 409 ? 'does_not_fit' : `pull: HTTP ${status}`)
    this.status = status
  }
}

export const setupWithCode = (login: string, password: string, display_name: string, code: string | null) =>
  post<Me>('/auth/setup', { login, password, display_name, code })
export const fetchSetupStatus = () => get<SetupStatus>('/setup/status')
export const fetchHardware = () => get<Hardware>('/setup/hardware')
export const fetchModels = () => get<ModelsInfo>('/setup/models')
export type ProviderKeys = { openrouter: boolean; openrouter_model: string | null; tavily: boolean }
export const fetchProviderKeys = () => get<ProviderKeys>('/setup/provider-keys')

export const setOpenRouter = (api_key: string, consent: boolean) =>
  apiFetch('/api/setup/openrouter', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key, consent }),
  }).then(async (r) => ({
    status: r.status,
    body: (await r.json()) as {
      model?: { model_id: string }
      leaves_server?: string
      warnings?: string[]
      detail?: unknown
    },
  }))
export const setOpenRouterModel = (model_id: string) =>
  put<{ model_id?: string; warnings?: string[]; detail?: unknown }>('/setup/openrouter/model', { model_id })
export const setTavily = (api_key: string, consent: boolean) =>
  apiFetch('/api/setup/tavily', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key, consent }),
  }).then(async (r) => ({
    status: r.status,
    body: (await r.json()) as { leaves_server?: string; warning?: string | null; detail?: unknown },
  }))
export const completeSetup = () => post<{ setup_completed: boolean }>('/setup/complete')

// Model pull progress stream: NDJSON from core (it proxies Ollama /api/pull).
export async function pullModel(
  model: string,
  role: 'chat' | 'embeddings',
  onEvent: (e: PullEvent) => void,
  force = false,
) {
  const r = await apiFetch('/api/setup/models/pull', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, role, force }),
  })
  if (!r.ok || !r.body) throw new PullRefused(r.status)
  const reader = r.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) if (line.trim()) onEvent(JSON.parse(line) as PullEvent)
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer) as PullEvent)
}

export type Asset = {
  id: string
  name: string
  kind: string
  description: string | null
  data_class: string
  access_rules: { roles?: string[]; departments?: string[] }
  enabled: boolean
  documents: number
  records: number
}
export type Doc = {
  id: string
  asset_id: string
  filename: string
  size_bytes: number
  data_class: string
  status: 'uploaded' | 'parsed' | 'indexing' | 'indexed' | 'failed'
  error: string | null
  pages: number | null
  created_at: string
}

export const fetchAssets = () => get<Asset[]>('/data/assets')
export const createAsset = (body: {
  name: string
  data_class: string
  kind: string
  access_rules: { roles: string[]; departments: string[] }
}) => post<Asset>('/data/assets', body)
export const fetchDocuments = (assetId?: string) =>
  get<Doc[]>(`/data/documents${assetId ? `?asset_id=${assetId}` : ''}`)
export const deleteDocument = (id: string) => apiFetch(`/api/data/documents/${id}`, { method: 'DELETE' })
export async function uploadDocument(assetId: string, file: File, dataClass: string | null) {
  const form = new FormData()
  form.append('file', file)
  if (dataClass) form.append('data_class', dataClass)
  const r = await apiFetch(`/api/data/assets/${assetId}/documents`, { method: 'POST', body: form })
  return { status: r.status, body: (await r.json()) as Doc | { detail: { code?: string; message?: string } } }
}

export type DemoUser = { login: string; password: string; display_name: string; title: string }
export const enableDemoHr = () => post<{ users: DemoUser[]; rows: number }>('/data/demo-hr', {})

export async function uploadRecords(assetId: string, file: File) {
  const form = new FormData()
  form.append('file', file)
  const r = await apiFetch(`/api/data/assets/${assetId}/records`, { method: 'POST', body: form })
  return { status: r.status, body: (await r.json()) as { rows: number } | { detail: { message?: string } } }
}

export type ChatModel = {
  name: string
  model_id: string
  provider: string
  data_classes: string[]
  default: boolean
  input_price_per_mtok: string | null
  output_price_per_mtok: string | null
  leaves_server: string | null
}
export type ChatAgent = { id: string; name: string; description: string | null; default: boolean }
export const fetchChatAgents = () => get<ChatAgent[]>('/chat/agents')
export const fetchChatModels = (agent: string) =>
  get<ChatModel[]>(`/chat/models?agent=${encodeURIComponent(agent)}`)

export type Conversation = {
  id: string
  agent_id: string
  title: string
  created_at: string
  updated_at: string
  answering?: boolean // the answer is running in core; the screen subscribes via /stream
}
export type Citation = {
  n: number
  document_id: string
  filename: string
  heading_path: string
  asset: string
  data_class: string
  url?: string | null
}
export type ChatMessage = {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  execution_id: string | null
  citations: Citation[]
  created_at: string
}
export type ToolStep = {
  name: string
  status: 'started' | 'done' | 'denied' | 'error'
  data_class?: string | null
  hits?: number | null
  message?: string | null
  arguments?: Record<string, unknown>
}
export type ChatEvent =
  | { event: 'started'; data: { execution_id: string; started_at: string } }
  | { event: 'tool'; data: ToolStep }
  | { event: 'citations'; data: { citations: Citation[]; denied: string[] } }
  | { event: 'queued'; data: { ahead: number } }
  | { event: 'token'; data: { text: string } }
  | { event: 'error'; data: { code: string; message: string } }
  | { event: 'done'; data: { execution_id: string; status: string; text: string } }

export const fetchConversations = () => get<Conversation[]>('/chat/conversations')
export const createConversation = (agent?: string) => post<Conversation>('/chat/conversations', { agent })
export const fetchMessages = (id: string) => get<ChatMessage[]>(`/chat/conversations/${id}/messages`)

// The answer is computed by core in the background: the stream is only a subscription; dropping it doesn't cancel the answer.
export class AnswerInProgress extends Error {}

async function readSse(r: Response, onEvent: (e: ChatEvent) => void) {
  if (!r.body) return
  const reader = r.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  const flush = (block: string) => {
    let event = ''
    let data = ''
    for (const line of block.split('\n')) {
      if (line.startsWith('event: ')) event = line.slice(7)
      else if (line.startsWith('data: ')) data += line.slice(6)
    }
    if (event && data) onEvent({ event, data: JSON.parse(data) } as ChatEvent)
  }
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const blocks = buffer.split('\n\n')
    buffer = blocks.pop() ?? ''
    blocks.forEach(flush)
  }
  if (buffer.trim()) flush(buffer)
}

// SSE over fetch (EventSource can't POST): started → tool* / citations* → token* → done | error.
export async function sendMessage(
  conversationId: string,
  content: string,
  onEvent: (e: ChatEvent) => void,
  model?: string,
  signal?: AbortSignal,
) {
  const r = await apiFetch(`/api/chat/conversations/${conversationId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content, model }),
    signal,
  })
  if (r.status === 409) throw new AnswerInProgress('answer_in_progress')
  if (!r.ok || !r.body) throw new Error(`chat: HTTP ${r.status}`)
  await readSse(r, onEvent)
}

// Subscribe to an answer in progress: events from the start of the answer; no answer — 204 and nothing.
export async function streamAnswer(
  conversationId: string,
  onEvent: (e: ChatEvent) => void,
  signal?: AbortSignal,
) {
  const r = await apiFetch(`/api/chat/conversations/${conversationId}/stream`, { signal })
  if (r.status === 204) return
  if (!r.ok) throw new Error(`chat: HTTP ${r.status}`)
  await readSse(r, onEvent)
}

export const cancelAnswer = (conversationId: string) =>
  post<{ status: string }>(`/chat/conversations/${conversationId}/cancel`, {})

export type PrincipalRef = { id: string; display_name: string; kind: 'user' | 'service' }
// A slot of the revision: what the agent needs, not which resource (decision 48)
export type AgentSlot = {
  kind: 'data' | 'model' | 'agent' | 'tool' | 'channel'
  operations: string[]
  max_class: string | null
  optional: boolean
}
export type CheckProblem = { slot: string; code: string; detail: string; operation?: string }
// The agent's Deployment in the chosen Namespace: its revision, slot bindings and check problems
export type DeploymentInfo = {
  id: string
  namespace: string
  agent: string
  status: 'draft' | 'active' | 'degraded' | 'disabled'
  revision_policy: 'latest' | 'pinned'
  revision_no: number
  latest_revision_no: number
  requires: Record<string, AgentSlot>
  bindings: Record<string, string[]> // slot → names (a source the Namespace can't see: its id)
  problems: CheckProblem[]
  customized: boolean
  runtime?: string
  // an external runtime (dify, external, decision 50): the class ceiling in force and its runs
  external?: DeploymentExternal | null
}
export type DeploymentExternal = {
  data_class: string // the ceiling in force
  chosen: string | null // what the admin chose; null: the runtime ceiling
  runtime_ceiling: string // set by the owner
  runs: number
  uncorrelated: number // runs that came without X-Yorath-Run
}
// A Deployment key (decision 50): the value only in the answer to issuing it
export type DeploymentKeyInfo = {
  id: string
  prefix: string
  created_at: string
  expires_at: string | null
  revoked_at: string | null
  last_used_at: string | null
  last_used_from: string | null
  live: boolean
}
export const fetchDeploymentKeys = (deploymentId: string) =>
  get<DeploymentKeyInfo[]>(`/deployments/${deploymentId}/keys`)
export const createDeploymentKey = (deploymentId: string, expiresAt: string | null) =>
  post<DeploymentKeyInfo & { key: string }>(`/deployments/${deploymentId}/keys`, {
    expires_at: expiresAt,
  })
export const revokeDeploymentKey = (deploymentId: string, keyId: string) =>
  apiFetch(`/api/deployments/${deploymentId}/keys/${keyId}`, { method: 'DELETE' }).then((r) => r.status)
export type AgentInfo = {
  id: string
  name: string
  display_name: string
  description: string | null
  hosting: string
  mode: 'delegated' | 'autonomous'
  enabled: boolean
  builtin?: boolean
  runtime: string
  control_level: 'tool' | 'sandbox' | 'gateway'
  owner: PrincipalRef | null
  service_account: PrincipalRef | null
  revision: {
    id: string
    revision_no: number
    path: string
    content_sha256: string
    created_at: string
    card: { requires: Record<string, AgentSlot>; triggers: string[] }
  } | null
  executions: { total: number; by_status: Record<string, number>; last_at: string | null }
  cost_usd: string
  deployment?: DeploymentInfo | null // in the chosen Namespace; none: not deployed there
}
export type ExecutionInfo = {
  id: string
  status: string
  trigger: string
  created_at: string
  finished_at: string | null
  initiated_by: PrincipalRef | null
  effective_principal: PrincipalRef | null
  revision_no: number
  model: string | null
  usage: { input_tokens?: number; output_tokens?: number } | null
  cost_usd: string | null
  cost_estimated: boolean
  max_data_class_seen: string | null
  parent_execution_id: string | null
  outcome: { kind: string; status: string; ref: string | null; useful: boolean | null } | null
}

export const fetchAgents = () => get<AgentInfo[]>('/agents')

export type AgentSource = { name: string; path: string; builtin: boolean; text: string; instructions: string }
export const fetchAgentSource = (name: string) => get<AgentSource>(`/agents/${name}/source`)

export type AgentOptions = {
  tools: { name: string; description: string }[]
  // sources of the Namespace and the ones granted to it (by id: a name repeats across Namespaces)
  assets: {
    id: string
    name: string
    data_class: string
    kind: string
    namespace: string
    granted: boolean
  }[]
  models: { name: string; model_id: string; external: boolean }[]
  // callable operations of the tool catalog (a tool slot) and Connections of the Namespace
  operations: { ref: string; provider: string; name: string; effect: Effect; requires_connection: boolean }[]
  connections: {
    id: string
    name: string
    provider: string
    allowed_operations: string[]
    enabled: boolean
  }[]
}
export const fetchAgentOptions = () => get<AgentOptions>('/agents/options')

export type AgentForm = {
  description: string
  instructions: string
  data: string[] // source ids
  tools: string[]
  models: string[]
  api?: boolean // api trigger: a call with an API key narrowed to the agent
}
export const createAgent = (form: AgentForm & { name: string }) => post<AgentInfo>('/agents', form)
export const updateAgent = (name: string, form: AgentForm) => put<AgentInfo>(`/agents/${name}`, form)
export const setAgentEnabled = (name: string, enabled: boolean) =>
  apiFetch(`/api/agents/${encodeURIComponent(name)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  }).then(async (r) => ({
    status: r.status,
    // a refusal carries {detail: {code, message}}: the reason must reach the screen
    body: r.ok ? null : ((await r.json().catch(() => null)) as ConnectedError | null),
  }))

// Deployments of the chosen Namespace (decision 48): slot → resource names; a granted source by id
async function deploymentCall(method: string, path: string, body?: unknown) {
  const r = await apiFetch(`/api/deployments${path}`, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const json = await r.json().catch(() => null)
  return { status: r.status, body: json as DeploymentInfo | ConnectedError | null }
}
export const createDeployment = (agent: string, bindings: Record<string, string[]>) =>
  deploymentCall('POST', '', { agent, bindings })
export const setDeploymentBindings = (id: string, bindings: Record<string, string[]>) =>
  deploymentCall('PUT', `/${id}/bindings`, { bindings })
export const activateDeployment = (id: string) => deploymentCall('POST', `/${id}/activate`)
export const disableDeployment = (id: string) => deploymentCall('POST', `/${id}/disable`)
export const checkDeployment = (id: string) =>
  apiFetch(`/api/deployments/${id}/check`, { method: 'POST' }).then(async (r) => ({
    status: r.status,
    body: (await r.json().catch(() => null)) as { problems: CheckProblem[] } | null,
  }))
export const fetchAgentExecutions = (name: string, limit = 20) =>
  get<ExecutionInfo[]>(`/agents/${encodeURIComponent(name)}/executions?limit=${limit}`)

export type JournalEvent = {
  id: string
  occurred_at: string
  event_type: string
  namespace: string
  execution_id: string | null
  parent_execution_id: string | null
  actor: string | null
  effective_principal: string | null
  agent: string | null
  revision_no: number | null
  runtime: string | null
  model: string | null
  tool: string | null
  data_asset: string | null
  data_class: string | null
  decision: string | null
  reason: string | null
  cost_usd: string | null
  control_level: string | null
  details: Record<string, unknown>
}
export type ChainItem = {
  id: string
  parent_execution_id: string | null
  agent: string
  revision_no: number
  status: string
  trigger: string
  created_at: string
  finished_at: string | null
  actor: string | null
  effective_principal: string | null
  model: string | null
  max_data_class_seen: string | null
  api_key?: string | null // "name (prefix…)" of the key the /v1 call came with
}
export type TraceSpan = {
  span_id: string
  parent_span_id: string | null
  execution_id: string
  name: string
  kind: string
  model: string | null
  status: string
  started_at: string
  ended_at: string | null
  attributes: Record<string, unknown>
}
// One call of a run of an external workflow (decision 50): a tool through a slot, a model, a refusal
export type RunStep = {
  at: string
  kind: 'tool' | 'llm' | 'denied'
  slot: string | null
  operation: string | null
  connection: string | null
  model: string | null
  decision: 'permit' | 'deny'
  reason: string | null
  code: string | null
  data_class: string | null
  sources: string[]
  documents: string[]
  result_ids: Record<string, string | number>
  withheld: number | null
  replayed: boolean
  result_state: 'done' | 'unknown' | null
  source_address: string | null
}
export type ExternalRun = {
  run: string | null
  deployment_id: string | null
  deployment_key: string | null
  service_account: string | null
  claimed: Record<string, string> | null
  claimed_note: string
  source_address: string | null
  previous_execution_id: string | null
  steps: RunStep[]
}
export type ExecutionDetail = {
  chain: ChainItem[]
  events: JournalEvent[]
  spans: TraceSpan[]
  run?: ExternalRun | null
}
export type JournalFilters = {
  agent?: string
  user?: string
  decision?: string
  before?: string
  namespace?: string // the owner's filter; an admin always sees the chosen Namespace
  limit: number
}

export function fetchJournal(filters: JournalFilters) {
  const query = new URLSearchParams()
  for (const key of ['agent', 'user', 'decision', 'before', 'namespace', 'limit'] as const) {
    const value = filters[key]
    if (value) query.set(key, String(value))
  }
  return get<JournalEvent[]>(`/journal/events?${query.toString()}`)
}
export const fetchExecutionDetail = (id: string) => get<ExecutionDetail>(`/journal/executions/${id}`)
export type UserInfo = {
  id: string
  login: string
  display_name: string
  role: string
  department: string | null
  is_active: boolean
}
export const fetchUsers = () => get<UserInfo[]>('/users')
export const createUser = (body: {
  login: string
  password: string
  display_name: string
  role: string
  department: string | null
  attributes: Record<string, string>
}) => post<UserInfo>('/users', body)
export const setUserActive = (id: string, is_active: boolean) =>
  apiFetch(`/api/users/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ is_active }),
  }).then((r) => ({ status: r.status }))

export type PolicyInfo = {
  name: string
  cedar: string
  enabled: boolean
  description: string | null
  updated_at: string | null
}
export const fetchPolicies = () => get<PolicyInfo[]>('/policies')

export type Task = {
  id: string
  agent: string
  agent_display_name: string
  revision_no: number
  status: string
  trigger: string
  started_by: string | null
  created_at: string
  finished_at: string | null
  model: string | null
  error: string | null
  parent_execution_id: string | null
}
export type TaskGroup = 'all' | 'running' | 'queued' | 'failed'
export type TaskList = { counts: Record<TaskGroup, number>; tasks: Task[] }
export type TaskQuery = { status?: TaskGroup; agent?: string; trigger?: string }

export function fetchTasks(filters: TaskQuery) {
  const query = new URLSearchParams()
  for (const key of ['status', 'agent', 'trigger'] as const) {
    const value = filters[key]
    if (value && value !== 'all') query.set(key, value)
  }
  const text = query.toString()
  return get<TaskList>(`/tasks${text ? `?${text}` : ''}`)
}

export type DeskSummary = {
  running: number
  queued: number
  errors_hour: number
  cost_usd_24h: string
  tasks: Task[]
  more_tasks: number
  nodes: { name: string; cpu_count: number; ram_gb: number; gpu: string | null; vram_gb: number | null }[]
  agent_errors: { agent: string; total: number; by_status: Record<string, number> }[]
  policies: { allowed: number; denied: number; reasons: { reason: string; count: number }[] }
  error_log: { id: string; at: string; status: string; agent: string; message: string | null }[]
  default_warning?: DefaultWarning | null
}
// An automatic switch of the default model (change field-fixes-0-7)
export type DefaultWarning = {
  switched_from: string
  switched_to: string | null // null: no model was up, the default stayed
  node: string | null
  at: string
  node_back: boolean
  can_return: boolean
  short_window: string[]
  model_unavailable: string[]
}
export const dismissDefaultWarning = () =>
  apiFetch('/api/cluster/models/default/dismiss', { method: 'POST' }).then((r) => ({ status: r.status }))
export const fetchDeskSummary = () => get<DeskSummary>('/desk/summary')

// Model endpoint API keys (change model-endpoint): the value arrives once — in the create response
export type ApiKey = {
  id: string
  name: string
  prefix: string
  user_id: string
  login: string
  created_at: string
  last_used_at: string | null
  revoked_at: string | null
  agent: string | null // key narrowed to an agent: calls only agent/<name>
  models?: string[] | null // null: every chat model; else these names (local/* — every local one)
  namespace_id: string // the key's calls run in this Namespace
}
export type ApiKeyCreated = ApiKey & { key: string }
export type KeyModel = { name: string; context_length: number; external: boolean }
export const fetchApiKeys = () => get<ApiKey[]>('/api-keys')
export const fetchKeyModels = () => get<KeyModel[]>('/api-keys/models')
export const createApiKey = (name: string, agent: string | null = null, models: string[] | null = null) =>
  post<ApiKeyCreated>('/api-keys', { name, ...(agent ? { agent } : {}), ...(models ? { models } : {}) })
export const setKeyModels = (id: string, models: string[] | null) =>
  apiFetch(`/api/api-keys/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ models }),
  }).then(async (r) => ({ status: r.status, body: (await r.json()) as ApiKey }))
export const fetchApiAgents = () => get<string[]>('/api-keys/agents')
export const revokeApiKey = (id: string) => apiFetch(`/api/api-keys/${id}`, { method: 'DELETE' })

// Connected agents (change connected-agents): manifest catalog, connection, version, bot, internet
export type ConnectedAgent = {
  name: string
  description: string | null
  license: string
  homepage: string
  tested_version: string
  min_context: number
  connected: boolean
  enabled: boolean
  version: string | null
  untested: boolean
  network_enabled: boolean
  telegram: boolean
  telegram_users: string[]
  /** the bot as the agent's node sees it (change telegram-check); null until the first check */
  telegram_check?: TelegramCheck | null
  status: 'starting' | 'restarting' | 'running' | 'stopped' | 'failed' | 'lost' | null
  node: string | null
  node_id?: string | null
  deployed?: boolean // connected before and not removed: enabling it again needs no form
  status_detail: string | null
  running_version: string | null
  running_digest: string | null
  reported_at: string | null
}
export type TelegramCheck = {
  state: 'ok' | 'unreachable' | 'rejected' | 'internet_off'
  bot?: string | null
  detail?: string | null
  checked_at: string
}
export type ConnectedError = { detail?: { code?: string; message?: string } | string }
export type ConnectIn = {
  version?: string | null
  node?: string | null
  telegram_token?: string | null
  telegram_users?: string[]
}

const enc = encodeURIComponent
export const fetchConnected = () => get<ConnectedAgent[]>('/agents/connected')
export const connectAgent = (name: string, body: ConnectIn) =>
  post<ConnectedAgent & ConnectedError>(`/agents/connected/${enc(name)}`, body)
export const disconnectAgent = async (name: string, purge = false) => {
  const r = await apiFetch(`/api/agents/connected/${enc(name)}${purge ? '?purge=true' : ''}`, {
    method: 'DELETE',
  })
  const text = await r.text()
  return { status: r.status, body: text ? (JSON.parse(text) as ConnectedAgent & ConnectedError) : null }
}
export const setAgentNetwork = (name: string, enabled: boolean) =>
  put<ConnectedAgent & ConnectedError>(`/agents/connected/${enc(name)}/network`, { enabled })
export const setAgentChannel = (name: string, telegram_token: string | null, telegram_users: string[]) =>
  put<ConnectedAgent & ConnectedError>(`/agents/connected/${enc(name)}/channel`, {
    telegram_token,
    telegram_users,
  })
export const checkAgentTelegram = (name: string) =>
  post<ConnectedAgent & ConnectedError>(`/agents/connected/${enc(name)}/telegram/check`, {})
export const restartAgent = (name: string) =>
  post<ConnectedAgent & ConnectedError>(`/agents/connected/${enc(name)}/restart`, {})
export const setAgentVersion = (name: string, version: string | null) =>
  put<ConnectedAgent & ConnectedError>(`/agents/connected/${enc(name)}/version`, { version })

/** Core's denial text: message with a hint, or the code. */
export function connectedError(status: number, body: ConnectedError | null): string {
  const d = body?.detail
  if (d && typeof d === 'object') return d.message ?? d.code ?? `HTTP ${status}`
  return typeof d === 'string' ? d : `HTTP ${status}`
}

// Cluster (change cluster-nodes): nodes, join token, approve and revoke
export type ClusterNode = {
  id: string
  name: string
  role: 'main' | 'worker'
  status: 'active' | 'pending' | 'lost' | 'revoked'
  overlay_ip: string | null
  cpu_count: number
  ram_gb: number
  gpu: string | null
  gpu_count: number
  has_model: boolean
  last_seen_at: string | null
  units: number
  vram_gb?: number | null
  allowed_data_classes?: string[]
}
// Agents outside Yorath on every node (change outside-agents-cluster)
export type OutsideAgent = {
  agent: string
  where: string
  root?: boolean
  container?: string
  image?: string
}
export type OutsideNode = {
  node: string
  main: boolean
  node_status: string
  checked_at: string | null
  agents: OutsideAgent[]
  traces: { agent: string; path: string }[]
  truncated?: boolean // the scan found more than a report carries
  model_url: string | null // a worker node: the model through the cluster tunnel
  // agents connected with the key Connect issued ("<agent>-<node>"); a revoked key is not here
  keys?: Record<string, { name: string; last_used_at: string | null }>
}
export const fetchOutsideAgents = () => get<{ nodes: OutsideNode[] }>('/cluster/outside-agents')
export type JoinToken = { token: string; expires_at: string; command: string }
export const fetchNodes = () => get<ClusterNode[]>('/cluster/nodes')
export const createJoinToken = () => post<JoinToken & ConnectedError>('/cluster/tokens')
export const nodeAction = (id: string, action: 'approve' | 'revoke') =>
  post<ClusterNode & ConnectedError>(`/cluster/nodes/by-id/${encodeURIComponent(id)}/${action}`)

// Model catalog and placements (change model-placements, decision 44): a model on a model server
export type Placement = {
  node: string
  server: string
  status: 'pulling' | 'ready' | 'failed'
  detail: string | null
  progress: number
  node_status: ClusterNode['status']
}
export type PlacedModel = {
  queued?: number // requests waiting for a free model server
  name: string
  model_id: string
  context_length: number
  classes: string[]
  default: boolean
  placements: Placement[]
}
export type ServerModel = {
  name: string
  memory_gb: number | null // video memory on a GPU, RAM without one
  estimated: boolean
  fits: boolean | null
  measured: string
}
export type ModelServer = {
  main?: boolean
  window?: number | null // context window a model gets on this server
  recommended?: string | null // the model the hardware table picks for this server
  catalog?: ServerModel[]
  in_flight?: number // requests running on the server right now
  node: string
  node_id?: string
  server: string
  gpus: number[]
  gpu: string | null
  vram_gb: number | null
  slots: number
  model: string | null
  status: Placement['status'] | null
  node_status: ClusterNode['status']
}
export type Placements = { models: PlacedModel[]; servers: ModelServer[] }
export type PlaceEvent = PullEvent & { servers?: string[]; node?: string; default?: boolean; code?: string }
export const fetchPlacements = (includeRevoked = false) =>
  get<Placements>(`/cluster/models${includeRevoked ? '?include_revoked=true' : ''}`)
export const removePlacement = (model: string, node: string, gpu: number | null, force = false) =>
  post<{ removed: string[] } & ConnectedError>('/cluster/models/remove', { model, node, gpu, force })
export const setDefaultModel = (model: string) =>
  post<{ name: string; model_id: string } & ConnectedError>('/cluster/models/default', { model })

// A refusal (busy server, data class of the node, memory) is an HTTP error with the reason; the pull
// progress is the same NDJSON stream as in pullModel.
export async function placeModel(
  body: {
    model: string
    node: string
    gpu: number | null
    replace: boolean
    force: boolean
    move?: boolean
  },
  onEvent: (e: PlaceEvent) => void,
): Promise<{ code: string; message: string } | null> {
  const r = await apiFetch('/api/cluster/models/place', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!r.ok || !r.body) {
    const detail = (
      (await r.json().catch(() => null)) as { detail?: { code?: string; message?: string } } | null
    )?.detail
    return { code: detail?.code ?? `http_${r.status}`, message: detail?.message ?? `HTTP ${r.status}` }
  }
  const reader = r.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() ?? ''
    for (const line of lines) if (line.trim()) onEvent(JSON.parse(line) as PlaceEvent)
  }
  if (buffer.trim()) onEvent(JSON.parse(buffer) as PlaceEvent)
  return null
}

// Namespaces (decision 47): the owner creates them; an admin manages members and grants
export type NamespaceRole = 'admin' | 'editor' | 'approver' | 'operator'
export const NAMESPACE_ROLES: NamespaceRole[] = ['admin', 'editor', 'approver', 'operator']
export type NamespaceInfo = {
  id: string
  name: string
  enabled: boolean
  roles: NamespaceRole[]
  created_at: string
}
export type MemberInfo = { user_id: string; login: string; display_name: string; roles: NamespaceRole[] }
export type GrantInfo = {
  id: string
  resource_kind: 'data_asset' | 'model_resource'
  resource_id: string
  resource_name: string
  from_namespace: string | null
  to_namespace: string
  operations: string[]
  granted_by: string | null
  created_at: string
  revoked_at: string | null
}
export const GRANT_OPERATIONS: Record<GrantInfo['resource_kind'], string[]> = {
  data_asset: ['search', 'read', 'query'],
  model_resource: ['invoke'],
}
type Problem = { detail?: { code?: string; message?: string } | string }
export const fetchNamespaces = () => get<NamespaceInfo[]>('/namespaces')
export const createNamespace = (name: string) => post<NamespaceInfo & Problem>('/namespaces', { name })
export const fetchMembers = (namespace: string) => get<MemberInfo[]>(`/namespaces/${enc(namespace)}/members`)
export const setMember = (namespace: string, login: string, roles: NamespaceRole[]) =>
  put<MemberInfo & Problem>(`/namespaces/${enc(namespace)}/members/${enc(login)}`, { roles })
export const removeMember = (namespace: string, login: string) =>
  apiFetch(`/api/namespaces/${enc(namespace)}/members/${enc(login)}`, { method: 'DELETE' }).then((r) => ({
    status: r.status,
  }))
export const fetchGrants = () => get<GrantInfo[]>('/grants')
export const createGrant = (body: {
  resource_kind: GrantInfo['resource_kind']
  resource_id: string
  to_namespace: string
  operations: string[]
}) => post<GrantInfo & Problem>('/grants', body)
export const revokeGrant = (id: string) =>
  apiFetch(`/api/grants/${id}`, { method: 'DELETE' }).then((r) => ({ status: r.status }))

// Tool catalog (decision 49): MCP servers and their operations. The owner registers, confirms and
// disables; an admin of the chosen Namespace reads the built-in and the confirmed operations.
export type Effect = 'read' | 'write' | 'send'
export const EFFECTS: Effect[] = ['read', 'write', 'send']
export type OperationInfo = {
  id: string
  ref: string
  provider: string
  name: string
  description: string
  input_schema: Record<string, unknown>
  output_schema: Record<string, unknown> | null
  effect: Effect
  suggested_effect: Effect
  contract_version: string
  confirmed_version: string | null
  state: 'pending' | 'confirmed' | 'contract_changed' | 'removed'
  enabled: boolean
  offered: boolean
  requires_connection: boolean
  callable: boolean
}
export type ProviderInfo = {
  id: string
  name: string
  kind: 'builtin' | 'external'
  url: string | null
  server_name: string | null
  server_version: string | null
  requires_connection: boolean
  config_schema: Record<string, unknown> | null
  enabled: boolean
  refreshed_at: string | null
  refresh_error: string | null
  operations: OperationInfo[]
}
export type RefreshInfo = {
  added: string[]
  updated: string[]
  changed: string[]
  removed: string[]
  provider: ProviderInfo
}
export const fetchCatalog = () => get<ProviderInfo[]>('/tools')
export const registerProvider = (body: { name: string; url: string; requires_connection: boolean }) =>
  post<ProviderInfo>('/tools/providers', body)
export const refreshProvider = (id: string) => post<RefreshInfo>(`/tools/providers/${id}/refresh`)
export const setProviderEnabled = (id: string, enabled: boolean) =>
  put<ProviderInfo>(`/tools/providers/${id}/enabled`, { enabled })
export const confirmOperation = (id: string, effect: Effect) =>
  post<OperationInfo>(`/tools/operations/${id}/confirm`, { effect })
export const setOperationEnabled = (id: string, enabled: boolean) =>
  put<OperationInfo>(`/tools/operations/${id}/enabled`, { enabled })

// Connections of the chosen Namespace: settings and allowed operations; the secret is written, never read
export type ConnectionInfo = {
  id: string
  name: string
  namespace: string
  provider: string
  config: Record<string, unknown>
  secret_set: boolean
  allowed_operations: string[]
  enabled: boolean
  data_class: string // what its operations return, set by the admin (decision 50)
  created_at: string
}
export const fetchConnections = () => get<ConnectionInfo[]>('/connections')
export const createConnection = (body: {
  name: string
  provider: string
  config: Record<string, unknown>
  secret: string | null
  allowed_operations: string[]
  data_class: string
}) => post<ConnectionInfo>('/connections', body)
export const updateConnection = (
  id: string,
  body: { config?: Record<string, unknown>; secret?: string; allowed_operations?: string[] },
) =>
  apiFetch(`/api/connections/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then(async (r) => ({
    status: r.status,
    body: (await r.json().catch(() => null)) as ConnectionInfo | null,
  }))
export const setConnectionEnabled = (id: string, enabled: boolean) =>
  put<ConnectionInfo>(`/connections/${id}/enabled`, { enabled })

// The Namespace gateway (decision 51): mode, token, resources, templates and resource requests of
// the chosen Namespace, for its admin. A secret and the token are written here and never read back.
export type GatewayModeName = 'off' | 'enforce' | 'learn'
export const GATEWAY_MODES: GatewayModeName[] = ['off', 'enforce', 'learn']
export type GatewayStatus = {
  mode: GatewayModeName
  open: boolean // mode learn: unknown addresses pass
  state: string // off | pending | running | …, as the node last reported it
  token_set: boolean
  ca_ready: boolean
  network: string
  proxy: string
  reported_at: string | null
}
export type ResourceAccess = 'read' | 'write'
export type AuthScheme = 'none' | 'bearer' | 'basic' | 'header'
export const AUTH_SCHEMES: AuthScheme[] = ['none', 'bearer', 'basic', 'header']
export type ResourceGroup = 'external_service' | 'local_data' | 'local_model'
export const RESOURCE_GROUPS: ResourceGroup[] = ['external_service', 'local_data', 'local_model']
export type GatewayResource = {
  id: string
  name: string
  kind: ResourceGroup
  protocol: 'http' | 'imap' | 'pop3' | 'smtp'
  hosts: string[]
  upstream: string | null
  listen_port: number | null
  auth_scheme: AuthScheme
  auth_header: string | null
  auth_prefix: string | null
  secret_set: boolean
  access: ResourceAccess
  paths: string[]
  managed: boolean // made by the product: the resource yorath
  enabled: boolean
  template: string | null
  created_at: string
}
export type ResourceBody = {
  name: string
  kind: ResourceGroup
  hosts: string[]
  upstream: string | null
  auth_scheme: AuthScheme
  auth_header: string | null
  auth_prefix: string | null
  secret?: string // left out: the stored secret stays
  access: ResourceAccess
  paths: string[]
}
export type GatewayTemplate = {
  name: string
  title: string
  kind: string
  hosts: string[]
  access: ResourceAccess
}
export type RequestState = 'pending' | 'learned' | 'approved' | 'dismissed'
export const REQUEST_STATES: RequestState[] = ['pending', 'learned', 'approved', 'dismissed']
export type GatewayRequest = {
  id: string
  host: string
  port: number
  protocol: string
  state: RequestState
  hits: number
  first_seen: string
  last_seen: string
  resource: string | null
  template: string | null // a template of the catalog that would open the address
}
export type GatewayRefusal = {
  at: string
  method: string | null
  path: string | null
  reason: string | null
  trace_id: string | null
}
export type GatewayFlow = {
  resource: string | null
  host: string
  requests: number
  bytes: number
  last_at: string
}
export type Refusal = { detail?: { code?: string; message?: string } | string }
type Answer<T> = { status: number; body: (T & Refusal) | null }

async function send<T>(method: string, path: string, body?: unknown): Promise<Answer<T>> {
  const r = await apiFetch(`/api${path}`, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await r.text()
  let parsed: (T & Refusal) | null = null
  try {
    parsed = text ? (JSON.parse(text) as T & Refusal) : null
  } catch {
    parsed = null // a refusal of a proxy in front of the core is not JSON
  }
  return { status: r.status, body: parsed }
}

/** The reason of a refusal as the core worded it. */
export function refusalText(status: number, body: Refusal | null): string {
  const detail = body?.detail
  if (typeof detail === 'string') return detail
  return detail?.message ?? `HTTP ${status}`
}

export const fetchGatewayStatus = () => get<GatewayStatus>('/egress/status')
export const setGatewayMode = (mode: GatewayModeName) =>
  send<{ mode: GatewayModeName }>('PUT', '/egress/mode', { mode })
export const issueGatewayToken = () => send<{ token: string }>('POST', '/egress/token')
export const GATEWAY_CA_URL = '/api/egress/ca'
export async function fetchGatewayCa(): Promise<{ status: number; text: string }> {
  const r = await apiFetch(GATEWAY_CA_URL)
  return { status: r.status, text: await r.text() }
}
export const fetchGatewayResources = () => get<GatewayResource[]>('/egress/resources')
export const createGatewayResource = (body: ResourceBody) =>
  send<GatewayResource>('POST', '/egress/resources', body)
export const createGatewayResourceFromTemplate = (template: string) =>
  send<GatewayResource>('POST', '/egress/resources', { template })
export const updateGatewayResource = (name: string, body: Omit<ResourceBody, 'name'>) =>
  send<GatewayResource>('PATCH', `/egress/resources/${enc(name)}`, body)
export const setGatewayResourceEnabled = (name: string, enabled: boolean) =>
  send<GatewayResource>('PUT', `/egress/resources/${enc(name)}/enabled`, { enabled })
export const deleteGatewayResource = (name: string) => send<null>('DELETE', `/egress/resources/${enc(name)}`)
export const fetchGatewayTemplates = () => get<GatewayTemplate[]>('/egress/templates')
export const fetchGatewayRequests = () => get<GatewayRequest[]>('/egress/requests')
export const fetchGatewayRefusals = (id: string) => get<GatewayRefusal[]>(`/egress/requests/${id}/events`)
export const approveGatewayRequest = (id: string, body: Omit<ResourceBody, 'hosts'>) =>
  send<GatewayResource>('POST', `/egress/requests/${id}/approve`, body)
export const dismissGatewayRequest = (id: string) => send<null>('POST', `/egress/requests/${id}/dismiss`)
export const fetchGatewayFlows = () => get<GatewayFlow[]>('/egress/flows?hours=24')

// Models of the chosen Namespace: the granted ones; the owner also gets what is left to grant
export type NamespaceModel = {
  id: string
  name: string
  provider: string
  external: boolean
  data_classes: string[]
  context_length: number
  grant_id: string | null
}
export const fetchNamespaceModels = () => get<NamespaceModel[]>('/grants/models')
export const fetchDeployments = () => get<DeploymentInfo[]>('/deployments')
// Every API key issued in the chosen Namespace, for its admin
export const fetchNamespaceKeys = () => get<ApiKey[]>('/api-keys/namespace')
export const revokeNamespaceKey = (id: string) => send<null>('DELETE', `/api-keys/namespace/${id}`)
