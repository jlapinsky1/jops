import { Link, useParams } from 'react-router-dom'
import type { Snapshot } from '../api'
import { activity, inScope, stageLabel, unavailable } from '../model'
import { Oversight } from './home'

export function ProductPage({ snap, reload }: { snap: Snapshot; reload: () => void }) {
  const { id = '' } = useParams()
  const product = snap.products.find(item => item.id === id)
  if (!product) return <p className="empty">That product is not registered.</p>
  const issues = inScope(snap.issues, product.id)
  const agents = snap.agents.filter(agent => agent.app_id === product.id)
  const events = activity(snap, product.id).slice(0, 6)
  const tokens = unavailable(snap, 'tokens')
  return (
    <>
      <div className="page-head">
        <div>
          <div className="kicker">{product.name}</div>
          <h1>{product.name}</h1>
          <p className="lede">{product.git_remote}</p>
        </div>
        <span className={`pill ${product.health === 'healthy' ? '' : 'attention'}`}>
          {product.health === 'healthy' ? 'Healthy' : 'Attention'}
        </span>
      </div>
      <div className="subnav">
        <Link to={`/products/${product.id}`} className="active">Mission Control</Link>
        <Link to="/agents">Agents</Link>
        <Link to="/sessions">Sessions</Link>
        <Link to="/tasks">Tasks</Link>
        <Link to="/skills">Skills</Link>
        <Link to="/tools">Tools</Link>
        <Link to="/catalog">Watched steps</Link>
        <Link to="/webhooks">Webhooks</Link>
        <Link to="/monitoring">Monitoring</Link>
        <Link to="/settings">Settings</Link>
      </div>
      <div className="grid kpis">
        <article className="card kpi"><span className="hint">Open issues</span><b>{product.open_issues}</b><em>For this product</em></article>
        <article className="card kpi"><span className="hint">Agents</span><b>{product.agents}</b><em>{agents.filter(agent => agent.status === 'working').length} working</em></article>
        <article className="card kpi"><span className="hint">Resolved</span><b>{product.resolved}</b><em>Closed issues</em></article>
        <article className="card kpi"><span className="hint">Watched steps</span><b>{product.steps.length}</b><em>Catalog paths</em></article>
        <article className="card kpi"><span className="hint">Tokens</span><b>—</b><em>{tokens?.title}</em></article>
      </div>
      <div className="grid cols-3" style={{ marginTop: 14 }}>
        <article className="card">
          <div className="card-head"><h2>Active incidents</h2></div>
          {issues.filter(issue => issue.stage !== 'closed').length === 0 && <p className="empty">No open issues for {product.name}.</p>}
          <div className="feed">
            {issues.filter(issue => issue.stage !== 'closed').map(issue => (
              <article key={issue.id}><i className="amber" /><div><strong>{issue.title}</strong><p>{stageLabel(issue.stage)}</p></div></article>
            ))}
          </div>
        </article>
        <article className="card">
          <div className="card-head"><h2>Agents</h2></div>
          {agents.map(agent => (
            <div key={agent.id} className="list-item">
              <b>{agent.name}</b>
              <span>{agent.status} · {agent.skills.join(', ') || 'no skills'}</span>
            </div>
          ))}
        </article>
        <Oversight snap={snap} scope={product.id} onSent={reload} />
        <article className="card span-2">
          <div className="card-head"><h2>Catalog</h2><span>{product.suite_command}</span></div>
          <table>
            <thead><tr><th>Workflow</th><th>Step</th><th>Owner</th><th>Failure a customer would feel</th></tr></thead>
            <tbody>
              {product.steps.map(step => (
                <tr key={step.step}><td>{step.workflow}</td><td>{step.step}</td><td>{step.owner}</td><td>{step.failure}</td></tr>
              ))}
            </tbody>
          </table>
        </article>
        <article className="card">
          <div className="card-head"><h2>Activity</h2></div>
          {events.length === 0 && <p className="empty">No stored events yet.</p>}
          <div className="feed">
            {events.map(event => (
              <article key={event.key}><i className={event.tone} /><div><strong>{event.title}</strong><p>{event.detail}</p></div></article>
            ))}
          </div>
        </article>
      </div>
    </>
  )
}
