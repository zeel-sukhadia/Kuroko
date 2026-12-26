// Platform-neutral API client and types (reusable by a future React Native client).
// Auth is an httpOnly session cookie set by the backend; no secrets live in the client.

export type TaskState =
  | "NEW" | "PLANNING" | "AWAITING_INPUT" | "AWAITING_APPROVAL" | "CALLING" | "CLARIFYING"
  | "VERIFYING" | "WAITING_RETRY" | "WAITING_FOLLOW_UP" | "COMPLETED" | "NEEDS_HUMAN_HELP"
  | "FAILED" | "CANCELLED";

export interface Me {
  id: string; email: string; display_name: string; language: string | null;
  approve_every_call: boolean; allow_auto_redial: boolean; timezone: string;
  quiet_start_hour: number | null; quiet_end_hour: number | null;
  guest?: boolean; token?: string;
}
export interface Meta {
  languages: Record<string, string>; telephony_mode: string; vapid_public_key: string | null;
  sarvam_ready: boolean; llm_mode: "sarvam" | "mock";
  models: { stt: string; tts: string; translate: string; llm: string; talk: string };
}
export interface Contact { id: string; name: string; phone: string; language: string | null; opted_out: boolean }
export interface InfoItem { key: string; description: string; question?: string | null; status: string; value: string | null; evidence: string | null; confidence: number | null }
export interface Turn { id: string; call_id: string; speaker: "agent" | "recipient"; text: string; language: string | null; intent: string | null; created_at: string }
export interface Approval { id: string; status: string; payload: Record<string, any>; reasons: string[]; created_at: string; decided_at: string | null }
export interface Call { id: string; mode: string; status: string; created_at: string; ended_at: string | null; failure_reason: string | null }
export interface TaskSummary {
  id: string; state: TaskState; goal: string | null; original_request: string; goal_for_requester: string | null;
  contact: { name: string | null; phone: string | null; status: string; id: string | null };
  requester_language: string; recipient_language: string | null; recipient_language_confirmed: boolean; next_action: string | null;
  status_detail: string | null; result_summary: string | null; follow_up_at: string | null;
  follow_up_reason: string | null; follow_up_authorized: boolean; follow_up_due: boolean;
  manual_takeover: boolean; created_at: string; updated_at: string;
}
export interface CallReport {
  calls: number; connected: number; last_status: string; started_at: string; ended_at: string; seconds: number;
  answers: { total: number; confirmed: number; estimate: number; open: number; skipped?: number };
  asked_again: number; read_back: boolean | null; lines: { kuroko: number; them: number };
  language: { start: string | null; end: string | null };
  confidence: number | null; timeline: Timeline | null;
}
export type Grade = "clear" | "approximate" | "unclear" | "talk";
export type MarkKind = "answer" | "asked_again" | "read_back" | "language";
/** How the last conversation unfolded. Times are seconds from the start of that call. */
export interface Timeline {
  call_id: string; seconds: number;
  parts: { turn: string; at: number; to: number; grade: Grade; confidence: number | null }[];
  marks: { kind: MarkKind; at: number; turn: string; note: string | null }[];
}
export interface Task extends TaskSummary {
  required_info: InfoItem[]; missing_inputs: string[]; risk_flags: string[]; pending_turn: boolean; report: CallReport | null;
  active_call: { id: string; mode: string } | null; calls: Call[]; turns: Turn[]; approvals: Approval[];
  events: { actor: string; kind: string; detail: Record<string, any>; at: string }[];
}
export interface Notice { id: string; task_id: string | null; kind: string; title: string; body: string; read: boolean; created_at: string }

export class ApiError extends Error {
  constructor(public status: number, message: string, public retryable = false) { super(message); }
}

const TOKEN_KEY = "kuroko_session_token";

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  const token = typeof localStorage !== "undefined" ? localStorage.getItem(TOKEN_KEY) : null;
  const headers: Record<string, string> = {};
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (!(body instanceof FormData) && body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  try {
    res = await fetch(`/api${path}`, {
      method, credentials: "same-origin",
      headers,
      body: body instanceof FormData ? body : body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "You're offline or the server can't be reached.", true);
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = (data as any).detail;
    const msg = typeof d === "string" ? d : Array.isArray(d) ? d.map((x: any) => x.msg).join("; ") : `Error ${res.status}`;
    if (res.status === 401 && typeof localStorage !== "undefined") {
      localStorage.removeItem(TOKEN_KEY);
    }
    throw new ApiError(res.status, msg, Boolean((data as any).retryable));
  }
  return data as T;
}

export interface LlmHealth { mode: string; model: string | null; model_available: boolean; detail: string | null; latency_ms?: number }

export const api = {
  meta: () => req<Meta>("GET", "/meta"),
  llmHealth: () => req<LlmHealth>("GET", "/llm/health"),
  me: () => req<Me>("GET", "/me"),
  register: async (email: string, password: string, display_name: string) => {
    const me = await req<Me>("POST", "/auth/register", { email, password, display_name });
    if (me.token && typeof localStorage !== "undefined") localStorage.setItem(TOKEN_KEY, me.token);
    return me;
  },
  login: async (email: string, password: string) => {
    const me = await req<Me>("POST", "/auth/login", { email, password });
    if (me.token && typeof localStorage !== "undefined") localStorage.setItem(TOKEN_KEY, me.token);
    return me;
  },
  /** A throwaway account, so anyone can try the app without signing up. */
  guest: async () => {
    const me = await req<Me>("POST", "/auth/guest");
    if (me.token && typeof localStorage !== "undefined") localStorage.setItem(TOKEN_KEY, me.token);
    return me;
  },
  logout: async () => {
    if (typeof localStorage !== "undefined") localStorage.removeItem(TOKEN_KEY);
    return req("POST", "/auth/logout");
  },
  updateMe: (p: Partial<Me>) => req<Me>("PATCH", "/me", p),

  contacts: () => req<Contact[]>("GET", "/contacts"),
  addContact: (c: { name: string; phone: string; language?: string | null }) => req<Contact>("POST", "/contacts", c),
  deleteContact: (id: string) => req("DELETE", `/contacts/${id}`),

  tasks: () => req<TaskSummary[]>("GET", "/tasks"),
  task: (id: string) => req<Task>("GET", `/tasks/${id}`),
  createTask: (b: { request: string; contact_id?: string; contact_name?: string; contact_phone?: string; recipient_language?: string; requester_language?: string }) =>
    req<Task>("POST", "/tasks", b),
  deleteTask: (id: string) => req("DELETE", `/tasks/${id}`),
  inputs: (id: string, b: { note?: string; contact_id?: string; contact_name?: string; contact_phone?: string; recipient_language?: string }) =>
    req<Task>("POST", `/tasks/${id}/inputs`, b),
  decide: (id: string, aid: string, b: { decision: "approve" | "reject" | "edit"; instruction?: string; contact_phone?: string }) =>
    req<Task>("POST", `/tasks/${id}/approvals/${aid}`, b),
  retry: (id: string) => req<Task>("POST", `/tasks/${id}/retry`),
  followUp: (id: string, decision: "call" | "dismiss") => req<Task>("POST", `/tasks/${id}/follow-up`, { decision }),
  authorizeFollowUp: (id: string, authorized: boolean) => req<Task>("POST", `/tasks/${id}/follow-up-authorization`, { authorized }),
  cancel: (id: string) => req<Task>("POST", `/tasks/${id}/cancel`),
  takeover: (id: string) => req<Task>("POST", `/tasks/${id}/takeover`),
  resolve: (id: string) => req<Task>("POST", `/tasks/${id}/resolve`),
  simReply: (id: string, call_id: string, text: string, idempotency_key: string) =>
    req<Task>("POST", `/tasks/${id}/sim/reply`, { call_id, text, idempotency_key }),
  simOutcome: (id: string, call_id: string, outcome: string) => req<Task>("POST", `/tasks/${id}/sim/outcome`, { call_id, outcome }),

  stt: (audio: Blob, language: string) => {
    const f = new FormData();
    f.append("audio", audio, "speech.wav");
    f.append("language", language);
    return req<{ transcript: string; empty: boolean }>("POST", "/stt", f);
  },
  turnAudioUrl: (id: string, turnId: string) => `/api/tasks/${id}/turns/${turnId}/audio`,
  summaryAudioUrl: (id: string) => `/api/tasks/${id}/summary/audio`,
  kurokoHelloUrl: (language: string) => `/api/kuroko/hello/${language}`,

  /** Rehearsal only: Sarvam 105B plays the person being called and returns their next line. */
  standInReply: (id: string) =>
    req<{ text: string; english: string; audio_mp3_b64: string | null }>("POST", `/tasks/${id}/stand-in/reply`),
  /** Lines translated into `target` (Mayura), shown under the original as subtitles. */
  subtitles: (texts: string[], target: string) => req<{ subtitles: string[] }>("POST", "/subtitles", { texts, target }),

  notifications: () => req<Notice[]>("GET", "/notifications"),
  markRead: () => req("POST", "/notifications/read"),
  subscribePush: (sub: PushSubscriptionJSON) => req("POST", "/push/subscribe", sub),
};

// Human-readable state labels — text, not color, carries meaning.
export const STATE_LABEL: Record<TaskState, string> = {
  NEW: "Preparing", PLANNING: "Preparing", AWAITING_INPUT: "Needs a detail", AWAITING_APPROVAL: "Ready to call",
  CALLING: "On the call", CLARIFYING: "On the call", VERIFYING: "Double-checking", WAITING_RETRY: "Didn't connect",
  WAITING_FOLLOW_UP: "Call back later", COMPLETED: "Done", NEEDS_HUMAN_HELP: "Needs you",
  FAILED: "Couldn't finish", CANCELLED: "Cancelled",
};
export const LIVE_STATES: TaskState[] = ["PLANNING", "CALLING", "CLARIFYING", "VERIFYING"];
export const FACT_LABEL: Record<string, string> = {
  confirmed: "Confirmed", estimate: "Estimate", uncertain: "Unclear", unanswered: "Not answered",
  refused: "Declined", unknown: "Not yet asked", skipped: "Not needed",
};
