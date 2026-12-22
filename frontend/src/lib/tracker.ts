// The Assignment Tracker's logic, with no React and no fetch (docs/plan-assignment-tracker.md).
//
// Everything that is easy to get wrong lives here so it can be tested with Node
// alone: which state the page is in, which cards are real and which items were
// lost, what an old status looks like, whether Check now is enabled. (Marking text from a repository is in
// lib/text.ts.) Only `import type` from other modules
// (erased at run time), so Node can run this file directly.

import type { AgentListing, AgentOutput, AgentRun, OutputItem, SourceRef, ToolCall } from "./api";

export const AGENT_ID = "repo_progress_agent";

export const POLL_MS = 1500;
/** A run still `queued` this long after the click releases the button. */
export const QUEUED_RELEASE_MS = 45_000;
/** The harness's job limit; past it a run "may have stopped" (a hint, gates nothing). */
export const JOB_LIMIT_MS = 30 * 60_000;
/** The page stops following its own run after this long. */
export const LOCK_CAP_MS = 35 * 60_000;
const DAY_MS = 86_400_000;

const IN_FLIGHT = new Set(["queued", "running", "verifying"]);
export const isInFlightStatus = (status: string): boolean => IN_FLIGHT.has(status);
export const isTerminalStatus = (status: string): boolean =>
  status === "succeeded" || status === "failed";

// ── Small, defensive readers ────────────────────────────────────────────────

type Rec = Record<string, unknown>;
const isRec = (x: unknown): x is Rec => typeof x === "object" && x !== null && !Array.isArray(x);
const str = (x: unknown): string | undefined => (typeof x === "string" ? x : undefined);
const num = (x: unknown): number | undefined =>
  typeof x === "number" && Number.isFinite(x) ? x : undefined;
const bool = (x: unknown): boolean | undefined => (typeof x === "boolean" ? x : undefined);
const strs = (x: unknown): string[] =>
  Array.isArray(x) ? x.filter((v): v is string => typeof v === "string") : [];
const nums = (x: unknown): number[] =>
  Array.isArray(x) ? x.filter((v): v is number => typeof v === "number" && Number.isFinite(v)) : [];

// ── Time ────────────────────────────────────────────────────────────────────

/** Server timestamps carry no zone and are taken as UTC (as pages/Quiz.tsx does).
 *  `new Date("2026-11-08T12:00:00")` would read them as local time. NaN if unreadable. */
export function parseServerTime(timestamp: string): number {
  const utc = /(Z|[+-]\d\d:?\d\d)$/.test(timestamp) ? timestamp : timestamp + "Z";
  return Date.parse(utc);
}

/** Whole UTC days from a `YYYY-MM-DD` date (the server's `as_of`) to `now`; null if
 *  the date cannot be read. Compared in UTC, not the browser's local date, which would
 *  show a false "old" warning east of UTC. */
export function daysOld(asOf: string, now: number): number | null {
  const match = /^(\d{4})-(\d\d)-(\d\d)/.exec(asOf);
  if (!match) return null;
  const then = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  if (!Number.isFinite(then)) return null;
  const today = Math.floor(now / DAY_MS) * DAY_MS;
  return Math.round((today - then) / DAY_MS);
}

// ── Evidence ────────────────────────────────────────────────────────────────

export interface CommitEvidence {
  line: string;
  changed: string[];
  via?: string;
}
export interface QuoteEvidence {
  path: string;
  text: string;
}
export interface RepoEvidence {
  repo?: number;
  asOf?: string;
  due?: string;
  daysLeft?: number;
  window?: [string, string];
  ref?: string;
  headSha?: string;
  refreshed?: boolean;
  log?: {
    returned?: number;
    commitCount?: number;
    oldest?: string;
    newest?: string;
    coversWindow?: boolean;
    commitsInWindow?: number;
  };
  files?: { listed?: number; truncated?: boolean };
  commits: CommitEvidence[];
  quotes: QuoteEvidence[];
  toolSteps: number[];
  downgraded?: { proposed?: string; reason?: string };
}

function readEvidence(raw: Rec): RepoEvidence {
  const log = isRec(raw.log) ? raw.log : undefined;
  const files = isRec(raw.files) ? raw.files : undefined;
  const downgraded = isRec(raw.downgraded) ? raw.downgraded : undefined;
  const window = Array.isArray(raw.window) ? strs(raw.window) : [];
  return {
    repo: num(raw.repo),
    asOf: str(raw.as_of),
    due: str(raw.due),
    daysLeft: num(raw.days_left),
    window: window.length === 2 ? [window[0], window[1]] : undefined,
    ref: str(raw.ref),
    headSha: str(raw.head_sha),
    refreshed: bool(raw.refreshed),
    log: log && {
      returned: num(log.returned),
      commitCount: num(log.commit_count),
      oldest: str(log.oldest),
      newest: str(log.newest),
      coversWindow: bool(log.covers_window),
      commitsInWindow: num(log.commits_in_window),
    },
    files: files && { listed: num(files.listed), truncated: bool(files.truncated) },
    commits: (Array.isArray(raw.commits) ? raw.commits : []).filter(isRec).flatMap((c) => {
      const line = str(c.line);
      return line === undefined ? [] : [{ line, changed: strs(c.changed), via: str(c.via) }];
    }),
    quotes: (Array.isArray(raw.quotes) ? raw.quotes : []).filter(isRec).flatMap((q) => {
      const path = str(q.path);
      const text = str(q.text);
      return path === undefined || text === undefined ? [] : [{ path, text }];
    }),
    toolSteps: nums(raw.tool_steps),
    downgraded: downgraded && { proposed: str(downgraded.proposed), reason: str(downgraded.reason) },
  };
}

/** Every `source_refs[].evidence` of an item, typed and defensive: fields are
 *  optional, wrong types are ignored, nothing here throws. */
export function evidenceOf(payload: unknown): RepoEvidence[] {
  if (!isRec(payload) || !Array.isArray(payload.source_refs)) return [];
  return payload.source_refs.filter(isRec).flatMap((ref) =>
    isRec(ref.evidence) ? [readEvidence(ref.evidence)] : [],
  );
}

/** The Deadline item's own refs (an excerpt and no evidence): the only refs given
 *  to the shared SourceRefs component, so repository evidence never goes through it. */
export function deadlineRefsOf(payload: unknown): SourceRef[] {
  if (!isRec(payload) || !Array.isArray(payload.source_refs)) return [];
  return payload.source_refs.filter(isRec).flatMap((ref) => {
    const id = num(ref.resource_item_id);
    const excerpt = str(ref.excerpt);
    return id === undefined || excerpt === undefined || isRec(ref.evidence)
      ? []
      : [{ resource_item_id: id, excerpt }];
  });
}

/** What the card says about time, as of the run (never recomputed from today). */
export function dueText(daysLeft: number | undefined): string | null {
  if (daysLeft === undefined) return null;
  if (daysLeft < 0) return "past due, judged up to the due date";
  if (daysLeft === 0) return "due that day";
  return daysLeft === 1 ? "1 day left" : `${daysLeft} days left`;
}

// ── Rows: cards, and the items that are not cards ───────────────────────────

export interface Card {
  kind: "card";
  position: number;
  item: OutputItem;
  label: string;
  detail: string;
  /** null for the "Repository activity" report, which has no state. */
  state: string | null;
  evidence: RepoEvidence[];
  deadlineRefs: SourceRef[];
  /** The union of every ref's `tool_steps`. */
  toolSteps: number[];
  notRefreshed: boolean;
  asOf?: string;
  daysLeft?: number;
}
export interface LostRow {
  kind: "lost";
  position: number;
  /** The agent's label for it only when the run's `reported` lines up with `items_total`. */
  label: string;
}
export type Row = Card | LostRow;

export interface Rows {
  rows: Row[];
  total: number;
  lost: number;
  /** Labels of what the model classified as not repository work (unchecked). */
  notRepoWork: string[];
}

const detailsOf = (run: AgentRun | null): Rec => {
  const details = run?.verification_summary?.agent_details;
  return isRec(details) ? details : {};
};

function reportedLabels(run: AgentRun | null): string[] | null {
  const reported = detailsOf(run).reported;
  if (!Array.isArray(reported)) return null;
  return reported.map((r) => (isRec(r) && typeof r.label === "string" ? r.label : ""));
}

/** Positions 0..N-1, where N is what the run says it emitted. A verified item is a
 *  card; anything else was lost. A lost item shows its label and nothing more: not a
 *  state (an unverified status must not reach the UI; `reported[i].state` is the
 *  agent's after-downgrade value anyway) and not the judge's reason. */
export function buildRows(output: AgentOutput | null): Rows {
  const run = output?.run ?? null;
  const items = output?.items ?? [];
  const byPosition = new Map<number, OutputItem>();
  for (const item of items) byPosition.set(item.position, item);
  const highest = items.reduce((m, i) => Math.max(m, i.position + 1), 0);
  const reported = reportedLabels(run);
  const declared = run?.verification_summary?.items_total;
  const total = Math.max(
    typeof declared === "number" ? declared : Math.max(reported?.length ?? 0, highest),
    highest,
  );
  const aligned = reported !== null && reported.length === total;
  const rows: Row[] = [];
  for (let position = 0; position < total; position++) {
    const item = byPosition.get(position);
    if (item === undefined) {
      const label = aligned && reported[position] ? reported[position] : `item ${position + 1} of ${total}`;
      rows.push({ kind: "lost", position, label });
      continue;
    }
    const payload = item.payload;
    const evidence = evidenceOf(payload);
    const state = str(payload.state);
    const steps = new Set<number>();
    for (const e of evidence) for (const s of e.toolSteps) steps.add(s);
    const first = evidence.find((e) => e.asOf !== undefined || e.daysLeft !== undefined);
    rows.push({
      kind: "card",
      position,
      item,
      label: str(payload.label) ?? `item ${position + 1} of ${total}`,
      detail: str(payload.detail) ?? "",
      state: state ?? null,
      evidence,
      deadlineRefs: deadlineRefsOf(payload),
      toolSteps: [...steps].sort((a, b) => a - b),
      notRefreshed: evidence.some((e) => e.refreshed === false),
      asOf: first?.asOf,
      daysLeft: first?.daysLeft,
    });
  }
  const lost = rows.filter((r) => r.kind === "lost").length;
  return { rows, total, lost, notRepoWork: strs(detailsOf(run).not_repo_work) };
}

/** Where a card's tool calls are: the rows its refs name (the union of their
 *  `tool_steps`), in trace order, and the rest. Steps that are not in the trace are ignored. */
export function traceRowsFor(calls: ToolCall[], steps: number[]): { cited: ToolCall[]; rest: ToolCall[] } {
  const wanted = new Set(steps);
  const ordered = [...calls].sort((a, b) => a.step - b.step || a.id - b.id);
  return {
    cited: ordered.filter((c) => wanted.has(c.step)),
    rest: ordered.filter((c) => !wanted.has(c.step)),
  };
}

// ── The page's state ────────────────────────────────────────────────────────

/** A check started from this tab. `posting`: the click has not got a run id back
 *  yet. `polling`: the run is being followed (`status` is the latest poll). */
export type LocalRun =
  | { phase: "posting" }
  | { phase: "polling"; id: number; startedAt: number; status: string };

export interface ViewInputs {
  /** null: not fetched yet. "missing": /agents answered and does not list the agent. */
  listing: AgentListing | "missing" | null;
  output: AgentOutput | null;
  listingError: string | null;
  outputError: string | null;
  /** The last output that loaded, kept apart from a failed fetch. */
  lastGood: AgentOutput | null;
  /** How many cards this page showed earlier in the session. */
  previousCount: number;
  /** Whether the page has already reloaded once for an out-of-step pair. */
  reloadedForMismatch: boolean;
  local: LocalRun | null;
  now: number;
}

export type Phase =
  | "loading"
  | "load_error"
  | "not_installed"
  | "never_run"
  | "in_flight"
  | "failed"
  | "unknown_status"
  | "out_of_step"
  | "current";

export interface Banner {
  id: string;
  tone: "error" | "warn" | "info";
  /** May hold outside text (a run's error, a note). It is left raw: the page marks
   *  dangerous characters once, as styled elements, in <Text>. Flattening it here
   *  would turn a real marker into plain characters that a repository file could also type. */
  text: string;
}

export interface View {
  phase: Phase;
  /** What the cards are: this run's, an earlier check's, or possibly old. */
  cardsAre: "current" | "previous" | "maybe-old" | "could-not-refresh" | "none";
  rows: Row[];
  total: number;
  lost: number;
  notRepoWork: string[];
  banners: Banner[];
  /** Check now: false only while this tab's own run is posting or running. */
  checkEnabled: boolean;
  /** True when this tab's run has been `queued` past the release time. */
  waitingForWorker: boolean;
  /** Reload once more (an out-of-step pair seen for the first time). */
  needsReload: boolean;
  /** Runs whose traces to show: the displayed output's run, and a failed latest run. */
  traceRunIds: number[];
  /** `finished_at` of the displayed output's run, never of a newer failed one. */
  lastCheck: number | null;
  /** The body has nothing to list: "Nothing to show" or "N of N could not be verified". */
  empty: "none" | "nothing" | "all-lost";
}

const minutes = (ms: number) => Math.max(0, Math.round(ms / 60_000));

/** Whether this tab's own run still locks Check now. The lock covers the POST, then
 *  a run that is `running` or `verifying`; a run still `queued` 45 s after the click
 *  releases it (a worker that is down must not lock the button), and nothing holds it
 *  past 35 minutes. */
export function localLock(local: LocalRun | null, now: number): { locked: boolean; waiting: boolean } {
  if (local === null) return { locked: false, waiting: false };
  if (local.phase === "posting") return { locked: true, waiting: false };
  if (isTerminalStatus(local.status)) return { locked: false, waiting: false };
  const age = now - local.startedAt;
  if (age >= LOCK_CAP_MS) return { locked: false, waiting: false };
  if (local.status === "queued" && age >= QUEUED_RELEASE_MS) return { locked: false, waiting: true };
  return { locked: true, waiting: false };
}

/** Clear the local run when a load shows a run at least as new as it, finished. */
export function shouldClearLocal(local: LocalRun | null, listing: AgentListing | "missing" | null): boolean {
  if (local === null || local.phase !== "polling") return false;
  if (listing === null || listing === "missing") return false;
  const latest = listing.latest_run;
  return latest !== null && latest.id >= local.id && isTerminalStatus(latest.status);
}

export function deriveView(inputs: ViewInputs): View {
  const { listing, listingError, outputError, local, now } = inputs;
  const lock = localLock(local, now);
  const base = {
    banners: [] as Banner[],
    checkEnabled: !lock.locked,
    waitingForWorker: lock.waiting,
    needsReload: false,
    traceRunIds: [] as number[],
    lastCheck: null as number | null,
  };
  const blank = (phase: Phase, cardsAre: View["cardsAre"] = "none"): View => ({
    ...base,
    phase,
    cardsAre,
    rows: [],
    total: 0,
    lost: 0,
    notRepoWork: [],
    empty: "none",
  });

  if (listing === null && listingError === null && outputError === null) return blank("loading");

  // An agent the backend does not list is not installed, whatever /output said.
  if (listing === "missing") {
    return { ...blank("not_installed"), banners: [{ id: "not-installed", tone: "error", text: "This agent is not installed in this backend." }] };
  }

  if (listing === null || listingError !== null || outputError !== null) {
    const kept = buildRows(inputs.lastGood);
    return {
      ...base,
      phase: "load_error",
      cardsAre: kept.rows.length > 0 ? "could-not-refresh" : "none",
      ...kept,
      empty: "none",
      lastCheck: finishedAt(inputs.lastGood?.run ?? null),
      traceRunIds: inputs.lastGood?.run ? [inputs.lastGood.run.id] : [],
      banners: [
        {
          id: "load-error",
          tone: "error",
          text: `Could not load the latest check: ${listingError ?? outputError ?? "unknown error"}`,
        },
      ],
    };
  }

  const latest = listing.latest_run;
  const output = inputs.output;
  const shown = buildRows(output);
  const outputRun = output?.run ?? null;
  const banners: Banner[] = [];
  let phase: Phase;
  let cardsAre: View["cardsAre"] = "current";
  let needsReload = false;
  const traceRunIds: number[] = outputRun ? [outputRun.id] : [];

  // A check this tab started and is still following is in flight whatever the listing
  // says: the listing is only reloaded about once a minute, so until then it still shows
  // the previous run as the latest. The cards are the previous check's, and the page says so.
  const localLive = lock.locked || lock.waiting;

  if (localLive) {
    phase = "in_flight";
    cardsAre = outputRun ? "previous" : "none";
    const status = local?.phase === "polling" ? local.status : "starting";
    banners.push({
      id: "running",
      tone: "info",
      text: lock.waiting
        ? "Still waiting for the worker: is it running? Check now will queue another check behind this one."
        : local?.phase === "posting"
          ? "Starting a check."
          : `Checking (${status}). Showing the previous check until it finishes.`,
    });
  } else if (latest === null) {
    phase = "never_run";
    cardsAre = "none";
  } else if (isInFlightStatus(latest.status)) {
    phase = "in_flight";
    cardsAre = outputRun ? "previous" : "none";
    const age = now - parseServerTime(latest.created_at);
    const hint = Number.isFinite(age) && age >= JOB_LIMIT_MS ? "; it may have stopped" : "";
    banners.push({
      id: "running",
      tone: "info",
      text: `A check started ${Number.isFinite(age) ? minutes(age) + " minutes ago " : ""}is ${latest.status}${hint}. Check now will queue another behind it.`,
    });
  } else if (latest.status === "failed") {
    phase = "failed";
    cardsAre = outputRun ? "previous" : "none";
    traceRunIds.push(latest.id);
    banners.push({
      id: "failed",
      tone: "error",
      text: `The latest check failed: ${latest.error ?? "no error was recorded"}${outputRun ? " Showing the last check that worked." : ""}`,
    });
  } else if (latest.status === "succeeded") {
    const expected = latest.from_cache ? latest.reused_run_id : latest.id;
    if (outputRun !== null && outputRun.id === expected) {
      phase = "current";
    } else if (!inputs.reloadedForMismatch) {
      phase = "out_of_step";
      needsReload = true;
      cardsAre = outputRun ? "previous" : "none";
    } else {
      phase = "current";
      cardsAre = "maybe-old";
    }
  } else {
    phase = "unknown_status";
    cardsAre = outputRun ? "previous" : "none";
    banners.push({ id: "unknown-status", tone: "warn", text: `Unrecognised run status "${latest.status}".` });
  }

  const cards = shown.rows.filter((r) => r.kind === "card") as Card[];
  const summary = outputRun?.verification_summary ?? null;

  // Items lost to the verifier, or nothing at all.
  let empty: View["empty"] = "none";
  if (shown.rows.length === 0) {
    empty = "nothing";
    if (inputs.previousCount > 0 && phase === "current") {
      banners.push({ id: "previous-count", tone: "info", text: `The previous check showed ${inputs.previousCount} assignment(s).` });
    }
  } else if (cards.length === 0) {
    empty = "all-lost";
  }
  if (shown.lost > 0) {
    banners.push({
      id: "lost",
      tone: "warn",
      text: `${shown.lost} of ${shown.total} item(s) were left out: they could not be verified.`,
    });
  }

  // Old statuses: judged from the oldest as_of among the cards (the server's UTC date),
  // else the run's finish time; if neither can be read, say so.
  if (cards.length > 0) {
    let age: number | null = null;
    let when = "";
    for (const card of cards) {
      for (const e of card.evidence) {
        if (e.asOf === undefined) continue;
        const d = daysOld(e.asOf, now);
        if (d !== null && (age === null || d > age)) {
          age = d;
          when = e.asOf;
        }
      }
    }
    if (age === null && outputRun?.finished_at) {
      const t = parseServerTime(outputRun.finished_at);
      if (Number.isFinite(t)) {
        const iso = new Date(t).toISOString().slice(0, 10);
        age = daysOld(iso, now);
        when = iso;
      }
    }
    if (age === null) {
      banners.push({ id: "age-unknown", tone: "warn", text: "How old these statuses are could not be read. Check now to refresh them." });
    } else if (age >= 1) {
      banners.push({
        id: "old",
        tone: "warn",
        text: `These statuses are as of ${when} (${age} day${age === 1 ? "" : "s"} ago). Check now to refresh them.`,
      });
    }
  }

  // Inputs changed: only where there is a run to compare with, and not mid-run.
  const comparable = outputRun !== null && (phase === "current" || phase === "failed");
  if (listing.stale && comparable) {
    banners.push({
      id: "stale",
      tone: "warn",
      text: "Inputs changed since this check (resources, tags or deadlines). Check now fetches the newest commits too.",
    });
  }

  // The run's own notes, not the verifier's (those describe items that were left out).
  if (summary) {
    const dropped = summary.items_dropped ?? 0;
    const seen = new Set<string>();
    for (const note of summary.notes.slice(dropped)) {
      if (seen.has(note)) continue;
      seen.add(note);
      banners.push({ id: `note-${seen.size}`, tone: "info", text: note });
    }
  }

  const order = ["load-error", "not-installed", "failed", "unknown-status", "running", "lost", "previous-count", "age-unknown", "old", "stale"];
  banners.sort((a, b) => {
    const ia = order.indexOf(a.id);
    const ib = order.indexOf(b.id);
    return (ia === -1 ? order.length : ia) - (ib === -1 ? order.length : ib);
  });

  return {
    ...base,
    phase,
    cardsAre,
    ...shown,
    banners,
    needsReload,
    traceRunIds,
    lastCheck: finishedAt(outputRun),
    empty,
  };
}

function finishedAt(run: AgentRun | null): number | null {
  if (run === null) return null;
  const t = parseServerTime(run.finished_at ?? run.created_at);
  return Number.isFinite(t) ? t : null;
}

// ── Lookups keyed by outside text ───────────────────────────────────────────

// A `Map`, not an object: a tool name comes from the model, and `obj["constructor"]`
// would find an inherited member. Anything unknown is "neutral".
const STATE_TONES = new Map([
  ["on_track", "good"],
  ["behind", "bad"],
  ["upcoming", "calm"],
  ["unavailable", "warn"],
]);
const TRACE_TONES = new Map([
  ["ok", "good"],
  ["not_allowed", "warn"],
  ["refused", "warn"],
  ["error", "bad"],
]);
export type Tone = "good" | "bad" | "calm" | "warn" | "neutral";
export const stateTone = (state: string | null): Tone =>
  state === null ? "neutral" : ((STATE_TONES.get(state) as Tone | undefined) ?? "neutral");
export const traceTone = (status: string): Tone =>
  (TRACE_TONES.get(status) as Tone | undefined) ?? "neutral";

/** A trace row's arguments as text; never throws (a circular or odd value is shown plainly). */
export function argsText(args: unknown): string {
  try {
    return JSON.stringify(args) ?? "";
  } catch {
    return String(args);
  }
}
