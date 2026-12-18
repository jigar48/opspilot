import type {
  EvalReport,
  IncidentRunDetail,
  IncidentRunSummary,
  MetricsOverview,
  RunbookDoc,
} from './types';

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    ...init,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => request<{ status: string; service: string; llm_mode: string }>('/health'),
  getMetrics: () => request<MetricsOverview>('/api/metrics'),
  listRuns: (status?: string) =>
    request<IncidentRunSummary[]>(status ? `/api/runs?status=${encodeURIComponent(status)}` : '/api/runs'),
  getRun: (id: string) => request<IncidentRunDetail>(`/api/runs/${id}`),
  getAwiTrace: (id: string) => request<Record<string, unknown>>(`/api/runs/${id}/awi-trace`),
  ingest: (
    payload: {
      source: string;
      title: string;
      service_name: string;
      payload: string;
      simulate_fault?: string | null;
    },
    idempotencyKey?: string,
  ) =>
    request<{ deduplicated: boolean; run: IncidentRunDetail }>('/api/webhooks/ingest', {
      method: 'POST',
      headers: idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : undefined,
      body: JSON.stringify(payload),
    }),
  approveRun: (id: string, reviewer: string, comment: string) =>
    request<IncidentRunDetail>(`/api/runs/${id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ reviewer, comment }),
    }),
  rejectRun: (id: string, reviewer: string, comment: string) =>
    request<IncidentRunDetail>(`/api/runs/${id}/reject`, {
      method: 'POST',
      body: JSON.stringify({ reviewer, comment }),
    }),
  replayRun: (id: string) =>
    request<IncidentRunDetail>(`/api/runs/${id}/replay`, {
      method: 'POST',
    }),
  runEvals: () => request<EvalReport>('/api/evals/run', { method: 'POST' }),
  latestEvals: () => request<EvalReport>('/api/evals/latest'),
  listRunbooks: () => request<RunbookDoc[]>('/api/runbooks'),
  resetDemo: () => request<{ status: string; seeded_runs: number }>('/api/demo/reset', { method: 'POST' }),
};
