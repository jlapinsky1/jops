import type { Snapshot } from './api'

export const STAGE_LABEL: Record<string, string> = {
  opened: 'Open',
  in_progress: 'In progress',
  pull_request: 'Pull request',
  deployed: 'Deployed',
  closed: 'Resolved',
}

export function stageLabel(stage: string) {
  return STAGE_LABEL[stage] || stage
}

export function resolutionView(raw: string | null | undefined): { title: string; text: string } | null {
  const value = (raw || '').trim()
  if (!value) return null
  const [kind, ...rest] = value.split('\n')
  const text = rest.join('\n').trim()
  if (kind === 'human' && text) return { title: 'What you need to do', text }
  if (kind === 'changed' && text) return { title: 'What changed', text }
  if (kind === 'closed' && text) return { title: 'What happened', text }
  return { title: 'What happened', text: value }
}

export function productName(snap: Snapshot, id: string) {
  return snap.products.find(product => product.id === id)?.name || id
}

export function inScope<T extends { app_id: string }>(rows: T[], scope: string) {
  if (scope === 'all') return rows
  return rows.filter(row => row.app_id === scope)
}

export type Activity = {
  key: string
  title: string
  detail: string
  product: string
  tone: 'purple' | 'green' | 'amber' | 'red'
}

export function activity(snap: Snapshot, scope: string): Activity[] {
  const events: Activity[] = []
  for (const issue of inScope(snap.issues, scope)) {
    events.push({
      key: `issue-${issue.id}`,
      title: issue.stage === 'closed' ? 'Issue resolved' : 'Issue opened',
      detail: resolutionView(issue.resolution)?.text.split('\n')[0] || issue.title,
      product: productName(snap, issue.app_id),
      tone: issue.stage === 'closed' ? 'green' : 'amber',
    })
  }
  const seenQa = new Set<string>()
  for (const run of inScope(snap.qa_runs, scope)) {
    const bucket = `${run.app_id}:${run.issue_id ?? run.id}`
    if (seenQa.has(bucket)) continue
    seenQa.add(bucket)
    events.push({
      key: `qa-${run.id}`,
      title: run.passed ? 'QA passed' : 'QA failed',
      detail: run.passed ? 'Suite passed' : 'Suite failed',
      product: productName(snap, run.app_id),
      tone: run.passed ? 'green' : 'red',
    })
  }
  for (const deploy of inScope(snap.deploys, scope)) {
    events.push({
      key: `deploy-${deploy.id}`,
      title: 'Deploy recorded',
      detail: `${deploy.target} · ${deploy.status}`,
      product: productName(snap, deploy.app_id),
      tone: 'purple',
    })
  }
  return events
}

export function unavailable(snap: Snapshot, key: string) {
  return snap.unavailable.find(item => item.key === key)
}
