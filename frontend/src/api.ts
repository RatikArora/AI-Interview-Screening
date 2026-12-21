/**
 * Every call this app makes, in one file.
 *
 * The shapes below mirror the response models in the backend routers; they are
 * hand-written rather than generated because there are a dozen of them and a
 * codegen step would be the larger thing to maintain. If a call starts failing
 * to typecheck against reality, the router changed and this file should too.
 */

export class ApiError extends Error {
  constructor(
    readonly status: number,
    /** The backend's own prose, written to be shown to whoever hit this. */
    readonly detail: string,
  ) {
    super(detail);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    // The recruiter session is an httponly cookie; the candidate carries a
    // token in the body instead and never gets one.
    credentials: "same-origin",
    // Only for JSON. A FormData body must be left alone so the browser can set
    // multipart/form-data with its own boundary — declaring JSON over it makes
    // every file upload a 422.
    headers: typeof init?.body === "string" ? { "content-type": "application/json" } : undefined,
    ...init,
  });

  if (!response.ok) {
    throw new ApiError(response.status, await readError(response));
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

/**
 * The message to show for a failed response.
 *
 * Two envelopes reach here. handle_app_error returns {code, message} with
 * prose written for whoever hit it. FastAPI's own request validation never
 * reaches that handler and returns {detail: [{loc, msg, ...}]} — an array of
 * objects, which is not a string and must never be handed to React as one.
 */
async function readError(response: Response): Promise<string> {
  const fallback = `Something went wrong (${response.status}).`;
  try {
    const body: unknown = await response.json();
    if (typeof body !== "object" || body === null) return fallback;
    const { message, detail } = body as { message?: unknown; detail?: unknown };
    if (typeof message === "string") return message;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      // Each entry carries `loc` as ["body", "<field>"]. Without the field
      // name the message is unusable — "String should have at least 200
      // characters" next to a résumé that read 2,461 of them reads as a bug in
      // the parser, when the short field was the job description.
      const messages = detail
        .map((item) => {
          if (typeof item !== "object" || item === null) return null;
          const { msg, loc } = item as { msg?: unknown; loc?: unknown };
          if (typeof msg !== "string") return null;
          const field = Array.isArray(loc) ? loc[loc.length - 1] : null;
          return typeof field === "string" && field !== "body"
            ? `${field.replace(/_/g, " ")}: ${msg}`
            : msg;
        })
        .filter((msg): msg is string => msg !== null);
      if (messages.length) return messages.join("; ");
    }
    return fallback;
  } catch {
    return fallback;
  }
}

const post = <T>(path: string, body?: unknown): Promise<T> =>
  call<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

// --- candidate ---------------------------------------------------------------

export interface InterviewStatus {
  candidate_name: string;
  role_title: string;
  scheduled_minutes: number;
  consent_granted: boolean;
  consent_declined: boolean;
  in_progress: boolean;
  retention_days: number;
}

export interface ConsentTerms {
  version: string;
  headline: string;
  points: string[];
}

export interface JoinResponse {
  livekit_url: string;
  token: string;
  room: string;
  candidate_name: string;
  role_title: string;
  scheduled_minutes: number;
}

export const candidate = {
  status: (token: string) =>
    call<InterviewStatus>(`/interview/status?token=${encodeURIComponent(token)}`),
  consentTerms: () => call<ConsentTerms>("/interview/consent"),
  accept: (token: string, version: string) =>
    post<{ granted_at: string; version: string }>("/interview/consent", {
      token,
      version,
      accepted: true,
    }),
  decline: (token: string, version: string) =>
    post<never>("/interview/consent", { token, version, accepted: false }),
  join: (token: string) => post<JoinResponse>("/interview/join", { token }),
  /** Fire-and-forget: reporting a problem must never be able to cause one. */
  reportIssue: async (token: string, kind: string, message: string): Promise<void> => {
    try {
      await post<void>("/interview/issue", { token, kind, message });
    } catch {
      /* swallowed on purpose */
    }
  },
  requestRecordingCopy: (token: string) =>
    post<{ status: string; message: string }>("/interview/recording-copy", { token }),
};

// --- recruiter ---------------------------------------------------------------

export interface Recruiter {
  id: string;
  email: string;
  full_name: string;
}

/**
 * How complete and how substantiated an interview is — never how good the
 * candidate was. The backend refuses to produce a quality score or a ranking
 * (see the enforced constraint in schemas/report.py); this exists so a
 * recruiter can tell "worth reading first" from "the interview never finished",
 * which are otherwise indistinguishable in a list.
 */
export interface InterviewCoverage {
  competencies: number;
  assessed: number;
  strong: number;
  completeness?: number | null;
  substantiation?: number | null;
}

export interface InterviewListItem {
  interview_id: string;
  candidate_name: string;
  candidate_email: string;
  meta: string;
  stage: string;
  role_title: string;
  role_id: string;
  created_at: string;
  invite_sent: boolean;
  error?: string | null;
  coverage?: InterviewCoverage | null;
}

export interface InterviewPage {
  items: InterviewListItem[];
  total: number;
}

export interface SpendLine {
  purpose: string;
  calls: number;
  cost_usd: number;
}

export interface InterviewSpend {
  total_usd: number;
  calls: number;
  by_purpose: SpendLine[];
}

/** What the candidate's browser observed. Facts, not a verdict — see Attention
 *  in the recruiter router for why none of it is scored. */
export interface Attention {
  focus_lost_count: number;
  focus_lost_seconds: number;
  longest_pause_seconds: number;
  longest_pause_question_id: string | null;
}

export interface InterviewDetail {
  interview_id: string;
  candidate_name: string;
  role_title: string;
  status: string;
  scheduled_minutes: number;
  sections: number;
  questions: number;
  competencies_total: number;
  competencies_covered: number;
  competencies_uncovered: string[];
  preparation_error?: string | null;
  analysis_error?: string | null;
  invite_sent: boolean;
  invite_consumed_at?: string | null;
  spend: InterviewSpend;
  attention: Attention;
}

export interface InviteMinted {
  interview_id: string;
  invite_url: string;
  expires_at: string;
  email_subject: string;
  email_body: string;
}

export interface ExtractedDocument {
  filename: string;
  characters: number;
  text: string;
}

export interface RecordingSegment {
  key: string;
  url: string;
}

export interface Recordings {
  interview_id: string;
  expires_in_seconds: number;
  segments: RecordingSegment[];
}

export interface TranscriptTurn {
  id: string;
  speaker: string;
  kind: string;
  text: string;
  start_ms: number;
}

export interface Transcript {
  interview_id: string;
  duration_seconds: number;
  turns: TranscriptTurn[];
}

/** A quote from the transcript, with the turn it came from so the report can
 *  never assert something the conversation did not contain. */
export interface Evidence {
  turn_id: string;
  quote: string;
  start_ms: number;
}

export interface ReportCompetency {
  competency_id: string;
  competency_name: string;
  level: string;
  confidence: string;
  summary: string;
  evidence: Evidence[];
}

export interface Report {
  executive_summary: string;
  highlights: { headline: string; why_it_matters: string; evidence: Evidence[] }[];
  competencies: ReportCompetency[];
  communication: { structure: string; clarity: string; concision: string } | null;
  not_assessed: { competency_id: string; reason: string }[];
  recommended_probes: string[];
  /** "standard" (the automatic pass) or "deep" (the orchestrated re-run). */
  kind?: "standard" | "deep";
  cost_usd?: number;
  generated_at?: string;
}

export interface CopyRequest {
  interview_id: string;
  requested_at: string;
  candidate_name: string;
  candidate_email: string;
}

export interface RoleSummary {
  id: string;
  title: string;
  department?: string | null;
  location?: string | null;
  source: string;
  is_open: boolean;
  /** Its competency structure is already parsed, so the next interview for it
   *  skips that work entirely. */
  prepared: boolean;
  interviews: number;
}

export interface NewInterview {
  candidate_name: string;
  candidate_email: string;
  resume_text: string;
  /** Pick from the registry, or paste `role_title` + `job_description`. */
  role_id?: string;
  role_title?: string;
  job_description?: string;
  github_url?: string;
  scheduled_minutes: number;
  recruiter_notes?: string;
  difficulty?: "easy" | "standard" | "hard" | "expert";
  focus_areas?: string[];
}

export const auth = {
  me: () => call<Recruiter>("/auth/me"),
  mode: () => call<{ google: boolean; domain: string }>("/auth/mode"),
  logout: () => post<{ signed_out: boolean }>("/auth/logout"),
};

export interface PipelineStage {
  status: string;
  label: string;
  count: number;
}

export interface OpsFailure {
  interview_id: string;
  candidate_name: string;
  role_title: string;
  /** "preparation" | "analysis" | "abandoned" */
  kind: string;
  error: string;
  at: string;
}

export interface ModelStat {
  model: string;
  purpose: string;
  prompt_version: string;
  calls: number;
  errors: number;
  p50_ms: number;
  p95_ms: number;
  avg_attempts: number;
  cost_usd: number;
}

export interface CostSlice {
  key: string;
  cost_usd: number;
  calls: number;
}

export interface AgentCrash {
  interview_id: string;
  candidate_name: string;
  phase: string;
  error_type: string;
  error: string;
  at: string;
}

export interface OpsOverview {
  since: string;
  days: number;
  pipeline: PipelineStage[];
  failures: OpsFailure[];
  crashes: AgentCrash[];
  models: ModelStat[];
  cost_by_purpose: CostSlice[];
  total_cost_usd: number;
  llm_calls: number;
  llm_errors: number;
}

export interface LLMErrorRow {
  purpose: string;
  model: string;
  prompt_version: string;
  attempts: number;
  error: string;
  at: string;
}

export interface ProviderStatus {
  name: string;
  state: "ok" | "failing" | "not_configured";
  detail: string;
}

export interface IssueGroup {
  kind: string;
  title: string;
  severity: "error" | "warning";
  source: "backend" | "agent" | "browser";
  message: string;
  count: number;
  first_seen: string;
  last_seen: string;
  interview_id: string | null;
}

export interface ListParams {
  limit?: number;
  offset?: number;
  status?: string;
  role_id?: string;
  search?: string;
  sort?: "recent" | "coverage";
}

export const recruiter = {
  list: (params: ListParams = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== undefined && value !== "") query.set(key, String(value));
    }
    const suffix = query.size ? `?${query}` : "";
    return call<InterviewPage>(`/recruiter/interviews${suffix}`);
  },
  detail: (id: string) => call<InterviewDetail>(`/recruiter/interviews/${id}`),
  create: (body: NewInterview) => post<InterviewDetail>("/recruiter/interviews", body),
  /** 404s until analysis has written one, which is a normal state, not an error. */
  report: (id: string) => call<Report>(`/recruiter/interviews/${id}/report`),
  /** Every report this interview has — the standard pass, and the deep one once run. */
  reports: (id: string) => call<Report[]>(`/recruiter/interviews/${id}/reports`),
  /** Queues the orchestrated re-analysis; only valid once the standard report exists. */
  deepAnalyse: (id: string) =>
    post<{ interview_id: string; status: string }>(`/recruiter/interviews/${id}/analyse/deep`, {}),
  roles: () => call<RoleSummary[]>("/recruiter/roles"),
  addRole: (body: { title: string; job_description: string; department?: string }) =>
    post<RoleSummary>("/recruiter/roles", body),
  importRoles: () => post<{ added: number; updated: number }>("/recruiter/roles/import"),
  invite: (id: string) => post<InviteMinted>(`/recruiter/interviews/${id}/invite`),
  retryPreparation: (id: string) =>
    post<InterviewDetail>(`/recruiter/interviews/${id}/prepare`),
  retryAnalysis: (id: string) => post<InterviewDetail>(`/recruiter/interviews/${id}/analyse`),
  recordings: (id: string) => call<Recordings>(`/recruiter/interviews/${id}/recordings`),
  transcript: (id: string) => call<Transcript>(`/recruiter/interviews/${id}/transcript`),
  extract: async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return call<ExtractedDocument>("/recruiter/documents/extract", {
      method: "POST",
      body: form,
    });
  },
  copyRequests: () => call<CopyRequest[]>("/recruiter/copy-requests"),
  markCopySent: (id: string) => post<void>(`/recruiter/copy-requests/${id}/sent`),
  ops: (days: number) => call<OpsOverview>(`/recruiter/ops?days=${days}`),
  opsLlmErrors: (days: number) => call<LLMErrorRow[]>(`/recruiter/ops/llm-errors?days=${days}`),
  opsIssues: (days: number) => call<IssueGroup[]>(`/recruiter/ops/issues?days=${days}`),
  opsProviders: (refresh = false) =>
    call<ProviderStatus[]>(`/recruiter/ops/providers${refresh ? "?refresh=true" : ""}`),
  reportIssue: (kind: string, message: string) =>
    post<void>("/recruiter/ops/issues/report", { kind, message }),
};
