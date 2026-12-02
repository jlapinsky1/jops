import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Snapshot } from '../api'
import { ask } from '../api'
import { activity, stageLabel, unavailable } from '../model'

export function Home({ snap, reload }: { snap: Snapshot; reload: () => void }) {
  const working = snap.agents.filter(agent => agent.status === 'working').length
  const idle = snap.agents.length - working
  const tokens = unavailable(snap, 'tokens')
  const events = activity(snap, 'all').slice(0, 8)
  const open = snap.issues.filter(issue => issue.stage !== 'closed')
  const resolved = snap.issues.filter(issue => issue.stage === 'closed')

  return (
    <>
      <div className="page-head">
        <div>
          <div className="kicker">Portfolio overview</div>
          <h1>Mission Control</h1>
          <p className="lede">What JOPS has stored across every registered product.</p>
        </div>
      </div>
      <div className="grid kpis">
        <Kpi label="Products" value={snap.counts.products} note="Registered apps" />
        <Kpi label="Agents" value={snap.counts.agents} note={`${working} working · ${idle} idle`} />
        <Kpi label="Open issues" value={snap.counts.open_issues} note="GitHub issues JOPS opened" />
        <Kpi label="Resolved" value={snap.counts.resolved} note="Closed in JOPS" />
        <Kpi label="Tokens" value="—" note={tokens?.reason || ''} />
      </div>
      <div className="grid cols-3" style={{ marginTop: 14 }}>
        <article className="card span-2">
          <div className="card-head"><h2>Product health</h2><span>From open issues</span></div>
          <table>
            <thead>
              <tr><th>Product</th><th>Status</th><th>Open</th><th>Agents</th><th>Resolved</th><th>Tokens</th></tr>
            </thead>
            <tbody>
              {snap.products.map(product => (
                <tr key={product.id}>
                  <td><Link className="who" to={`/products/${product.id}`}><span className="mark">{product.name.slice(0, 1)}</span>{product.name}</Link></td>
                  <td><span className={`pill ${product.health === 'healthy' ? '' : 'attention'}`}>{product.health === 'healthy' ? 'Healthy' : 'Attention'}</span></td>
                  <td>{product.open_issues}</td>
                  <td>{product.agents}</td>
                  <td>{product.resolved}</td>
                  <td className="hint">Not measured</td>
                </tr>
              ))}
            </tbody>
          </table>
        </article>
        <article className="card">
          <div className="card-head"><h2>Agent fleet</h2><span>Derived from issue stage</span></div>
          <div className="donut-wrap">
            <div
              className="donut"
              style={{ background: `conic-gradient(#8b5cf6 0 ${(working / Math.max(snap.agents.length, 1)) * 360}deg, #34d399 0 360deg)` }}
            >
              <i>{snap.agents.length}<small>agents</small></i>
            </div>
            <div className="legend">
              <div><b>{working}</b> working</div>
              <div><b>{idle}</b> idle</div>
              <p className="hint">Working means the coder has an issue in progress or in pull request. JOPS does not report a live process.</p>
            </div>
          </div>
        </article>
        <article className="card">
          <div className="card-head"><h2>Pressing issues</h2><Link to="/incidents">View all</Link></div>
          {open.length === 0 && <p className="empty">No open issues. A failed catalog step or an in-app report will show up here.</p>}
          <div className="feed">
            {open.slice(0, 6).map(issue => (
              <article key={issue.id}>
                <i className="amber" />
                <div>
                  <strong>{issue.title}</strong>
                  <p>{issue.app_id} · {stageLabel(issue.stage)}{issue.email ? ` · ${issue.email}` : ''}</p>
                </div>
              </article>
            ))}
          </div>
        </article>
        <article className="card">
          <div className="card-head"><h2>Recently resolved</h2></div>
          {resolved.length === 0 && <p className="empty">Nothing has been closed yet.</p>}
          <div className="feed">
            {resolved.slice(0, 6).map(issue => (
              <article key={issue.id}>
                <i className="green" />
                <div>
                  <strong>{issue.title}</strong>
                  <p>{issue.app_id} · closed</p>
                </div>
              </article>
            ))}
          </div>
        </article>
        <article className="card">
          <div className="card-head"><h2>Live activity</h2><span>Stored events</span></div>
          {events.length === 0 && <p className="empty">No issues, QA runs, or deploys recorded.</p>}
          <div className="feed">
            {events.map(event => (
              <article key={event.key}>
                <i className={event.tone} />
                <div>
                  <strong>{event.title}</strong>
                  <p>{event.product} · {event.detail}</p>
                </div>
              </article>
            ))}
          </div>
        </article>
      </div>
      <div className="grid cols-2" style={{ marginTop: 14 }}>
        <article className="card">
          <div className="card-head"><h2>Quick actions</h2></div>
          <div className="actions">
            <Link className="primary" to="/agents">View agents</Link>
            <Link className="ghost" to="/skills">Skills</Link>
            <Link className="ghost" to="/incidents">Incidents</Link>
            <Link className="ghost" to="/catalog">Watched steps</Link>
          </div>
        </article>
        <Oversight snap={snap} scope="all" onSent={reload} />
      </div>
    </>
  )
}

export function Oversight({ snap, scope, onSent }: { snap: Snapshot; scope: string; onSent: () => void }) {
  const [text, setText] = useState('')
  const [pending, setPending] = useState(false)
  const messages = snap.messages.filter(message => message.scope === scope)
  async function send() {
    if (!text.trim() || pending) return
    setPending(true)
    try {
      await ask(scope, text.trim())
      setText('')
      onSent()
    } finally {
      setPending(false)
    }
  }
  return (
    <article className="card chat">
      <div className="card-head">
        <h2>Oversight</h2>
        <span>Answered from JOPS records</span>
      </div>
      <div className="thread">
        {messages.length === 0 && <p className="empty">Ask what is open, which customers are on an issue, or whether token cost is known.</p>}
        {messages.map(message => (
          <div key={message.id} className={`bubble ${message.role === 'user' ? 'user' : 'assistant'}`}>{message.body}</div>
        ))}
      </div>
      <div className="composer">
        <input value={text} placeholder="Ask about the portfolio" onChange={event => setText(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') send() }} />
        <button className="primary" type="button" onClick={send} disabled={pending}>Send</button>
      </div>
    </article>
  )
}

function Kpi({ label, value, note }: { label: string; value: number | string; note: string }) {
  return (
    <article className="card kpi">
      <div className="glyph">{label.slice(0, 1)}</div>
      <span className="hint">{label}</span>
      <b>{value}</b>
      <em>{note}</em>
    </article>
  )
}
