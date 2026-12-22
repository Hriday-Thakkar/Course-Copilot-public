// Assignment Tracker (T5): what the team's repository shows for each deadline.
// Plan and the reasons for each rule: docs/plan-assignment-tracker.md.
//
// The page only renders. Which state it is in, which cards are real, which items
// were lost and whether Check now is enabled are decided by `deriveView` in
// lib/tracker.ts, which has the tests. Everything printed here that came from a
// repository, a schedule, a judge or the model goes through <Text>, as React text,
// never as markup, a link, a class or an attribute.

import { useEffect, useMemo, useRef, useState } from "react";
import { SourceRefs } from "../archetypes/SourceRefs";
import { Text } from "../components/Text";
import { api, type AgentOutput, type ToolCall } from "../lib/api";
import {
  argsText,
  deriveView,
  dueText,
  stateTone,
  traceRowsFor,
  traceTone,
  type Card,
  type Tone,
  type View,
} from "../lib/tracker";
import { TrackerController, type TrackerState } from "../lib/trackerController";

const REFRESH_MS = 60_000;
const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

const TONES: Record<Tone, string> = {
  good: "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-300",
  bad: "bg-red-100 text-red-700 dark:bg-red-900/50 dark:text-red-300",
  calm: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
  warn: "bg-amber-100 text-amber-800 dark:bg-amber-900/50 dark:text-amber-300",
  neutral: "bg-slate-100 text-slate-500 dark:bg-slate-800 dark:text-slate-400",
};

/** A box that says its content comes from the repository, apart from the page's own labels. */
function FromRepository({ value }: { value: string }) {
  return (
    <div className="min-w-0 rounded border border-dashed border-slate-300 bg-slate-50 p-2 dark:border-slate-700 dark:bg-slate-900/60">
      <div className="text-[10px] uppercase tracking-wide text-slate-400 dark:text-slate-500">
        from the repository
      </div>
      <div className="mt-0.5 max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-xs text-slate-700 dark:text-slate-200">
        <Text value={value} />
      </div>
    </div>
  );
}

function Chip({ tone, children }: { tone: Tone; children: React.ReactNode }) {
  return <span className={`rounded-full px-2 py-0.5 text-xs ${TONES[tone]}`}>{children}</span>;
}

function Banner({ tone, children }: { tone: "error" | "warn" | "info"; children: React.ReactNode }) {
  const colors = {
    error: "border-red-200 bg-red-50 text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300",
    warn: "border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-300",
    info: "border-slate-200 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200",
  }[tone];
  return <div className={`rounded border p-3 text-sm ${colors}`}>{children}</div>;
}

export interface RepoDetail {
  repo: number;
  title: string;
  refreshed: boolean | undefined;
  stopped: string | undefined;
  calls: number | undefined;
}

/** What `agent_details.repos` says about the tracked repositories, defensively. */
function reposOf(output: AgentOutput | null): RepoDetail[] {
  const details = output?.run?.verification_summary?.agent_details;
  const repos = details && typeof details === "object" ? (details as Record<string, unknown>).repos : null;
  if (!Array.isArray(repos)) return [];
  return repos.flatMap((r): RepoDetail[] => {
    if (typeof r !== "object" || r === null) return [];
    const rec = r as Record<string, unknown>;
    return [
      {
        repo: typeof rec.repo === "number" ? rec.repo : 0,
        title: typeof rec.title === "string" ? rec.title : "",
        refreshed: typeof rec.refreshed === "boolean" ? rec.refreshed : undefined,
        stopped: typeof rec.stopped === "string" ? rec.stopped : undefined,
        calls: typeof rec.calls === "number" ? rec.calls : undefined,
      },
    ];
  });
}

function TraceRow({ call, highlight }: { call: ToolCall; highlight: boolean }) {
  return (
    <li
      className={`min-w-0 rounded border p-2 text-xs ${
        highlight
          ? "border-slate-300 bg-white dark:border-slate-600 dark:bg-slate-900"
          : "border-slate-200 dark:border-slate-800"
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-slate-400">#{call.step}</span>
        <span className="font-mono font-medium">
          <Text value={call.name} />
        </span>
        <Chip tone={traceTone(call.status)}>
          <Text value={call.status} />
        </Chip>
      </div>
      <div className="mt-1 break-words font-mono text-slate-500 dark:text-slate-400">
        <Text value={argsText(call.args)} />
      </div>
      {call.result_preview && (
        <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-slate-50 p-2 font-mono dark:bg-slate-800/60">
          <Text value={call.result_preview} />
        </pre>
      )}
    </li>
  );
}

function CardView({
  card,
  open,
  onToggle,
  repos,
  trace,
  showAll,
  onShowAll,
}: {
  card: Card;
  open: boolean;
  onToggle: () => void;
  repos: RepoDetail[];
  trace: ToolCall[] | "error" | undefined;
  showAll: boolean;
  onShowAll: () => void;
}) {
  const due = dueText(card.daysLeft);
  const panelId = `assignment-panel-${card.position}`;
  const calls = Array.isArray(trace) ? traceRowsFor(trace, card.toolSteps) : null;
  return (
    <li className="rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={onToggle}
        className="flex w-full min-w-0 flex-wrap items-start gap-x-3 gap-y-1 px-4 py-3 text-left"
      >
        <span className="w-4 shrink-0 text-slate-400" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
        <span className="min-w-0 flex-1 break-words font-medium">
          <Text value={card.label} />
        </span>
        <span className="flex flex-wrap items-center gap-2">
          {card.state === null ? (
            <Chip tone="neutral">activity</Chip>
          ) : (
            <Chip tone={stateTone(card.state)}>
              <Text value={card.state} />
            </Chip>
          )}
          {card.notRefreshed && <Chip tone="warn">clone not refreshed</Chip>}
        </span>
        <span className="w-full pl-7 text-xs text-slate-500 dark:text-slate-400">
          {card.asOf && (
            <>
              as of <Text value={card.asOf} />
              {card.notRefreshed && " (from the last successful fetch)"}
            </>
          )}
          {card.asOf && due && " · "}
          {due}
        </span>
        <span className="w-full min-w-0 break-words pl-7 text-sm text-slate-600 dark:text-slate-300">
          <Text value={card.detail} />
        </span>
      </button>

      {open && (
        <div id={panelId} className="space-y-4 border-t border-slate-100 px-4 py-3 text-sm dark:border-slate-800">
          <section className="space-y-2">
            <h3 className="font-semibold">What was cited</h3>
            {card.evidence.flatMap((e) => e.downgraded ?? []).map((d, i) => (
              <p key={i} className="text-slate-600 dark:text-slate-300">
                A status was refused: the model suggested <Text value={d.proposed ?? "a state"} />
                {d.reason ? (
                  <>
                    {" ("}
                    <Text value={d.reason} />
                    {")"}
                  </>
                ) : null}
                .
              </p>
            ))}
            {card.evidence.every((e) => e.commits.length === 0 && e.quotes.length === 0) && (
              <p className="text-slate-500 dark:text-slate-400">Nothing was cited for this item.</p>
            )}
            {card.evidence.map((e, i) => (
              <div key={i} className="space-y-2">
                {e.commits.map((c, j) => (
                  <div key={j} className="min-w-0 space-y-1">
                    <FromRepository value={c.line} />
                    {(c.changed.length > 0 || c.via) && (
                      <div className="break-words pl-2 text-xs text-slate-500 dark:text-slate-400">
                        {c.via && (
                          <div>
                            found through <Text value={c.via} />
                          </div>
                        )}
                        {c.changed.length > 0 && (
                          <div>
                            changed: <Text value={c.changed.join(", ")} />
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                ))}
                {e.quotes.map((q, j) => (
                  <div key={j} className="min-w-0 space-y-1">
                    <div className="break-words text-xs text-slate-500 dark:text-slate-400">
                      <Text value={q.path} />
                    </div>
                    <FromRepository value={q.text} />
                  </div>
                ))}
              </div>
            ))}
          </section>

          <section className="space-y-2">
            <h3 className="font-semibold">What was searched</h3>
            {card.evidence.length === 0 && repos.length === 0 && (
              <p className="text-slate-500 dark:text-slate-400">Nothing was recorded.</p>
            )}
            {card.evidence.map((e, i) => (
              <p key={i} className="break-words text-slate-600 dark:text-slate-300">
                Repository {e.repo ?? "?"}
                {repos.find((r) => r.repo === e.repo)?.title && (
                  <>
                    {" ("}
                    <Text value={repos.find((r) => r.repo === e.repo)?.title ?? ""} />
                    {")"}
                  </>
                )}
                {e.ref && (
                  <>
                    , <Text value={e.ref} />
                  </>
                )}
                {e.refreshed === false ? ", not refreshed" : e.refreshed ? ", refreshed" : ""}
                {e.log && (
                  <>
                    . Log: {e.log.returned ?? "?"} of {e.log.commitCount ?? "?"} commit(s)
                    {e.log.oldest && e.log.newest && (
                      <>
                        , <Text value={e.log.oldest} /> to <Text value={e.log.newest} />
                      </>
                    )}
                    {e.log.coversWindow === undefined
                      ? ""
                      : e.log.coversWindow
                        ? ", reaches back over the window"
                        : ", does not reach back over the window"}
                    {e.log.commitsInWindow !== undefined && `, ${e.log.commitsInWindow} in the window`}
                  </>
                )}
                {e.files && e.files.listed !== undefined && (
                  <>
                    . Files listed: {e.files.listed}
                    {e.files.truncated ? " (truncated)" : ""}
                  </>
                )}
                .
              </p>
            ))}
            {repos.length > 0 && (
              <p className="text-xs text-slate-500 dark:text-slate-400">
                The run tracked {repos.length} repositor{repos.length === 1 ? "y" : "ies"}:{" "}
                {repos
                  .map((r) => `${r.repo}: ${r.refreshed === false ? "not refreshed" : "refreshed"}, ${r.calls ?? "?"} tool call(s)`)
                  .join("; ")}
                .
              </p>
            )}
          </section>

          {card.deadlineRefs.length > 0 && (
            <section className="space-y-1">
              <h3 className="font-semibold">From the schedule</h3>
              <SourceRefs refs={card.deadlineRefs} />
            </section>
          )}

          <section className="space-y-2">
            <h3 className="font-semibold">
              Tool calls behind this card{calls ? ` (${calls.cited.length} of ${calls.cited.length + calls.rest.length})` : ""}
            </h3>
            {trace === undefined && <p className="text-slate-500 dark:text-slate-400">Loading the trace…</p>}
            {trace === "error" && <p className="text-red-600 dark:text-red-400">The trace could not be loaded.</p>}
            {calls && calls.cited.length === 0 && (
              <p className="text-slate-500 dark:text-slate-400">This item names no tool call.</p>
            )}
            {calls && calls.cited.length > 0 && (
              <ul className="space-y-2">
                {calls.cited.map((c) => (
                  <TraceRow key={c.id} call={c} highlight />
                ))}
              </ul>
            )}
            {calls && calls.rest.length > 0 && !showAll && (
              <button type="button" onClick={onShowAll} className="text-xs underline">
                Show the whole trace ({calls.rest.length} more)
              </button>
            )}
            {calls && showAll && calls.rest.length > 0 && (
              <ul className="space-y-2">
                {calls.rest.map((c) => (
                  <TraceRow key={c.id} call={c} highlight={false} />
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </li>
  );
}

const CARDS_ARE: Record<View["cardsAre"], string | null> = {
  current: null,
  none: null,
  previous: "These cards are from the previous check.",
  "maybe-old": "These cards may be out of date.",
  "could-not-refresh": "Could not refresh. Showing the last cards that loaded.",
};

export interface TrackerBodyProps {
  view: View;
  repos: RepoDetail[];
  traces: Map<number, ToolCall[] | "error">;
  outputRunId: number | null;
  open: Set<string>;
  showAllTrace: boolean;
  actionError: string | null;
  onToggle: (label: string) => void;
  onShowAll: () => void;
  onCheck: () => void;
}

/** Everything the page shows, as a function of its props (no state, no effects), so it
 *  can be rendered to static HTML from the captured fixtures. */
export function TrackerBody({
  view,
  repos,
  traces,
  outputRunId,
  open,
  showAllTrace,
  actionError,
  onToggle,
  onShowAll,
  onCheck,
}: TrackerBodyProps) {
  const cards = view.rows.filter((r): r is Card => r.kind === "card");
  const cardsAre = CARDS_ARE[view.cardsAre];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Assignment progress</h1>
          <p className="text-sm text-slate-600 dark:text-slate-300">
            What the team's repository shows for each deadline.
            {cards.length > 0 &&
              " Each status was checked against the evidence it cites; a check can still be wrong."}
          </p>
        </div>
        <div className="flex flex-col items-end gap-1">
          <button
            type="button"
            onClick={onCheck}
            disabled={!view.checkEnabled}
            className="rounded-md bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200"
          >
            {view.checkEnabled ? "Check now" : "Checking…"}
          </button>
          {view.lastCheck !== null && (
            <span className="text-xs text-slate-500 dark:text-slate-400">
              last check {new Date(view.lastCheck).toLocaleString()}
            </span>
          )}
        </div>
      </div>

      <div aria-live="polite" className="space-y-2">
        {actionError && <Banner tone="error">{actionError}</Banner>}
        {view.banners.map((b) => (
          <Banner key={b.id} tone={b.tone}>
            <Text value={b.text} />
          </Banner>
        ))}
      </div>

      {view.phase === "loading" && <p className="text-sm text-slate-500 dark:text-slate-400">Loading…</p>}

      {view.phase === "never_run" && (
        <p className="text-sm text-slate-600 dark:text-slate-300">
          No check yet. It needs a repository whose files are tagged <code>project-code</code> (see Resources) and the
          Deadline agent's output. Press Check now.
        </p>
      )}

      {cardsAre && <p className="text-sm text-slate-500 dark:text-slate-400">{cardsAre}</p>}

      {view.empty === "nothing" && view.phase === "current" && (
        <p className="text-sm text-slate-500 dark:text-slate-400">Nothing to show for this check.</p>
      )}
      {view.empty === "all-lost" && (
        <p className="text-sm text-slate-500 dark:text-slate-400">
          {view.lost} of {view.total} item(s) could not be verified, so there is nothing to show.
        </p>
      )}

      {view.rows.length > 0 && (
        <ul className="space-y-3">
          {view.rows.map((row) =>
            row.kind === "card" ? (
              <CardView
                key={row.position}
                card={row}
                open={open.has(row.label)}
                onToggle={() => onToggle(row.label)}
                repos={repos}
                trace={traces.get(outputRunId ?? -1)}
                showAll={showAllTrace}
                onShowAll={onShowAll}
              />
            ) : (
              <li
                key={row.position}
                className="rounded-lg border border-dashed border-amber-300 px-4 py-3 text-sm text-amber-800 dark:border-amber-800 dark:text-amber-300"
              >
                <span className="break-words font-medium">
                  <Text value={row.label} />
                </span>{" "}
                was left out: it could not be verified.
              </li>
            ),
          )}
        </ul>
      )}

      {view.notRepoWork.length > 0 && (
        <p className="break-words text-sm text-slate-500 dark:text-slate-400">
          The model classified {view.notRepoWork.length} of {view.total + view.notRepoWork.length} deadline(s) as not
          repository work (not checked): <Text value={view.notRepoWork.join(", ")} />
        </p>
      )}

      {view.traceRunIds.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-lg font-semibold">Tool-call trace</h2>
          {view.traceRunIds.map((id) => {
            const trace = traces.get(id);
            const failed = id !== outputRunId; // the only other run asked for is a failed latest run
            return (
              <details key={id} className="rounded-lg border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-900">
                <summary className="cursor-pointer text-sm">
                  {failed ? "The check that failed" : "The check shown"} (run {id})
                  {Array.isArray(trace) && `: ${trace.length} call(s)`}
                </summary>
                {trace === undefined && <p className="mt-2 text-sm text-slate-500">Loading the trace…</p>}
                {trace === "error" && <p className="mt-2 text-sm text-red-600">The trace could not be loaded.</p>}
                {Array.isArray(trace) && trace.length === 0 && (
                  <p className="mt-2 text-sm text-slate-500 dark:text-slate-400">No tool call was made.</p>
                )}
                {Array.isArray(trace) && trace.length > 0 && (
                  <ul className="mt-2 space-y-2">
                    {trace.map((call) => (
                      <TraceRow key={call.id} call={call} highlight={false} />
                    ))}
                  </ul>
                )}
              </details>
            );
          })}
        </section>
      )}
    </div>
  );
}


export function AssignmentTracker() {
  const controllerRef = useRef<TrackerController | null>(null);
  if (controllerRef.current === null) {
    controllerRef.current = new TrackerController({ api, now: () => Date.now(), sleep });
  }
  const controller = controllerRef.current;
  const [state, setState] = useState<TrackerState>(controller.state);
  const [now, setNow] = useState(() => Date.now());
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [traces, setTraces] = useState<Map<number, ToolCall[] | "error">>(new Map());
  const [showAllTrace, setShowAllTrace] = useState(false);
  const alive = useRef(true);
  const requested = useRef<Set<number>>(new Set());

  useEffect(() => {
    alive.current = true;
    controller.activate();
    const unsubscribe = controller.subscribe((next) => {
      setState(next);
      setNow(Date.now());
    });
    setState(controller.state);
    void controller.load();
    return () => {
      alive.current = false;
      unsubscribe();
      controller.dispose();
    };
  }, [controller]);

  // Keep the page honest without a click: a clock for the age warning, a reload every
  // minute while visible, and a reload when the tab comes back.
  useEffect(() => {
    const tick = setInterval(() => {
      setNow(Date.now());
      if (document.visibilityState === "visible") void controller.load();
    }, REFRESH_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") void controller.load();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      clearInterval(tick);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, [controller]);

  const view = useMemo(() => deriveView({ ...state, now }), [state, now]);
  const output: AgentOutput | null = state.output;

  // Which cards are open belongs to one run: a new run starts collapsed.
  const outputRunId = output?.run?.id ?? null;
  useEffect(() => {
    setOpen(new Set());
    setShowAllTrace(false);
  }, [outputRunId]);

  // Fetch each trace the view asks for, once per run.
  const wanted = view.traceRunIds.join(",");
  useEffect(() => {
    for (const id of view.traceRunIds) {
      if (requested.current.has(id)) continue;
      requested.current.add(id);
      api
        .toolCalls(id)
        .then((calls) => alive.current && setTraces((t) => new Map(t).set(id, calls)))
        .catch(() => alive.current && setTraces((t) => new Map(t).set(id, "error")));
    }
  }, [wanted]);

  return (
    <TrackerBody
      view={view}
      repos={reposOf(output)}
      traces={traces}
      outputRunId={outputRunId}
      open={open}
      showAllTrace={showAllTrace}
      actionError={state.actionError}
      onToggle={(label) =>
        setOpen((prev) => {
          const next = new Set(prev);
          if (next.has(label)) next.delete(label);
          else next.add(label);
          return next;
        })
      }
      onShowAll={() => setShowAllTrace(true)}
      onCheck={() => void controller.checkNow()}
    />
  );
}
