import { useState } from 'react'
import type { DisplayMessage, Snapshot } from '../api'
import { createChatSession, createWebhook, deleteChatSession, deleteVariable, deleteWebhook, rotateWebhook, runSkill, saveAgent, saveSkill, saveVariable, saveWebhook, sendChatMessage, setChatAgent } from '../api'
import { inScope, productName, resolutionView, stageLabel, unavailable } from '../model'

type CredentialDraft = { id: number; name: string; value: string }

function skillDocument(name: string, description: string, body: string, secretNames: string[]): string {
  const secrets = secretNames.length
    ? `secrets:\n${secretNames.map(secret => `  - ${secret}`).join('\n')}\n`
    : ''
  return `---\nname: ${name.trim()}\ndescription: ${description.trim()}\n${secrets}---\n\n${body.trim()}\n`
}

export function AgentsPage({ snap, scope, reload }: { snap: Snapshot; scope: string; reload: () => void }) {
  const agents = scope === 'all' ? snap.agents : snap.agents.filter(agent => agent.app_id === scope)
  const [selected, setSelected] = useState(agents[0]?.id || '')
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState(false)
  const agent = agents.find(item => item.id === selected) || agents[0]
  const productDefault = scope !== 'all' ? scope : snap.products[0]?.id || ''
  return (
    <>
      <div className="page-head">
        <div><div className="kicker">Agents</div><h1>Agents</h1><p className="lede">Each agent belongs to one product. Status comes from that product’s open issues.</p></div>
        <button className="primary" type="button" onClick={() => { setCreating(true); setEditing(false) }}>New agent</button>
      </div>
      <div className="split">
        <article className="card">
          <div className="card-head"><h2>Directory</h2><span>{agents.length}</span></div>
          {agents.length === 0 && <p className="empty">No agents in this scope.</p>}
          {agents.map(item => (
            <button key={item.id} className={`list-item ${!creating && item.id === agent?.id ? 'active' : ''}`} onClick={() => { setSelected(item.id); setCreating(false); setEditing(false) }}>
              <b>{item.name}</b>
              <span>{productName(snap, item.app_id)} · {item.status}</span>
            </button>
          ))}
        </article>
        {creating || editing ? (
          <AgentForm
            snap={snap}
            agent={editing ? agent : undefined}
            productDefault={productDefault}
            onCancel={() => { setCreating(false); setEditing(false) }}
            onSaved={id => { setCreating(false); setEditing(false); setSelected(id); reload() }}
          />
        ) : agent ? (
          <article className="card">
            <div className="card-head">
              <h2>{agent.name}</h2>
              <span className={`pill ${agent.status === 'working' ? 'working' : 'idle'}`}>{agent.status}</span>
            </div>
            <p>{agent.description}</p>
            <p className="hint">{agent.department} · {agent.model} · temperature {agent.temperature}</p>
            <p>{agent.instructions}</p>
            <p className="hint">Skills: {agent.skills.join(', ') || 'none'} · Tools: {agent.tools.join(', ') || 'none'}</p>
            <button className="ghost" type="button" onClick={() => setEditing(true)}>Edit agent</button>
            <h2 style={{ marginTop: 18 }}>Issues in motion</h2>
            {agent.open_issues.length === 0 && <p className="empty">None. The coder is marked working only while an issue is in progress or in pull request.</p>}
            {agent.open_issues.map(issue => (
              <div key={issue.id} className="list-item"><b>{issue.title}</b><span>{stageLabel(issue.stage)}</span></div>
            ))}
            <div className="notice" style={{ marginTop: 16 }}>Chatting here does not start the coder. The coder runs when a failed step or a chat report opens a GitHub issue.</div>
          </article>
        ) : <article className="card"><p className="empty">Create an agent for this product.</p></article>}
        <article className="card">
          <div className="card-head"><h2>Status</h2></div>
          <p className="hint">Product</p>
          <p>{agent && !creating ? productName(snap, agent.app_id) : '—'}</p>
          <p className="hint">Runtime</p>
          <p>{unavailable(snap, 'runtime')?.reason}</p>
          <p className="hint">Tokens</p>
          <p>{unavailable(snap, 'tokens')?.reason}</p>
        </article>
      </div>
    </>
  )
}

function AgentForm({
  snap, agent, productDefault, onCancel, onSaved,
}: {
  snap: Snapshot
  agent?: Snapshot['agents'][number]
  productDefault: string
  onCancel: () => void
  onSaved: (id: string) => void
}) {
  const [id, setId] = useState(agent?.id || '')
  const [displayName, setDisplayName] = useState(agent?.display_name || '')
  const [description, setDescription] = useState(agent?.description || '')
  const [department, setDepartment] = useState(agent?.department || 'General')
  const [model, setModel] = useState(agent?.model || 'claude-sonnet-5-5')
  const [temperature, setTemperature] = useState(String(agent?.temperature ?? 0.7))
  const [appId, setAppId] = useState(agent?.app_id || productDefault)
  const [instructions, setInstructions] = useState(agent?.instructions || '')
  const [skills, setSkills] = useState<string[]>(agent?.skills || [])
  const [tools, setTools] = useState<string[]>(agent?.tools || [])
  const [error, setError] = useState('')
  function toggle(list: string[], value: string, setList: (next: string[]) => void) {
    setList(list.includes(value) ? list.filter(item => item !== value) : [...list, value])
  }
  async function submit() {
    setError('')
    try {
      await saveAgent({
        id,
        app_id: appId,
        display_name: displayName,
        description,
        department,
        model,
        temperature: Number(temperature),
        instructions,
        skills,
        tools,
        replace: Boolean(agent),
      })
      onSaved(id.trim())
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Agent was not saved.')
    }
  }
  return (
    <article className="card">
      <div className="card-head"><h2>{agent ? `Edit ${agent.name}` : 'New agent'}</h2></div>
      <label className="field">Id<input value={id} disabled={Boolean(agent)} onChange={event => setId(event.target.value)} placeholder="rivet-watch" /></label>
      <label className="field">Display name<input value={displayName} onChange={event => setDisplayName(event.target.value)} placeholder="Rivet Watch" /></label>
      <label className="field">Description<input value={description} onChange={event => setDescription(event.target.value)} /></label>
      <label className="field">Department<input value={department} onChange={event => setDepartment(event.target.value)} /></label>
      <label className="field">Model<input value={model} onChange={event => setModel(event.target.value)} /></label>
      <label className="field">Temperature<input value={temperature} onChange={event => setTemperature(event.target.value)} /></label>
      <label className="field">Product
        <select value={appId} onChange={event => setAppId(event.target.value)}>
          {snap.products.map(product => <option key={product.id} value={product.id}>{product.name}</option>)}
        </select>
      </label>
      <label className="field">Instructions<textarea value={instructions} onChange={event => setInstructions(event.target.value)} /></label>
      <p className="hint">Skills</p>
      <div className="checks">
        {snap.skills.map(skill => (
          <label key={skill.name}><input type="checkbox" checked={skills.includes(skill.name)} onChange={() => toggle(skills, skill.name, setSkills)} />{skill.name}</label>
        ))}
      </div>
      <p className="hint">Tools</p>
      <div className="checks">
        {snap.tools.map(tool => (
          <label key={tool.name} title={tool.description}><input type="checkbox" checked={tools.includes(tool.name)} onChange={() => toggle(tools, tool.name, setTools)} />{tool.name}</label>
        ))}
      </div>
      {error && <p className="hint" style={{ color: 'var(--red)' }}>{error}</p>}
      <div className="actions" style={{ marginTop: 12 }}>
        <button className="primary" type="button" onClick={submit}>{agent ? 'Save agent' : 'Create agent'}</button>
        <button className="ghost" type="button" onClick={onCancel}>Cancel</button>
      </div>
    </article>
  )
}

export function SkillsPage({ snap, reload }: { snap: Snapshot; reload: () => void }) {
  const [name, setName] = useState(snap.skills[0]?.name || '')
  const [creating, setCreating] = useState(false)
  const [draft, setDraft] = useState(snap.skills[0]?.instructions || '')
  const [skillName, setSkillName] = useState('')
  const [description, setDescription] = useState('')
  const [body, setBody] = useState('')
  const [script, setScript] = useState('')
  const [credentials, setCredentials] = useState<CredentialDraft[]>([])
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [runOutput, setRunOutput] = useState('')
  const skill = snap.skills.find(item => item.name === name) || snap.skills[0]
  function startCreate() {
    setCreating(true)
    setSkillName('')
    setDescription('')
    setBody('')
    setScript('')
    setCredentials([])
    setRunOutput('')
    setNote('')
    setError('')
  }
  function selectSkill(item: Snapshot['skills'][number]) {
    setCreating(false)
    setName(item.name)
    setDraft(item.instructions)
    setRunOutput('')
    setNote('')
    setError('')
  }
  async function commit() {
    setError('')
    try {
      if (creating) {
        const named = credentials.filter(item => item.name.trim() || item.value)
        if (named.some(item => !item.name.trim() || !item.value)) {
          throw new Error('Each credential needs a name and a value, or remove the row.')
        }
        const secretNames = named.map(item => item.name.trim())
        const secrets = Object.fromEntries(named.map(item => [item.name.trim(), item.value]))
        const savedName = skillName.trim()
        await saveSkill(savedName, skillDocument(savedName, description, body, secretNames), {
          create: true,
          secrets,
          script,
        })
        setName(savedName)
        setCreating(false)
        setNote('Skill created. Credential values are encrypted and are not shown again.')
      } else if (skill) {
        await saveSkill(skill.name, draft)
        setNote('Saved to JOPS. This replaces the current text. Older versions are not kept.')
      }
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Skill was not saved.')
    }
  }
  async function run() {
    if (!skill) return
    setError('')
    setRunOutput('')
    try {
      const result = await runSkill(skill.name)
      setRunOutput(result.output || (result.ok ? 'Script finished.' : 'Script failed.'))
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Skill script did not run.')
    }
  }
  return (
    <>
      <div className="page-head">
        <div><div className="kicker">Skills</div><h1>Skills</h1><p className="lede">A skill is instructions plus an optional script. Add a credential only when that script needs a login.</p></div>
        <div className="actions">
          {!creating && <button className="primary" type="button" onClick={startCreate}>New skill</button>}
          {!creating && <button className="ghost" type="button" onClick={commit}>Save skill</button>}
        </div>
      </div>
      <div className="split">
        <article className="card">
          <div className="card-head"><h2>Library</h2><span>{snap.skills.length}</span></div>
          {snap.skills.map(item => (
            <button key={item.name} className={`skill-item ${!creating && item.name === skill?.name ? 'active' : ''}`} onClick={() => selectSkill(item)}>
              <b>{item.name}</b>
              <span>{item.secrets?.length ? item.secrets.join(', ') : 'No credentials'}</span>
            </button>
          ))}
        </article>
        {creating ? (
          <article className="card">
            <div className="card-head"><h2>New skill</h2></div>
            <label className="field">Name<input value={skillName} onChange={event => setSkillName(event.target.value)} placeholder="my-skill" /></label>
            <label className="field">Description<input value={description} onChange={event => setDescription(event.target.value)} placeholder="What it does, and when an agent should use it" /></label>
            <label className="field">Instructions<textarea value={body} onChange={event => setBody(event.target.value)} placeholder="Steps the agent should follow." /></label>
            <div className="card-head"><h2>Credentials</h2><button className="ghost" type="button" onClick={() => setCredentials(current => [...current, { id: Date.now(), name: '', value: '' }])}>Add credential</button></div>
            <p className="hint">Leave this empty when the skill needs no login. A value is encrypted and given only to this skill's script.</p>
            {credentials.map(item => (
              <div className="cred-row" key={item.id}>
                <label className="field">Name<input value={item.name} onChange={event => setCredentials(current => current.map(row => row.id === item.id ? { ...row, name: event.target.value } : row))} placeholder="GIT_TOKEN" /></label>
                <label className="field">Value<input type="password" value={item.value} autoComplete="off" onChange={event => setCredentials(current => current.map(row => row.id === item.id ? { ...row, value: event.target.value } : row))} /></label>
                <button className="ghost" type="button" onClick={() => setCredentials(current => current.filter(row => row.id !== item.id))}>Remove</button>
              </div>
            ))}
            <label className="field">Sandbox script<textarea className="script" value={script} onChange={event => setScript(event.target.value)} placeholder="Optional. Python that runs with the credentials above." /></label>
            {error && <p className="hint" style={{ color: 'var(--red)' }}>{error}</p>}
            <div className="actions">
              <button className="primary" type="button" onClick={commit}>Create skill</button>
              <button className="ghost" type="button" onClick={() => { setCreating(false); setError('') }}>Cancel</button>
            </div>
          </article>
        ) : (
          <article className="card">
            <div className="tabs"><span>SKILL.md</span></div>
            <textarea className="editor" value={draft} onChange={event => setDraft(event.target.value)} />
            {note && <p className="hint">{note}</p>}
            {error && <p className="hint" style={{ color: 'var(--red)' }}>{error}</p>}
          </article>
        )}
        <article className="card">
          <div className="card-head"><h2>Details</h2></div>
          <p className="hint">Name</p>
          <p>{creating ? (skillName.trim() || '—') : skill?.name}</p>
          <p className="hint">Credentials</p>
          <p>{creating ? (credentials.map(item => item.name.trim()).filter(Boolean).join(', ') || 'None') : (skill?.secrets?.join(', ') || 'None')}</p>
          <p className="hint">Used by</p>
          <p>{!creating && skill ? snap.agents.filter(agent => agent.skills.includes(skill.name)).map(agent => agent.name).join(', ') || 'No agent' : '—'}</p>
          {!creating && skill?.has_script && <button className="ghost" type="button" onClick={run}>Run in sandbox</button>}
          {runOutput && <pre className="script">{runOutput}</pre>}
        </article>
      </div>
    </>
  )
}

export function ToolsPage({ snap }: { snap: Snapshot }) {
  const [name, setName] = useState(snap.tools[0]?.name || '')
  const tool = snap.tools.find(item => item.name === name) || snap.tools[0]
  const users = tool ? snap.agents.filter(agent => agent.tools.includes(tool.name)) : []
  return (
    <>
      <div className="page-head">
        <div>
          <div className="kicker">Tools</div>
          <h1>Tools</h1>
          <p className="lede">These are the calls an agent can make. Check a tool on an agent and the model receives it. An unchecked tool is not offered.</p>
        </div>
      </div>
      <div className="grid cols-2">
        <article className="card">
          <div className="card-head"><h2>Registry</h2><span>{snap.tools.length}</span></div>
          {snap.tools.map(item => (
            <button key={item.name} className={`list-item ${tool?.name === item.name ? 'active' : ''}`} onClick={() => setName(item.name)}>
              <b>{item.name}</b>
              <span>{item.description}</span>
            </button>
          ))}
        </article>
        {tool && (
          <article className="card">
            <div className="card-head"><h2>{tool.name}</h2></div>
            <p>{tool.description}</p>
            <h2>Parameters</h2>
            {tool.parameters.map(param => (
              <div key={param.name} className="list-item">
                <b>{param.name}{param.required ? '' : ' · optional'}</b>
                <span>{param.type} · {param.description}</span>
              </div>
            ))}
            <h2>Granted to</h2>
            {users.length === 0 && <p className="empty">No agent has this tool checked.</p>}
            {users.map(agent => (
              <div key={agent.id} className="list-item"><b>{agent.name}</b><span>{productName(snap, agent.app_id)}</span></div>
            ))}
          </article>
        )}
      </div>
    </>
  )
}

export function CatalogPage({ snap, scope }: { snap: Snapshot; scope: string }) {
  const products = scope === 'all' ? snap.products : snap.products.filter(product => product.id === scope)
  const steps = products.flatMap(product => product.steps.map(step => ({ ...step, product })))
  const [key, setKey] = useState(steps[0] ? `${steps[0].product.id}:${steps[0].step}` : '')
  const current = steps.find(step => `${step.product.id}:${step.step}` === key) || steps[0]
  return (
    <>
      <div className="page-head">
        <div><div className="kicker">Catalog</div><h1>Watched steps</h1><p className="lede">JOPS opens an issue when a catalog step logs outcome failed. The app reports the step with POST /alerts/log.</p></div>
      </div>
      <div className="grid cols-2">
        <article className="card">
          <div className="card-head"><h2>Catalog</h2><span>{steps.length} steps</span></div>
          {steps.map(step => (
            <button key={`${step.product.id}:${step.step}`} className={`list-item ${current && current.step === step.step && current.product.id === step.product.id ? 'active' : ''}`} onClick={() => setKey(`${step.product.id}:${step.step}`)}>
              <b>{step.workflow} · {step.step}</b>
              <span>{step.product.name} · {step.owner}</span>
            </button>
          ))}
        </article>
        {current && (
          <article className="card">
            <div className="card-head"><h2>{current.step}</h2><span className="pill">Watching</span></div>
            <p className="hint">Product</p><p>{current.product.name}</p>
            <p className="hint">Owner</p><p>{current.owner}</p>
            <p className="hint">What a failure feels like</p><p>{current.failure}</p>
            <p className="hint">Intake</p><p>POST /alerts/log with the app id, workflow, step, and outcome.</p>
            <p className="hint">Volume</p><p>Not measured.</p>
          </article>
        )}
      </div>
    </>
  )
}

export function WebhooksPage({ snap, scope, reload }: { snap: Snapshot; scope: string; reload: () => void }) {
  const agents = scope === 'all' ? snap.agents : snap.agents.filter(agent => agent.app_id === scope)
  const products = scope === 'all' ? snap.products : snap.products.filter(product => product.id === scope)
  const agentIds = new Set(agents.map(agent => agent.id))
  const hooks = snap.webhooks.filter(hook => agentIds.has(hook.agent_id))
  const [selected, setSelected] = useState<string | null>(hooks[0]?.id ?? null)
  const [creating, setCreating] = useState(hooks.length === 0)
  const [name, setName] = useState(hooks[0]?.name || '')
  const [agentId, setAgentId] = useState(hooks[0]?.agent_id || agents[0]?.id || '')
  const [instructions, setInstructions] = useState(hooks[0]?.instructions || '')
  const [enabled, setEnabled] = useState(hooks[0]?.enabled || false)
  const [revealed, setRevealed] = useState('')
  const [error, setError] = useState('')
  const [pending, setPending] = useState(false)
  const current = hooks.find(hook => hook.id === selected)
  const deliveries = snap.deliveries.filter(row => row.webhook_id === current?.id)

  function open(id: string) {
    const hook = hooks.find(item => item.id === id)
    if (!hook) return
    setSelected(id)
    setCreating(false)
    setName(hook.name)
    setAgentId(hook.agent_id)
    setInstructions(hook.instructions)
    setEnabled(hook.enabled)
    setRevealed('')
    setError('')
  }

  function startNew() {
    setCreating(true)
    setSelected(null)
    setName('')
    setAgentId(agents[0]?.id || '')
    setInstructions('')
    setEnabled(false)
    setRevealed('')
    setError('')
  }

  async function save() {
    if (pending) return
    setPending(true)
    setError('')
    try {
      if (creating) {
        const created = await createWebhook(name, agentId, instructions)
        setSelected(created.webhook.id)
        setCreating(false)
        setName(created.webhook.name)
        setEnabled(false)
        setRevealed(`${window.location.origin}${created.path}?token=${created.token}`)
      } else if (current) {
        const saved = await saveWebhook(current.id, { name, agent_id: agentId, enabled, instructions })
        setName(saved.name)
        setEnabled(saved.enabled)
      }
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Webhook was not saved.')
    } finally {
      setPending(false)
    }
  }

  async function rotate() {
    if (!current || pending) return
    setPending(true)
    setError('')
    try {
      const next = await rotateWebhook(current.id)
      setRevealed(`${window.location.origin}${next.path}?token=${next.token}`)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Token was not rotated.')
    } finally {
      setPending(false)
    }
  }

  async function remove() {
    if (!current || pending) return
    setPending(true)
    setError('')
    try {
      await deleteWebhook(current.id)
      setSelected(null)
      setCreating(true)
      setName('')
      setInstructions('')
      setRevealed('')
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Webhook was not deleted.')
    } finally {
      setPending(false)
    }
  }

  const shownUrl = revealed || (current ? `${window.location.origin}/api/hooks/${current.id}` : '')

  return (
    <>
      <div className="page-head">
        <div>
          <div className="kicker">Webhooks</div>
          <h1>Webhooks</h1>
          <p className="lede">Paste the URL into New Relic, Slack, or another sender. When an event arrives, JOPS starts a session with the agent you pick.</p>
        </div>
      </div>
      <div className="grid cols-2">
        <article className="card">
          <div className="card-head">
            <h2>Webhooks</h2>
            <button className="ghost" type="button" onClick={startNew} disabled={agents.length === 0}>New</button>
          </div>
          {hooks.length === 0 && <p className="empty">No webhooks yet.</p>}
          {hooks.map(hook => (
            <button key={hook.id} className={`list-item ${!creating && hook.id === current?.id ? 'active' : ''}`} onClick={() => open(hook.id)}>
              <b>{hook.name}</b>
              <span>{agents.find(agent => agent.id === hook.agent_id)?.name || hook.agent_id} · {hook.enabled ? 'On' : 'Off'}</span>
            </button>
          ))}
        </article>
        <article className="card">
          {agents.length === 0 && <p className="empty">Add an agent before creating a webhook.</p>}
          {agents.length > 0 && (
            <>
              <div className="card-head"><h2>{creating ? 'New webhook' : name || 'Webhook'}</h2></div>
              <label className="field">Name<input value={name} onChange={event => setName(event.target.value)} placeholder="New Relic alerts" /></label>
              <label className="field">
                Agent
                <select aria-label="Agent" value={agentId} onChange={event => setAgentId(event.target.value)}>
                  {products.map(product => (
                    <optgroup key={product.id} label={product.name}>
                      {agents.filter(agent => agent.app_id === product.id).map(agent => (
                        <option key={agent.id} value={agent.id}>{agent.name}</option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </label>
              <label className="field">
                Message
                <textarea
                  value={instructions}
                  onChange={event => setInstructions(event.target.value)}
                  placeholder={'Alert: {{ payload.condition_name }}\n{{ payload }}'}
                />
              </label>
              <p className="hint">This is the message the agent receives. Use {'{{ payload }}'} for the event, or {'{{ payload.condition_name }}'} for one field. A blank message sends the event JSON.</p>
              {!creating && (
                <label className="checks"><input type="checkbox" checked={enabled} onChange={event => setEnabled(event.target.checked)} /> On</label>
              )}
              {creating && <p className="hint">A new webhook stays off until you turn it on.</p>}
              <div className="actions">
                <button className="primary" type="button" onClick={save} disabled={pending || !agentId}>{creating ? 'Create webhook' : 'Save'}</button>
                {!creating && <button className="ghost" type="button" onClick={rotate} disabled={pending}>Rotate token</button>}
                {!creating && <button className="ghost" type="button" onClick={remove} disabled={pending}>Delete</button>}
              </div>
              {error && <p className="hint" style={{ color: 'var(--red)' }}>{error}</p>}
              {shownUrl && (
                <label className="field">
                  {revealed ? 'Copy this URL. The token is shown once.' : 'URL. Rotate the token to get a new one you can paste.'}
                  <input className="hook-url" readOnly value={shownUrl} onFocus={event => event.currentTarget.select()} />
                </label>
              )}
              {!creating && (
                <>
                  <h2>Deliveries</h2>
                  {deliveries.length === 0 && <p className="empty">No events yet.</p>}
                  {deliveries.map(row => (
                    <div key={row.id} className="list-item">
                      <b>{deliveryLabel(row.status)}</b>
                      <span>{row.detail}{row.session_id ? ` · session ${row.session_id}` : ''}</span>
                    </div>
                  ))}
                </>
              )}
            </>
          )}
        </article>
      </div>
    </>
  )
}

function deliveryLabel(status: string) {
  if (status === 'processed') return 'Accepted'
  if (status === 'rejected_disabled') return 'Off'
  if (status === 'rejected_token') return 'Bad token'
  if (status === 'error') return 'Error'
  return status
}

export function IncidentsPage({ snap, scope }: { snap: Snapshot; scope: string }) {
  const issues = inScope(snap.issues, scope)
  const stages = snap.stages.length ? snap.stages : ['opened', 'in_progress', 'pull_request', 'deployed', 'closed']
  const [id, setId] = useState<number | null>(null)
  const issue = issues.find(item => item.id === id) || null
  const emails = snap.emails.filter(email => email.issue_id === issue?.id)
  const runs = snap.qa_runs.filter(run => run.issue_id === issue?.id)
  const deploys = snap.deploys.filter(deploy => deploy.issue_id === issue?.id)
  const resolution = resolutionView(issue?.resolution)
  const problem = (issue?.problem || '').trim()
  const product = scope === 'all' ? 'every product' : productName(snap, scope)
  return (
    <>
      <div className="page-head">
        <div>
          <div className="kicker">Incidents</div>
          <h1>Issues</h1>
          <p className="lede">The issues JOPS has opened for {product}. The product menu keeps this board and limits the columns.</p>
        </div>
      </div>
      <div className="board">
        {stages.map(stage => {
          const column = issues.filter(item => item.stage === stage)
          return (
            <section key={stage} className="board-col">
              <header>
                <b>{stageLabel(stage)}</b>
                <span>{column.length}</span>
              </header>
              {column.length === 0 && <p className="empty">None</p>}
              {column.map(item => (
                <button
                  key={item.id}
                  type="button"
                  className={`ticket ${item.id === id ? 'active' : ''}`}
                  onClick={() => setId(item.id === id ? null : item.id)}
                >
                  <strong>{item.title}</strong>
                  <span>{scope === 'all' ? productName(snap, item.app_id) : (item.workflow && item.step ? `${item.workflow} · ${item.step}` : 'Catalog step')}</span>
                  {item.github_number ? <span>GitHub #{item.github_number}</span> : null}
                </button>
              ))}
            </section>
          )
        })}
      </div>
      {issue && (
        <article className="card" style={{ marginTop: 14 }}>
          <div className="card-head">
            <h2>{issue.title}</h2>
            <span className="pill purple">{stageLabel(issue.stage)}</span>
          </div>
          {problem || resolution ? (
            <>
              {problem ? (
                <>
                  <h2>What went wrong</h2>
                  <p className="resolution">{problem}</p>
                </>
              ) : null}
              {resolution ? (
                <>
                  <h2>{resolution.title}</h2>
                  <p className="resolution">{resolution.text}</p>
                </>
              ) : null}
              <details className="report">
                <summary>Report</summary>
                <p style={{ whiteSpace: 'pre-wrap' }}>{issue.body}</p>
              </details>
            </>
          ) : (
            <p style={{ whiteSpace: 'pre-wrap' }}>{issue.body}</p>
          )}
          <p className="hint">{productName(snap, issue.app_id)}{issue.workflow && issue.step ? ` · ${issue.workflow} / ${issue.step}` : ''}</p>
          <p>{issue.email || 'No email on this issue'} {issue.work_item_id ? `· work item ${issue.work_item_id}` : ''}</p>
          {issue.repo && issue.github_number ? (
            <p><a href={`https://github.com/${issue.repo}/issues/${issue.github_number}`}>GitHub #{issue.github_number}</a></p>
          ) : null}
          <h2>Stage mail</h2>
          {emails.length === 0 && <p className="empty">No stage email stored.</p>}
          {emails.map(email => <div key={email.id} className="list-item"><b>{stageLabel(email.stage)}</b><span>{email.body}</span></div>)}
          <h2>QA</h2>
          {runs.length === 0 && <p className="empty">No QA run for this issue.</p>}
          {runs.map(run => <pre key={run.id} className="hint">{run.passed ? 'Passed' : 'Failed'}{'\n'}{run.output}</pre>)}
          <h2>Deploy</h2>
          {deploys.length === 0 && <p className="empty">No deploy recorded.</p>}
          {deploys.map(deploy => <p key={deploy.id}>{deploy.target} · {deploy.status}</p>)}
        </article>
      )}
    </>
  )
}

function TurnBlock({ message }: { message: DisplayMessage }) {
  const [open, setOpen] = useState(false)
  if (message.type === 'user') return <div className="bubble user">{message.text}</div>
  if (message.type === 'thinking') return <div className="bubble thinking">{message.text}</div>
  if (message.type === 'tool') {
    const input = message.tool_input || {}
    return (
      <div className={`tool-card ${message.is_error ? 'error' : ''}`}>
        <header>
          <span className="tool-mark">⚒</span>
          <span>{message.title || message.tool_name}</span>
          <button type="button" onClick={() => setOpen(value => !value)} aria-label={open ? 'Collapse tool' : 'Expand tool'}>{open ? '▾' : '▸'}</button>
        </header>
        {Object.keys(input).length > 0 && (
          <div className="tool-params">
            {Object.entries(input).map(([key, value]) => (
              <div key={key}><b>{key}:</b>{typeof value === 'object' ? JSON.stringify(value) : String(value ?? '')}</div>
            ))}
          </div>
        )}
        {(open || message.is_error) && <div className="tool-result"><pre>{message.text}</pre></div>}
      </div>
    )
  }
  return <div className="bubble assistant">{message.text}</div>
}

export function SessionsPage({ snap, scope, reload }: { snap: Snapshot; scope: string; reload: () => void }) {
  const agents = scope === 'all' ? snap.agents : snap.agents.filter(agent => agent.app_id === scope)
  const agentIds = new Set(agents.map(agent => agent.id))
  const sessions = snap.sessions.filter(session => agentIds.has(session.agent_id))
  const products = scope === 'all' ? snap.products : snap.products.filter(product => product.id === scope)
  const [sessionId, setSessionId] = useState<number | null>(sessions[0]?.id ?? null)
  const [draftAgent, setDraftAgent] = useState(agents[0]?.id || '')
  const [text, setText] = useState('')
  const [pending, setPending] = useState(false)
  const [pendingText, setPendingText] = useState('')
  const [error, setError] = useState('')
  const session = sessions.find(item => item.id === sessionId) || sessions[0]
  const agent = agents.find(item => item.id === (session?.agent_id || draftAgent))
  const messages = snap.messages.filter(message => session && message.scope === `chat:${session.id}`)
  const base: DisplayMessage[] = session?.display_messages?.length
    ? session.display_messages
    : messages.map(message => ({
        id: String(message.id),
        type: message.role === 'user' ? 'user' as const : 'assistant' as const,
        text: message.body,
      }))
  const thread = pending && pendingText
    ? [...base, { id: 'pending-user', type: 'user' as const, text: pendingText }, { id: 'pending-thinking', type: 'thinking' as const, text: 'Thinking…' }]
    : base
  async function create() {
    if (!draftAgent) return
    setError('')
    try {
      const created = await createChatSession(draftAgent)
      setSessionId(created.id)
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Session was not created.')
    }
  }
  async function chooseAgent(agentId: string) {
    setDraftAgent(agentId)
    if (!session) return
    setError('')
    try {
      await setChatAgent(session.id, agentId)
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Agent was not changed.')
    }
  }
  async function remove(id: number) {
    setError('')
    try {
      await deleteChatSession(id)
      const rest = sessions.filter(item => item.id !== id)
      setSessionId(rest[0]?.id ?? null)
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Session was not deleted.')
    }
  }
  async function send() {
    if (!session || !text.trim() || pending) return
    const sent = text.trim()
    setPending(true)
    setPendingText(sent)
    setText('')
    setError('')
    try {
      await sendChatMessage(session.id, sent)
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The agent did not reply.')
      setText(sent)
    } finally {
      setPending(false)
      setPendingText('')
    }
  }
  return (
    <div className="workspace">
      <article className="card session-rail">
        <div className="card-head">
          <h2>Sessions</h2>
          <button className="ghost" type="button" onClick={create} disabled={!draftAgent}>New</button>
        </div>
        <div className="rail-list">
          {sessions.length === 0 && <p className="empty">No sessions yet.</p>}
          {sessions.map(item => {
            const name = agents.find(entry => entry.id === item.agent_id)?.name || item.agent_id
            const fresh = item.title === 'New session'
            const title = fresh ? name : item.title
            return (
              <div key={item.id} className={`list-item session-row ${item.id === session?.id ? 'active' : ''}`}>
                <button type="button" className="session-open" onClick={() => setSessionId(item.id)}>
                  <b>{title}</b>
                  <span>{fresh ? 'No messages yet' : name}</span>
                </button>
                <button type="button" className="ghost session-delete" onClick={() => remove(item.id)} aria-label={`Delete ${title}`}>Delete</button>
              </div>
            )
          })}
        </div>
      </article>
      <article className="card chat session-chat">
        <div className="thread">
          {thread.length === 0 && <p className="empty">{session ? 'Send a message to start.' : 'Create a session to begin.'}</p>}
          {thread.map((message, index) => <TurnBlock key={`${message.id}-${index}`} message={message} />)}
        </div>
        <div className="composer-dock">
          {error && <p className="hint" style={{ color: 'var(--red)' }}>{error}</p>}
          <textarea
            className="query"
            value={text}
            placeholder="Type your query here. Hit shift + enter for a new line."
            onChange={event => setText(event.target.value)}
            onKeyDown={event => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send() } }}
          />
          <div className="composer">
            <select value={session?.agent_id || draftAgent} onChange={event => chooseAgent(event.target.value)} aria-label="Agent">
              {products.map(product => (
                <optgroup key={product.id} label={product.name}>
                  {agents.filter(item => item.app_id === product.id).map(item => (
                    <option key={item.id} value={item.id}>{item.name}</option>
                  ))}
                </optgroup>
              ))}
            </select>
            <button className="primary" type="button" onClick={send} disabled={pending || !session}>{pending ? 'Sending' : 'Send'}</button>
          </div>
        </div>
      </article>
      <article className="card">
        <div className="card-head"><h2>Artifacts</h2></div>
        <p className="empty">No artifacts available for this session.</p>
        {agent && <p className="hint">{agent.name} · {productName(snap, agent.app_id)}</p>}
      </article>
    </div>
  )
}

export function TasksPage({ snap, scope }: { snap: Snapshot; scope: string }) {
  const products = scope === 'all' ? snap.products : snap.products.filter(product => product.id === scope)
  return (
    <>
      <div className="page-head"><div><div className="kicker">Tasks</div><h1>Tasks</h1></div></div>
      <div className="notice" style={{ marginBottom: 14 }}>{unavailable(snap, 'schedules')?.reason}</div>
      {products.map(product => (
        <article key={product.id} className="card" style={{ marginBottom: 12 }}>
          <div className="card-head"><h2>{product.name} suite</h2><span className="pill idle">Not scheduled</span></div>
          <p>{product.suite_command || 'No suite command'}</p>
          <p className="hint">The coder runs this after it checks out a branch. There is no calendar entry.</p>
        </article>
      ))}
    </>
  )
}

export function MonitoringPage({ snap, scope }: { snap: Snapshot; scope: string }) {
  const runs = inScope(snap.qa_runs, scope)
  const deploys = inScope(snap.deploys, scope)
  return (
    <>
      <div className="page-head"><div><div className="kicker">Monitoring</div><h1>Monitoring</h1></div></div>
      <div className="notice" style={{ marginBottom: 14 }}>{unavailable(snap, 'runtime')?.reason}</div>
      <div className="grid cols-2">
        <article className="card">
          <div className="card-head"><h2>QA runs</h2></div>
          {runs.length === 0 && <p className="empty">No QA runs.</p>}
          {runs.map(run => <div key={run.id} className="list-item"><b>{productName(snap, run.app_id)} · {run.passed ? 'passed' : 'failed'}</b><span>{run.output.slice(0, 180)}</span></div>)}
        </article>
        <article className="card">
          <div className="card-head"><h2>Deploys</h2></div>
          {deploys.length === 0 && <p className="empty">No deploys.</p>}
          {deploys.map(deploy => <div key={deploy.id} className="list-item"><b>{productName(snap, deploy.app_id)}</b><span>{deploy.target} · {deploy.status}</span></div>)}
        </article>
      </div>
    </>
  )
}

export function UsagePage({ snap }: { snap: Snapshot }) {
  return (
    <>
      <div className="page-head"><div><div className="kicker">Usage</div><h1>Usage and cost</h1></div></div>
      <div className="grid cols-2">
        {snap.unavailable.filter(item => item.key === 'tokens' || item.key === 'cost').map(item => (
          <article key={item.key} className="card unmeasured"><div><strong>{item.title}</strong>{item.reason}</div></article>
        ))}
      </div>
    </>
  )
}

export function SettingsPage({ snap, scope, reload }: { snap: Snapshot; scope: string; reload: () => void }) {
  const products = scope === 'all' ? snap.products : snap.products.filter(product => product.id === scope)
  const [keyName, setKeyName] = useState('')
  const [value, setValue] = useState('')
  const [error, setError] = useState('')
  const [note, setNote] = useState('')
  const platform = snap.secret_names.filter(name => !snap.variables.includes(name))
  async function save() {
    setError('')
    setNote('')
    try {
      await saveVariable(keyName.trim(), value)
      setKeyName('')
      setValue('')
      setNote('Stored encrypted. The value is not shown again.')
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Variable was not saved.')
    }
  }
  async function remove(name: string) {
    setError('')
    try {
      await deleteVariable(name)
      reload()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Variable was not deleted.')
    }
  }
  return (
    <>
      <div className="page-head"><div><div className="kicker">Settings</div><h1>Settings</h1><p className="lede">Save a variable once. Skill scripts and QA read it by name. Bash and the agent do not.</p></div></div>
      <div className="grid cols-2">
        <article className="card">
          <div className="card-head"><h2>Variables</h2></div>
          <p className="hint">One vault for every product. A script uses a variable by reading its name.</p>
          <label className="field">Name<input value={keyName} onChange={event => setKeyName(event.target.value)} placeholder="STRIPE_SECRET_KEY" /></label>
          <label className="field">Value<input type="password" value={value} autoComplete="off" onChange={event => setValue(event.target.value)} /></label>
          <button className="primary" type="button" onClick={save}>Save variable</button>
          {note && <p className="hint">{note}</p>}
          {error && <p className="hint" style={{ color: 'var(--red)' }}>{error}</p>}
          {snap.variables.length === 0 && <p className="empty">No variables stored.</p>}
          {snap.variables.map(name => (
            <div key={name} className="list-item">
              <b>{name}</b>
              <span className="secret">••••••••</span>
              <button className="ghost" type="button" onClick={() => remove(name)}>Delete</button>
            </div>
          ))}
        </article>
        <article className="card">
          <div className="card-head"><h2>Products</h2></div>
          {products.map(product => (
            <div key={product.id} className="list-item">
              <b>{product.name}</b>
              <span>{product.git_remote}</span>
              <span>branch {product.default_branch} · deploy {product.deploy_target} {product.deploy_site || ''}</span>
              <span>logs {product.log_sources.join(', ') || 'none'}</span>
            </div>
          ))}
          <div className="notice">Platform tokens stay in the encrypted store and are refused for QA. This screen cannot reveal JOPS_BOOTSTRAP_KEY.</div>
          {platform.map(name => <div key={name} className="list-item"><b>{name}</b><span className="secret">••••••••</span></div>)}
        </article>
      </div>
    </>
  )
}
