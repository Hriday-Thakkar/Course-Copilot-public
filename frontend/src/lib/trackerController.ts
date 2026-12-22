// The Assignment Tracker's control flow, with no React: loading, Check now, following a
// run, and the one extra look at an out-of-step pair (docs/plan-assignment-tracker.md,
// section 4.2). The page subscribes to it and renders; the API, the clock and the sleep are
// passed in, so a test can drive it with a fake server and a fake clock.
//
// Value imports use `.ts` paths so Node can run this file directly.

import type { AgentListing, AgentOutput, AgentRun } from "./api";
import { AGENT_ID, LOCK_CAP_MS, POLL_MS, deriveView, shouldClearLocal } from "./tracker.ts";
import type { LocalRun } from "./tracker.ts";

export interface TrackerApi {
  agents(): Promise<AgentListing[]>;
  agentOutput(agentId: string): Promise<AgentOutput>;
  triggerRun(agentId: string, payload?: Record<string, unknown>, force?: boolean): Promise<AgentRun>;
  run(runId: number): Promise<AgentRun>;
}

export interface ControllerDeps {
  api: TrackerApi;
  now(): number;
  sleep(ms: number): Promise<void>;
}

export interface TrackerState {
  listing: AgentListing | "missing" | null;
  output: AgentOutput | null;
  listingError: string | null;
  outputError: string | null;
  /** The last output that loaded, kept apart from a failed fetch. */
  lastGood: AgentOutput | null;
  /** How many cards were shown the last time there were any. */
  previousCount: number;
  reloadedForMismatch: boolean;
  /** A check started from this tab. */
  local: LocalRun | null;
  /** The error of the last Check now attempt, if it could not start or be followed. */
  actionError: string | null;
}

export const INITIAL_STATE: TrackerState = {
  listing: null,
  output: null,
  listingError: null,
  outputError: null,
  lastGood: null,
  previousCount: 0,
  reloadedForMismatch: false,
  local: null,
  actionError: null,
};

// The API reports problems as `409 Conflict: {"detail": "..."}`; show the detail.
export function messageOf(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const body = raw.slice(raw.indexOf(": ") + 2);
  try {
    const detail = JSON.parse(body).detail;
    if (typeof detail === "string") return detail;
  } catch {
    /* not JSON: fall through */
  }
  return raw;
}

const POLL_RETRIES = 3;

export class TrackerController {
  state: TrackerState = INITIAL_STATE;
  private listeners = new Set<(state: TrackerState) => void>();
  private posting = false;
  private disposed = false;

  private deps: ControllerDeps;

  // No parameter properties: Node's type stripping (used by the tests) does not run them.
  constructor(deps: ControllerDeps) {
    this.deps = deps;
  }

  subscribe(listener: (state: TrackerState) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** (Re)start after a dispose: React's StrictMode mounts, unmounts and mounts again. */
  activate(): void {
    this.disposed = false;
  }

  /** Stop: no more loops, no more notifications (the page unmounted). */
  dispose(): void {
    this.disposed = true;
    this.listeners.clear();
  }

  private set(patch: Partial<TrackerState>): void {
    this.state = { ...this.state, ...patch };
    for (const listener of this.listeners) listener(this.state);
  }

  /** Fetch the listing and the output together. If they disagree (a run finished
   *  between the two responses), look once more; `fromMismatch` marks that second look. */
  async load(fromMismatch = false): Promise<void> {
    const [agents, out] = await Promise.allSettled([this.deps.api.agents(), this.deps.api.agentOutput(AGENT_ID)]);
    if (this.disposed) return;
    const patch: Partial<TrackerState> = {};
    let listing: AgentListing | "missing" | null = null;
    if (agents.status === "fulfilled") {
      listing = agents.value.find((a) => a.manifest.agent_id === AGENT_ID) ?? "missing";
      patch.listingError = null;
    } else {
      patch.listingError = messageOf(agents.reason);
    }
    patch.listing = listing;
    if (out.status === "fulfilled") {
      patch.output = out.value;
      patch.outputError = null;
      if (out.value.run) patch.lastGood = out.value;
    } else {
      patch.outputError = messageOf(out.reason);
    }
    if (!fromMismatch) patch.reloadedForMismatch = false;
    // A run this tab was following has finished (perhaps while the tab was hidden).
    if (shouldClearLocal(this.state.local, listing)) patch.local = null;
    this.set(patch);

    const view = deriveView({ ...this.state, now: this.deps.now() });
    const cards = view.rows.filter((r) => r.kind === "card").length;
    if (cards > 0 && cards !== this.state.previousCount) this.set({ previousCount: cards });
    if (view.needsReload && !this.state.reloadedForMismatch) {
      this.set({ reloadedForMismatch: true });
      await this.load(true);
    }
  }

  /** Check now. The flag blocks a second POST in the same instant (state would update too
   *  late for a double click) and is released as soon as the POST returns. What keeps the
   *  button disabled after that is `deriveView`, from this tab's own run. */
  async checkNow(): Promise<void> {
    if (this.posting || this.disposed) return;
    this.posting = true;
    this.set({ actionError: null, local: { phase: "posting" } });
    let run: AgentRun;
    try {
      run = await this.deps.api.triggerRun(AGENT_ID, undefined, true);
      if (!this.disposed) {
        this.set({ local: { phase: "polling", id: run.id, startedAt: this.deps.now(), status: run.status } });
      }
    } catch (error) {
      if (!this.disposed) this.set({ actionError: messageOf(error), local: null });
      return;
    } finally {
      this.posting = false;
    }
    await this.follow(run.id);
  }

  /** Follow this tab's run with a time box on the clock (a hidden tab throttles timers,
   *  so counting polls would run for a day), then reload. The reload clears the local run
   *  when it shows the run finished. */
  private async follow(id: number): Promise<void> {
    const started = this.deps.now();
    let errors = 0;
    const following = () => {
      const local = this.state.local;
      return !this.disposed && local !== null && local.phase === "polling" && local.id === id;
    };
    while (following()) {
      if (this.deps.now() - started >= LOCK_CAP_MS) {
        this.set({ actionError: "Stopped waiting for the check after 35 minutes. It may still be running." });
        break;
      }
      await this.deps.sleep(POLL_MS);
      if (!following()) break; // a load saw it finish while we slept
      try {
        const run = await this.deps.api.run(id);
        errors = 0;
        if (this.disposed) return;
        const local = this.state.local;
        if (local !== null && local.phase === "polling" && local.id === id) {
          this.set({ local: { ...local, status: run.status } });
        }
        if (run.status === "succeeded" || run.status === "failed") break;
      } catch (error) {
        errors += 1;
        if (errors > POLL_RETRIES) {
          if (!this.disposed) this.set({ actionError: `Lost track of the check: ${messageOf(error)}` });
          break;
        }
      }
    }
    if (this.disposed) return;
    await this.load();
    // Whether it finished, failed, or we gave up, this tab's run no longer holds the button.
    const local = this.state.local;
    if (local !== null && local.phase === "polling" && local.id === id) this.set({ local: null });
  }
}
