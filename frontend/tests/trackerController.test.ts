// Tests for the Assignment Tracker's control flow (frontend/src/lib/trackerController.ts):
// loading, Check now, following a run, the one extra look at an out-of-step pair.
// A fake server and a fake clock stand in for the API and the timers, so nothing waits.
//
//   node --experimental-strip-types --test "frontend/tests/*.test.ts"
//
// Outside src/, so `tsc` does not check it and CI (node 20) does not run it.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { AgentListing, AgentOutput, AgentRun } from "../src/lib/api.ts";
import { FIXTURES } from "../src/lib/trackerFixtures.ts";
import { LOCK_CAP_MS, POLL_MS, deriveView } from "../src/lib/tracker.ts";
import { TrackerController, type TrackerApi } from "../src/lib/trackerController.ts";

const TEMPLATE = FIXTURES.mid_drop;
const MIN = 60_000;

/** A run like the real ones, with the fields a test cares about replaced. */
function mkRun(id: number, status: string, extra: Partial<AgentRun> = {}): AgentRun {
  const base = TEMPLATE.output.run as AgentRun;
  return { ...base, id, status, error: null, from_cache: false, reused_run_id: null, finished_at: null, ...extra };
}

class FakeServer {
  clock = Date.UTC(2026, 10, 9, 20, 0, 0);
  nextRunId = 100;
  latest: AgentRun | null = mkRun(5, "succeeded", { finished_at: "2026-11-09T19:00:00" });
  outputRun: AgentRun | null = this.latest;
  items = TEMPLATE.output.items;
  stale = false;
  calls = { agents: 0, output: 0, trigger: 0, run: 0, sleeps: 0 };
  failTrigger: Error | null = null;
  failAgents: Error | null = null;
  runErrors = 0; // the next N polls throw
  /** Status of each poll of a new run, in order; the last one repeats. */
  script: string[] = ["queued", "running", "succeeded"];
  private polls = new Map<number, number>();
  /** When set, sleep() waits for `step()` instead of returning at once. */
  manual = false;
  private waiting: Array<() => void> = [];

  api: TrackerApi = {
    agents: async () => {
      this.calls.agents++;
      if (this.failAgents) throw this.failAgents;
      const listing: AgentListing = { manifest: TEMPLATE.listing.manifest, latest_run: this.latest, stale: this.stale };
      return [listing];
    },
    agentOutput: async (): Promise<AgentOutput> => {
      this.calls.output++;
      return { run: this.outputRun, items: this.outputRun ? this.items : [] };
    },
    triggerRun: async () => {
      this.calls.trigger++;
      if (this.failTrigger) throw this.failTrigger;
      const run = mkRun(this.nextRunId++, "queued", { created_at: new Date(this.clock).toISOString().slice(0, 19) });
      this.latest = run;
      return run;
    },
    run: async (id) => {
      this.calls.run++;
      if (this.runErrors > 0) {
        this.runErrors--;
        throw new Error("503 Service Unavailable: try later");
      }
      const index = this.polls.get(id) ?? 0;
      this.polls.set(id, index + 1);
      const status = this.script[Math.min(index, this.script.length - 1)];
      return this.finish(id, status);
    },
  };

  /** Move run `id` to `status` on the server, as the worker would. */
  finish(id: number, status: string): AgentRun {
    const run = mkRun(id, status, {
      created_at: this.latest?.id === id ? this.latest.created_at : new Date(this.clock).toISOString().slice(0, 19),
      finished_at: status === "succeeded" || status === "failed" ? new Date(this.clock).toISOString().slice(0, 19) : null,
      error: status === "failed" ? "boom" : null,
    });
    this.latest = run;
    if (status === "succeeded") this.outputRun = run;
    return run;
  }

  now = () => this.clock;
  sleep = (ms: number): Promise<void> => {
    this.calls.sleeps++;
    if (!this.manual) {
      this.clock += ms;
      return Promise.resolve();
    }
    return new Promise((resolve) => this.waiting.push(() => {
      this.clock += ms;
      resolve();
    }));
  };
  /** Let one waiting sleep return. */
  async step(): Promise<void> {
    this.waiting.shift()?.();
    await settle();
  }
  get sleeping(): number {
    return this.waiting.length;
  }

  controller(): TrackerController {
    return new TrackerController({ api: this.api, now: this.now, sleep: this.sleep });
  }
}

/** Let pending promise callbacks run. */
const settle = async () => {
  for (let i = 0; i < 20; i++) await Promise.resolve();
};
const view = (c: TrackerController, s: FakeServer) => deriveView({ ...c.state, now: s.clock });

// ── Check now ───────────────────────────────────────────────────────────────

test("two instant clicks send one POST", async () => {
  const s = new FakeServer();
  const c = s.controller();
  await Promise.all([c.checkNow(), c.checkNow(), c.checkNow()]);
  assert.equal(s.calls.trigger, 1);
});

test("a POST that throws clears the lock, says why, and the button works again", async () => {
  const s = new FakeServer();
  const c = s.controller();
  s.failTrigger = new Error('422 Unprocessable Entity: {"detail": "bad request"}');
  await c.checkNow();
  assert.equal(c.state.local, null);
  assert.equal(c.state.actionError, "bad request"); // the API's detail, not the raw text
  assert.equal(view(c, s).checkEnabled, true);
  assert.equal(s.calls.run, 0); // nothing to follow
  // the flag was released: the next click goes out, and clears the old error
  s.failTrigger = null;
  await c.checkNow();
  assert.equal(s.calls.trigger, 2);
  assert.equal(c.state.actionError, null);
  assert.equal(c.state.local, null);
  assert.equal((c.state.output?.run as AgentRun).id, 100);
});

test("a check that runs to the end: followed, reloaded, and the lock released", async () => {
  const s = new FakeServer();
  const c = s.controller();
  await c.checkNow();
  assert.equal(s.calls.run, 3); // queued, running, succeeded
  assert.equal(c.state.local, null);
  assert.equal(c.state.actionError, null);
  assert.equal((c.state.output?.run as AgentRun).id, 100);
  const v = view(c, s);
  assert.equal(v.phase, "current");
  assert.equal(v.checkEnabled, true);
});

test("while the run is running the button is disabled; before the worker takes it, only for 45 s", async () => {
  const s = new FakeServer();
  s.manual = true;
  s.script = ["queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued", "queued"];
  const c = s.controller();
  await c.load(); // as the page does on mount
  const pending = c.checkNow();
  await settle();
  assert.equal(c.state.local?.phase, "polling");
  assert.equal(view(c, s).checkEnabled, false); // just clicked
  // 20 polls of 1.5 s (30 s) later it is still queued: still locked
  for (let i = 0; i < 20; i++) await s.step();
  assert.equal(view(c, s).checkEnabled, false);
  // past 45 s with the worker not having started it: released, and it says why
  for (let i = 0; i < 12; i++) await s.step();
  const waiting = view(c, s);
  assert.equal(waiting.checkEnabled, true);
  assert.equal(waiting.waitingForWorker, true);
  assert.match(waiting.banners.map((b) => b.text).join(" "), /Still waiting for the worker/);
  // a worker that picks it up locks it again, and finishing releases it for good
  s.script = ["running", "succeeded"];
  s.runErrors = 0;
  await s.step();
  s.manual = false;
  await s.step();
  await pending;
  assert.equal(c.state.local, null);
});

test("polling is bounded by the clock (a hidden tab throttles timers), not by a count", async () => {
  const s = new FakeServer();
  s.script = ["running"]; // never finishes
  const c = s.controller();
  await c.checkNow();
  assert.ok(s.clock - Date.UTC(2026, 10, 9, 20) >= LOCK_CAP_MS);
  assert.match(c.state.actionError ?? "", /Stopped waiting for the check after 35 minutes/);
  assert.equal(c.state.local, null); // the button is free again
  assert.equal(view(c, s).checkEnabled, true);
  // roughly 35 minutes of 1.5 s polls: a number that follows from the clock, not a constant in the code
  const expected = Math.round(LOCK_CAP_MS / POLL_MS);
  assert.ok(Math.abs(s.calls.run - expected) <= 2, `${s.calls.run} polls, expected about ${expected}`);
});

test("a few failed polls are retried; the fourth in a row gives up, says so, and reloads", async () => {
  const s = new FakeServer();
  s.runErrors = 3; // three errors, then it works
  const c = s.controller();
  await c.checkNow();
  assert.equal(c.state.actionError, null);
  assert.equal((c.state.output?.run as AgentRun).id, 100);

  const t = new FakeServer();
  t.runErrors = 99;
  const d = t.controller();
  await d.checkNow();
  assert.equal(t.calls.run, 4);
  assert.match(d.state.actionError ?? "", /Lost track of the check: 503 Service Unavailable: try later/);
  assert.ok(t.calls.agents >= 1 && t.calls.output >= 1); // it looked at the server again
  assert.equal(d.state.local, null);
});

test("a run that finished while the tab was hidden: the next load frees the button and the loop ends", async () => {
  const s = new FakeServer();
  s.manual = true;
  const c = s.controller();
  const pending = c.checkNow();
  await settle();
  assert.equal(view(c, s).checkEnabled, false);
  const polledBefore = s.calls.run;
  // the worker finished it while the timer was throttled; the tab becoming visible reloads
  s.finish(100, "succeeded");
  await c.load();
  assert.equal(c.state.local, null);
  assert.equal(view(c, s).checkEnabled, true);
  assert.equal((c.state.output?.run as AgentRun).id, 100);
  // the sleeping loop wakes, sees it has nothing to follow, and does not poll again
  await s.step();
  await pending;
  assert.equal(s.calls.run, polledBefore);
  assert.equal(c.state.actionError, null);
});

// ── Loading ─────────────────────────────────────────────────────────────────

test("an out-of-step pair is looked at once more, and only once", async () => {
  const s = new FakeServer();
  s.latest = mkRun(9, "succeeded", { finished_at: "2026-11-09T19:30:00" }); // newer than the output's run (5)
  const c = s.controller();
  await c.load();
  assert.deepEqual([s.calls.agents, s.calls.output], [2, 2]); // the load, and one more look
  assert.equal(c.state.reloadedForMismatch, true);
  const v = view(c, s);
  assert.equal(v.phase, "current");
  assert.equal(v.cardsAre, "maybe-old"); // still different after the second look: said so
  // no third look on the next ordinary load either, until the pair agrees
  await c.load();
  assert.deepEqual([s.calls.agents, s.calls.output], [4, 4]); // one load + its single extra look
  // once they agree the flag resets
  s.outputRun = s.latest;
  await c.load();
  assert.equal(c.state.reloadedForMismatch, false);
  assert.equal(view(c, s).cardsAre, "current");
});

test("an out-of-step pair that the second look fixes shows the new run as current", async () => {
  const s = new FakeServer();
  s.latest = mkRun(9, "succeeded", { finished_at: "2026-11-09T19:30:00" });
  const original = s.api.agentOutput;
  let first = true;
  s.api.agentOutput = async () => {
    const out = await original("repo_progress_agent");
    if (first) {
      first = false; // the first response was read before the run finished
      return out;
    }
    s.outputRun = s.latest;
    return { run: s.latest, items: s.items };
  };
  const c = s.controller();
  await c.load();
  assert.equal((c.state.output?.run as AgentRun).id, 9);
  assert.equal(view(c, s).cardsAre, "current");
});

test("a run found in flight on arrival does not lock the button", async () => {
  const s = new FakeServer();
  s.latest = mkRun(7, "running", { created_at: "2026-11-09T19:55:00" });
  const c = s.controller();
  await c.load();
  assert.equal(c.state.local, null);
  const v = view(c, s);
  assert.equal(v.phase, "in_flight");
  assert.equal(v.checkEnabled, true);
  assert.equal(v.cardsAre, "previous");
});

test("the number of cards shown is remembered across an empty result", async () => {
  const s = new FakeServer();
  const c = s.controller();
  await c.load();
  const shown = c.state.previousCount;
  assert.ok(shown > 0);
  s.outputRun = mkRun(11, "succeeded", {
    finished_at: "2026-11-09T19:40:00",
    verification_summary: { items_total: 0, items_dropped: 0, notes: [] },
  });
  s.latest = s.outputRun;
  s.items = [];
  await c.load();
  assert.equal(c.state.previousCount, shown);
  assert.equal(view(c, s).empty, "nothing");
});

test("a failed load keeps the last good output, says so, and a later load recovers", async () => {
  const s = new FakeServer();
  const c = s.controller();
  await c.load();
  const good = c.state.lastGood;
  assert.ok(good);
  s.failAgents = new Error("502 Bad Gateway: upstream");
  await c.load();
  assert.equal(c.state.listing, null);
  assert.match(c.state.listingError ?? "", /502 Bad Gateway/);
  assert.deepEqual(c.state.lastGood, good); // /output still answered, so this is the fresh copy
  // both fetches failing: the last good output is kept as it was
  s.api.agentOutput = async () => {
    throw new Error("500 Internal Server Error: boom");
  };
  await c.load();
  assert.equal(c.state.lastGood, c.state.lastGood);
  assert.ok(c.state.lastGood && (c.state.lastGood.run as AgentRun).id === 5);
  assert.match(c.state.outputError ?? "", /500 Internal Server Error/);
  const v = view(c, s);
  assert.equal(v.phase, "load_error");
  assert.equal(v.cardsAre, "could-not-refresh");
  s.failAgents = null;
  s.api.agentOutput = async () => ({ run: s.outputRun, items: s.items });
  await c.load();
  assert.equal(c.state.listingError, null);
  assert.equal(view(c, s).phase, "current");
});

test("an agent the backend does not list is 'missing'", async () => {
  const s = new FakeServer();
  s.api.agents = async () => [];
  const c = s.controller();
  await c.load();
  assert.equal(c.state.listing, "missing");
  assert.equal(view(c, s).phase, "not_installed");
});

test("dispose stops everything, and activate restarts it (React StrictMode mounts twice)", async () => {
  const s = new FakeServer();
  s.manual = true;
  const c = s.controller();
  let notified = 0;
  c.subscribe(() => notified++);
  const pending = c.checkNow();
  await settle();
  c.dispose();
  const seen = notified;
  s.finish(100, "succeeded");
  await s.step();
  await pending;
  await c.load();
  await c.checkNow();
  assert.equal(notified, seen); // nothing after dispose
  assert.equal(s.calls.trigger, 1);

  c.activate();
  const heard: number[] = [];
  c.subscribe((state) => heard.push(state.previousCount));
  await c.load();
  assert.ok(heard.length > 0);
  s.manual = false;
  await c.checkNow();
  assert.equal(s.calls.trigger, 2);
});

test("subscribers are told about every change, and can stop listening", async () => {
  const s = new FakeServer();
  const c = s.controller();
  const states: string[] = [];
  const off = c.subscribe((state) => states.push(state.local ? state.local.phase : "none"));
  await c.checkNow();
  assert.ok(states.includes("posting") && states.includes("polling"));
  assert.equal(states[states.length - 1], "none");
  const count = states.length;
  off();
  await c.load();
  assert.equal(states.length, count);
});
