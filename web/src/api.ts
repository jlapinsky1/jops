export type Product = {
  id: string
  name: string
  git_remote?: string
  default_branch?: string
  deploy_target?: string
  deploy_site?: string
  log_sources: string[]
  suite_command?: string
  steps: { workflow: string; step: string; owner: string; failure: string }[]
  health: 'healthy' | 'attention'
  open_issues: number
  resolved: number
  agents: number
}

export type Agent = {
  id: string
  name: string
  app_id: string
  display_name: string
  description: string
  department: string
  model: string
  temperature: number
  max_tokens: number
  instructions: string
  skills: string[]
  tools: string[]
  status: 'working' | 'idle'
  open_issues: { id: number; title: string; stage: string; number: number | null }[]
}

export type Skill = { name: string; instructions: string; secrets: string[]; has_script: boolean }

export type Issue = {
  id: number
  app_id: string
  github_number: number | null
  repo: string | null
  title: string
  body: string
  stage: string
  business_id: string | null
  user_id: string | null
  email: string | null
  workflow: string | null
  step: string | null
  work_item_id: string | null
  resolution?: string | null
  problem?: string | null
}

export type Email = { id: number; issue_id: number; to_addr: string | null; stage: string; body: string }
export type QaRun = { id: number; app_id: string; issue_id: number | null; passed: boolean; output: string }
export type Deploy = { id: number; app_id: string; issue_id: number | null; target: string; status: string }
export type Message = { id: number; scope: string; role: string; body: string }
export type DisplayMessage = {
  id: string
  type: 'user' | 'assistant' | 'thinking' | 'tool'
  text: string
  title?: string
  tool_name?: string
  tool_input?: Record<string, unknown>
  is_error?: boolean
}
export type ChatSession = {
  id: number
  agent_id: string
  title: string
  app_id?: string | null
  pinned?: boolean
  origin?: string
  is_running?: boolean
  display_messages?: DisplayMessage[]
}
export type Webhook = {
  id: string
  name: string
  agent_id: string
  enabled: boolean
  instructions: string
  created_at: string
}
export type WebhookDelivery = {
  id: number
  webhook_id: string
  received_at: string
  status: string
  body: string
  detail: string
  session_id: number | null
}
export type ToolParameter = { name: string; type: string; required: boolean; description: string }
export type ToolSpec = { name: string; description: string; parameters: ToolParameter[] }
export type Unavailable = { key: string; title: string; reason: string }
export type CredentialCheck = {
  name: string
  title: string
  status: 'ok' | 'missing' | 'rejected' | 'unreachable'
  detail: string
  checked_at: string
}

export type Snapshot = {
  stages: string[]
  products: Product[]
  agents: Agent[]
  skills: Skill[]
  issues: Issue[]
  emails: Email[]
  qa_runs: QaRun[]
  deploys: Deploy[]
  messages: Message[]
  sessions: ChatSession[]
  webhooks: Webhook[]
  deliveries: WebhookDelivery[]
  secret_names: string[]
  variables: string[]
  counts: { products: number; agents: number; open_issues: number; resolved: number; skills: number }
  credentials: CredentialCheck[]
  unavailable: Unavailable[]
  tools: ToolSpec[]
  tool_choices: string[]
}

export async function loadSnapshot(): Promise<Snapshot> {
  const response = await fetch('/api/console')
  if (response.status === 401) {
    window.location.assign('/login')
    throw new Error('Sign in required.')
  }
  if (!response.ok) throw new Error('Mission Control could not read JOPS.')
  return response.json()
}

export async function createChatSession(agentId: string): Promise<ChatSession> {
  const response = await fetch('/api/console/sessions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agent_id: agentId }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Session was not created.'))
  return response.json()
}

export async function deleteChatSession(sessionId: number): Promise<void> {
  const response = await fetch(`/api/console/sessions/${sessionId}`, { method: 'DELETE' })
  if (!response.ok) throw new Error(await errorText(response, 'Session was not deleted.'))
}

export async function setChatAgent(sessionId: number, agentId: string): Promise<void> {
  const response = await fetch(`/api/console/sessions/${sessionId}/agent`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agent_id: agentId }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Agent was not changed.'))
}

export async function sendChatMessage(sessionId: number, message: string): Promise<string> {
  const response = await fetch(`/api/console/sessions/${sessionId}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'The agent did not reply.'))
  const data = await response.json()
  return data.answer as string
}

export async function saveSkill(
  name: string,
  instructions: string,
  options: { create?: boolean; secrets?: Record<string, string>; script?: string } = {},
): Promise<void> {
  const response = await fetch('/api/console/skills', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      name,
      instructions,
      create: Boolean(options.create),
      secrets: options.secrets || {},
      script: options.script || '',
    }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Skill was not saved.'))
}

export async function runSkill(name: string): Promise<{ ok: boolean; output: string }> {
  const response = await fetch('/api/console/skills/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Skill script did not run.'))
  return response.json()
}

export async function createWebhook(name: string, agentId: string, instructions: string): Promise<{ webhook: Webhook; token: string; path: string }> {
  const response = await fetch('/api/console/webhooks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, agent_id: agentId, instructions }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Webhook was not created.'))
  return response.json()
}

export async function saveWebhook(id: string, fields: { name: string; agent_id: string; enabled: boolean; instructions: string }): Promise<Webhook> {
  const response = await fetch(`/api/console/webhooks/${id}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(fields),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Webhook was not saved.'))
  return response.json()
}

export async function deleteWebhook(id: string): Promise<void> {
  const response = await fetch(`/api/console/webhooks/${id}`, { method: 'DELETE' })
  if (!response.ok) throw new Error(await errorText(response, 'Webhook was not deleted.'))
}

export async function rotateWebhook(id: string): Promise<{ token: string; path: string }> {
  const response = await fetch(`/api/console/webhooks/${id}/rotate`, { method: 'POST' })
  if (!response.ok) throw new Error(await errorText(response, 'Token was not rotated.'))
  return response.json()
}

export async function recheckCredentials(): Promise<Snapshot> {
  const response = await fetch('/api/console/credentials/refresh', { method: 'POST' })
  if (!response.ok) throw new Error(await errorText(response, 'Credential check did not run.'))
  return response.json()
}

export async function saveVariable(key: string, value: string): Promise<void> {
  const response = await fetch('/api/console/variables', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ key, value }),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Variable was not saved.'))
}

export async function deleteVariable(key: string): Promise<void> {
  const response = await fetch(`/api/console/variables/${encodeURIComponent(key)}`, { method: 'DELETE' })
  if (!response.ok) throw new Error(await errorText(response, 'Variable was not deleted.'))
}

export async function saveAgent(agent: {
  id: string
  app_id: string
  display_name: string
  description: string
  department: string
  model: string
  temperature: number
  instructions: string
  skills: string[]
  tools: string[]
  replace?: boolean
}): Promise<void> {
  const response = await fetch('/api/console/agents', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(agent),
  })
  if (!response.ok) throw new Error(await errorText(response, 'Agent was not saved.'))
}

async function errorText(response: Response, fallback: string): Promise<string> {
  try {
    const data = await response.json()
    return data.error || fallback
  } catch {
    return fallback
  }
}
