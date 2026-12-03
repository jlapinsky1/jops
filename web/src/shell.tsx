import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useMemo, useState } from 'react'
import type { Snapshot } from './api'
import { productName } from './model'

const LINKS = [
  ['/', 'Overview'],
  ['/incidents', 'Incidents'],
  ['/agents', 'Agents'],
  ['/sessions', 'Sessions'],
  ['/tasks', 'Tasks'],
  ['/skills', 'Skills'],
  ['/tools', 'Tools'],
  ['/catalog', 'Watched steps'],
  ['/webhooks', 'Webhooks'],
  ['/monitoring', 'Monitoring'],
  ['/usage', 'Usage & Costs'],
  ['/settings', 'Settings'],
] as const

export function Shell({
  snap,
  scope,
  setScope,
  children,
}: {
  snap: Snapshot
  scope: string
  setScope: (scope: string) => void
  children: React.ReactNode
}) {
  const navigate = useNavigate()
  const location = useLocation()
  const [query, setQuery] = useState('')
  const open = snap.counts.open_issues
  const results = useMemo(() => search(snap, query), [snap, query])

  function chooseProduct(id: string) {
    setScope(id)
    if (location.pathname === '/incidents') return
    navigate(id === 'all' ? '/' : `/products/${id}`)
  }

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark">J</div>
          <div>
            <b>JOPS</b>
            <span>Mission Control</span>
          </div>
        </div>
        <nav className="nav">
          {LINKS.map(([to, label]) => (
            <NavLink key={to} to={to} end={to === '/'}>
              {label}
            </NavLink>
          ))}
        </nav>
        <div className="products">
          <div className="side-label">Products</div>
          <button className={`product-link ${scope === 'all' ? 'active' : ''}`} onClick={() => chooseProduct('all')}>
            All Products
          </button>
          {snap.products.map(product => (
            <button
              key={product.id}
              className={`product-link ${scope === product.id ? 'active' : ''}`}
              onClick={() => chooseProduct(product.id)}
            >
              <span className="mark">{product.name.slice(0, 1)}</span>
              {product.name}
              <i className={`dot ${product.health}`} />
            </button>
          ))}
        </div>
      </aside>
      <section className="main">
        <header className="topbar">
          <select className="selector" value={scope} onChange={event => chooseProduct(event.target.value)}>
            <option value="all">All Products</option>
            {snap.products.map(product => (
              <option key={product.id} value={product.id}>{product.name}</option>
            ))}
          </select>
          <div className="search">
            <input
              placeholder="Search products, agents, issues, or skills"
              value={query}
              onChange={event => setQuery(event.target.value)}
            />
            {query && (
              <div className="search-results">
                {results.length === 0 && <button type="button">Nothing stored matches that.</button>}
                {results.map(result => (
                  <button
                    key={result.to + result.label}
                    type="button"
                    onClick={() => { setQuery(''); navigate(result.to) }}
                  >
                    {result.label}
                    <small>{result.kind}</small>
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="top-meta">
            <span>{new Date().toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</span>
            <span className={`pill ${open ? 'attention' : ''}`}>{open ? `${open} open` : 'No open issues'}</span>
            <a className="user-chip" href="/auth/logout">Sign out</a>
          </div>
        </header>
        <div className="content">
          <div className="glow" />
          {children}
        </div>
      </section>
    </div>
  )
}

function search(snap: Snapshot, query: string) {
  const q = query.trim().toLowerCase()
  if (!q) return []
  const rows: { label: string; kind: string; to: string }[] = []
  for (const product of snap.products) {
    if (product.name.toLowerCase().includes(q)) rows.push({ label: product.name, kind: 'Product', to: `/products/${product.id}` })
  }
  for (const agent of snap.agents) {
    if (agent.name.toLowerCase().includes(q)) rows.push({ label: agent.name, kind: `Agent · ${productName(snap, agent.app_id)}`, to: '/agents' })
  }
  for (const issue of snap.issues) {
    if (`${issue.title} ${issue.email || ''}`.toLowerCase().includes(q)) {
      rows.push({ label: issue.title, kind: `Issue · ${productName(snap, issue.app_id)}`, to: '/incidents' })
    }
  }
  for (const skill of snap.skills) {
    if (skill.name.includes(q)) rows.push({ label: skill.name, kind: 'Skill', to: '/skills' })
  }
  for (const tool of snap.tools) {
    if (tool.name.includes(q)) rows.push({ label: tool.name, kind: 'Tool', to: '/tools' })
  }
  for (const hook of snap.webhooks) {
    if (hook.name.toLowerCase().includes(q)) rows.push({ label: hook.name, kind: 'Webhook', to: '/webhooks' })
  }
  return rows.slice(0, 8)
}
