import { useEffect, useState } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import { loadSnapshot, type Snapshot } from './api'
import { Shell } from './shell'
import { Home } from './pages/home'
import { ProductPage } from './pages/product'
import { AgentsPage, CatalogPage, IncidentsPage, MonitoringPage, SessionsPage, SettingsPage, SkillsPage, TasksPage, ToolsPage, UsagePage, WebhooksPage } from './pages/work'

export function App() {
  const [snap, setSnap] = useState<Snapshot | null>(null)
  const [error, setError] = useState('')
  const [scope, setScope] = useState(() => localStorage.getItem('jops-scope') || 'all')

  function reload() {
    loadSnapshot().then(setSnap).catch(err => setError(err instanceof Error ? err.message : 'Failed to load'))
  }

  useEffect(() => { reload() }, [])
  useEffect(() => { localStorage.setItem('jops-scope', scope) }, [scope])

  if (error) return <p className="empty" style={{ padding: 24 }}>{error}</p>
  if (!snap) return <p className="empty" style={{ padding: 24 }}>Loading Mission Control…</p>

  return (
    <BrowserRouter>
      <Shell snap={snap} scope={scope} setScope={setScope}>
        <Routes>
          <Route path="/" element={<Home snap={snap} reload={reload} />} />
          <Route path="/products/:id" element={<ProductPage snap={snap} reload={reload} />} />
          <Route path="/agents" element={<AgentsPage snap={snap} scope={scope} reload={reload} />} />
          <Route path="/skills" element={<SkillsPage snap={snap} reload={reload} />} />
          <Route path="/tools" element={<ToolsPage snap={snap} />} />
          <Route path="/catalog" element={<CatalogPage snap={snap} scope={scope} />} />
          <Route path="/webhooks" element={<WebhooksPage snap={snap} scope={scope} reload={reload} />} />
          <Route path="/incidents" element={<IncidentsPage snap={snap} scope={scope} />} />
          <Route path="/sessions" element={<SessionsPage snap={snap} scope={scope} reload={reload} />} />
          <Route path="/tasks" element={<TasksPage snap={snap} scope={scope} />} />
          <Route path="/monitoring" element={<MonitoringPage snap={snap} scope={scope} />} />
          <Route path="/usage" element={<UsagePage snap={snap} />} />
          <Route path="/settings" element={<SettingsPage snap={snap} scope={scope} reload={reload} />} />
        </Routes>
      </Shell>
    </BrowserRouter>
  )
}
