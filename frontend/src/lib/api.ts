// API client + shared types (mirrors backend/app/schemas/api.py)

export interface SourceRef {
  resource_item_id: number;
  excerpt?: string;
  evidence?: Record<string, unknown>;
}

// Archetype payloads all carry source_refs plus their own fields; extra
// fields (like status_item's optional `state`) are allowed by design.
export interface ItemPayload {
  source_refs: SourceRef[];
  [key: string]: unknown;
}

export interface OutputItem {
  id: number;
  archetype: string;
  position: number;
  payload: ItemPayload;
  verification_status: string;
  verifier_note: string | null;
}

export interface Manifest {
  agent_id: string;
  display_name: string;
  description: string;
  required_resource_tags: string[];
  optional_upstream_agents: string[];
  output_archetype: string;
  trigger: string;
  cacheable: boolean;
  dashboard_widget: boolean;
  // The tools the agent's tool loop may run (empty for agents that call none).
  tools: string[];
}

export interface AgentRun {
  id: number;
  agent_id: string;
  status: string;
  trigger: string;
  from_cache: boolean;
  reused_run_id: number | null;
  verification_summary: {
    items_total: number;
    items_dropped: number;
    notes: string[];
    // What an agent chose to record about its run (see docs/harness.md).
    agent_details?: Record<string, unknown>;
  } | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface AgentListing {
  manifest: Manifest;
  latest_run: AgentRun | null;
  stale: boolean;
}

export interface AgentOutput {
  run: AgentRun | null;
  items: OutputItem[];
}

// One row of a run's tool-call trace (GET /api/runs/{id}/tool-calls). `status`
// is ok | not_allowed | refused | error; `result_preview` is raw repository text.
export interface ToolCall {
  id: number;
  step: number;
  name: string;
  args: Record<string, unknown>;
  status: string;
  result_preview: string;
  created_at: string;
}

export interface DashboardCard {
  manifest: Manifest;
  run: AgentRun | null;
  items: OutputItem[];
  stale: boolean;
}

export interface ResourceItem {
  id: number;
  path: string;
  title: string;
  tags: string[];
  meta: Record<string, unknown>;
  content_preview: string;
}

export interface Resource {
  id: number;
  kind: string;
  locator: string;
  title: string;
  discovered_from_id: number | null;
  credential_ref: string | null;
  ingest_status: string;
  ingest_error: string | null;
  created_at: string;
  items: ResourceItem[];
}

export interface CredentialStatus {
  credential_ref: string;
  configured: boolean;
  updated_at: string | null;
}

export interface CostSummary {
  total_cost_usd: number;
  total_calls: number;
  by_purpose: Record<string, number>;
  by_agent: {
    agent_id: string;
    calls: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
  }[];
  runs_requested: number;
  runs_from_cache: number;
}

export interface ResourceItemFull {
  id: number;
  resource_id: number;
  title: string;
  path: string;
  locator: string;
  kind: string;
  tags: string[];
  meta: Record<string, unknown>;
  content: string;
}

// ── Quiz attempts (mirrors backend/app/schemas/quiz.py) ──

export interface QuizCitation {
  resource_item_id: number;
  excerpt: string | null;
}

export interface QuizQuestionReview {
  correct_index: number;
  student_answer_index: number | null;
  is_correct: boolean;
  source_refs: QuizCitation[];
}

export interface QuizQuestion {
  id: number;
  question: string;
  choices: string[];
  topic: string;
  // null until the attempt is submitted
  review: QuizQuestionReview | null;
}

export interface QuizAttempt {
  id: number;
  raw_request: string;
  created_at: string;
  completed_at: string | null;
  score: number | null;
  total: number;
  requested: number | null;
  notes: string[];
  scope_label: string | null;
  agent_run_id: number | null;
  questions: QuizQuestion[];
  topics: { topic: string; correct: number; total: number }[];
}

export interface QuizAttemptSummary {
  id: number;
  raw_request: string;
  created_at: string;
  completed_at: string | null;
  score: number | null;
  total: number;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${body}`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  tags: () => request<string[]>("/api/tags"),
  resources: () => request<Resource[]>("/api/resources"),
  createResource: (body: {
    kind: string;
    locator: string;
    title?: string;
    credential_ref?: string;
  }) => request<Resource>("/api/resources", { method: "POST", body: JSON.stringify(body) }),
  // File-picker path: uploads picked files (or a whole picked folder) and
  // registers them as one `file` resource.
  uploadResource: async (files: File[], title: string) => {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    form.append(
      "relative_paths",
      JSON.stringify(
        files.map((f) => (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name),
      ),
    );
    form.append("title", title);
    const response = await fetch("/api/resources/upload", { method: "POST", body: form });
    if (!response.ok) {
      throw new Error(`${response.status} ${response.statusText}: ${await response.text()}`);
    }
    return response.json() as Promise<Resource>;
  },
  deleteResource: (id: number) =>
    request<void>(`/api/resources/${id}`, { method: "DELETE" }),
  reingestResource: (id: number) =>
    request<Resource>(`/api/resources/${id}/reingest`, { method: "POST" }),
  bulkUpdateTags: (resourceId: number, pathPrefix: string, tags: string[]) =>
    request<Resource>(`/api/resources/${resourceId}/bulk-tags`, {
      method: "PUT",
      body: JSON.stringify({ path_prefix: pathPrefix, tags }),
    }),
  // `meta` replaces the item's whole metadata, so send the merged object.
  updateItemTags: (itemId: number, tags: string[], meta?: Record<string, unknown>) =>
    request<ResourceItem>(`/api/resource-items/${itemId}/tags`, {
      method: "PUT",
      body: JSON.stringify(meta === undefined ? { tags } : { tags, meta }),
    }),
  resourceItem: (id: number) => request<ResourceItemFull>(`/api/resource-items/${id}`),
  dashboard: () => request<DashboardCard[]>("/api/dashboard"),
  agents: () => request<AgentListing[]>("/api/agents"),
  agentOutput: (agentId: string) => request<AgentOutput>(`/api/agents/${agentId}/output`),
  triggerRun: (agentId: string, payload?: Record<string, unknown>, force = false) =>
    request<AgentRun>(`/api/agents/${agentId}/runs`, {
      method: "POST",
      body: JSON.stringify({ payload: payload ?? null, force }),
    }),
  run: (runId: number) => request<AgentRun>(`/api/runs/${runId}`),
  toolCalls: (runId: number) => request<ToolCall[]>(`/api/runs/${runId}/tool-calls`),
  // Quiz: generating goes through triggerRun("quiz_agent", { text }); these
  // take, score and review the result.
  startQuizAttempt: (runId: number) =>
    request<QuizAttempt>("/api/quiz/attempts", {
      method: "POST",
      body: JSON.stringify({ run_id: runId }),
    }),
  quizAttempts: () => request<QuizAttemptSummary[]>("/api/quiz/attempts"),
  quizAttempt: (id: number) => request<QuizAttempt>(`/api/quiz/attempts/${id}`),
  submitQuizAttempt: (
    id: number,
    answers: { question_id: number; choice_index: number | null }[],
  ) =>
    request<QuizAttempt>(`/api/quiz/attempts/${id}/submit`, {
      method: "POST",
      body: JSON.stringify({ answers }),
    }),
  costs: () => request<CostSummary>("/api/costs/summary"),
  // The GitLab PAT is write-only: the API reports whether one is stored,
  // never the token itself.
  credentialStatus: () => request<CredentialStatus>("/api/credentials/gitlab-pat"),
  saveCredential: (token: string) =>
    request<CredentialStatus>("/api/credentials/gitlab-pat", {
      method: "PUT",
      body: JSON.stringify({ token }),
    }),
  deleteCredential: () =>
    request<CredentialStatus>("/api/credentials/gitlab-pat", { method: "DELETE" }),
};
