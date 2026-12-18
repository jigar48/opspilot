export interface TraceStep {
  id: string;
  parent_step_id: string | null;
  step_type: string;
  name: string;
  status: string;
  input_summary: string;
  output_summary: string;
  error_code: string | null;
  error_message: string | null;
  model: string | null;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  duration_ms: number;
  started_at: string;
  ended_at: string;
}

export interface ApprovalDecision {
  id: string;
  decision: string;
  reviewer: string;
  comment: string;
  created_at: string;
}

export interface IncidentRunSummary {
  id: string;
  idempotency_key: string | null;
  source: string;
  title: string;
  service_name: string;
  status: string;
  severity: string;
  category: string;
  confidence: number;
  pii_findings_json: Record<string, number>;
  injection_flagged: boolean;
  model_used: string | null;
  fallback_triggered: boolean;
  cache_hit: boolean;
  total_tokens: number;
  total_cost_usd: number;
  latency_ms: number;
  retry_count: number;
  created_at: string;
  updated_at: string;
}

export interface IncidentRunDetail extends IncidentRunSummary {
  raw_payload_redacted: string;
  injection_reasons_json: string[];
  proposed_action_json: {
    action_type: string;
    risk_level: string;
    target: string;
    rationale: string;
    parameters?: Record<string, unknown>;
  } | null;
  cited_runbooks_json: { slug: string; title: string; score: number }[];
  resolution_summary: string | null;
  error_message: string | null;
  trace_steps: TraceStep[];
  approvals: ApprovalDecision[];
}

export interface MetricsOverview {
  total_runs: number;
  completed_runs: number;
  awaiting_approval_runs: number;
  dlq_runs: number;
  auto_resolved_rate: number;
  fallback_count: number;
  injection_blocked_count: number;
  pii_masked_total: number;
  total_cost_usd: number;
  avg_latency_ms: number;
  circuit_breakers: Record<
    string,
    { state: string; consecutive_failures: number; cooldown_remaining_s: number }
  >;
}

export interface EvalCaseResult {
  id: string;
  title: string;
  passed: boolean;
  expected_category: string;
  actual_category: string;
  expected_status: string;
  actual_status: string;
  fallback_triggered: boolean;
  cost_usd: number;
  latency_ms: number;
}

export interface EvalReport {
  generated_at?: string;
  status?: string;
  total_cases: number;
  passed_cases: number;
  pass_rate: number;
  category_accuracy: number;
  severity_accuracy: number;
  policy_gate_accuracy: number;
  pii_redaction_rate: number;
  injection_block_rate: number;
  fallback_recovery_rate: number;
  avg_cost_usd: number;
  p95_latency_ms: number;
  cases: EvalCaseResult[];
}

export interface RunbookDoc {
  id: string;
  slug: string;
  title: string;
  category: string;
  content: string;
  keywords_json: string[];
}
