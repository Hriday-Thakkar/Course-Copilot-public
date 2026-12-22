import { useCallback, useEffect, useRef, useState } from "react";
import { getRenderer, UnknownArchetype } from "../archetypes/registry";
import { api, type AgentOutput } from "../lib/api";

const AGENT_ID = "catch_up_summarizer";
const POLL_MS = 1500;
const SLOW_AFTER_S = 45;

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// Local calendar day as YYYY-MM-DD (what <input type="date"> speaks).
function iso(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function daysAgo(n: number): string {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return iso(d);
}

// The API reports problems as `409 Conflict: {"detail": "..."}`; show the detail.
function messageOf(error: unknown): string {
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

interface Details {
  since?: string;
  until?: string | null;
  lectures_in_window?: number;
  lectures_summarized?: number;
  // The day of each section by output position. The heading in the payload has no
  // date (the verifier's judge drops a heading whose date its excerpts lack).
  section_days?: string[];
  skipped_undated?: { count: number; items: { id: number; title: string }[] };
}

const detailsOf = (output: AgentOutput | null): Details =>
  (output?.run?.verification_summary?.agent_details as Details | undefined) ?? {};

const windowLabel = (d: Details) =>
  d.since ? (d.until ? `${d.since} to ${d.until}` : `${d.since} onward`) : "";

function Banner({
  tone,
  children,
}: {
  tone: "error" | "warn" | "info";
  children: React.ReactNode;
}) {
  const colors = {
    error:
      "border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/40 text-red-700 dark:text-red-300",
    warn: "border-amber-200 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300",
    info: "border-slate-200 dark:border-slate-700 bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-200",
  }[tone];
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={`rounded border p-3 text-sm ${colors}`}
    >
      {children}
    </div>
  );
}

/** Items the summary could not place because nothing dates them. */
function Undated({
  skipped,
  onDated,
}: {
  skipped: NonNullable<Details["skipped_undated"]>;
  onDated: () => void;
}) {
  const [dates, setDates] = useState<Record<number, string>>({});
  const [saved, setSaved] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function save(id: number) {
    const date = dates[id];
    if (!date) return;
    setBusy(id);
    setError(null);
    try {
      // The edit replaces the item's whole metadata, so merge into the current one.
      const item = await api.resourceItem(id);
      await api.updateItemTags(id, item.tags, { ...item.meta, date });
      setSaved((s) => new Set(s).add(id));
      onDated();
    } catch (e) {
      setError(messageOf(e));
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="space-y-2 rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
      <h2 className="font-semibold">
        Skipped: no date ({skipped.count})
      </h2>
      <p className="text-sm text-slate-600 dark:text-slate-300">
        These items have no date, and no lecture number that is dated elsewhere, so
        they can't be placed in any window. Give one a date and it joins the next
        summary. Dating one item also dates the other items with the same lecture
        number.
      </p>
      <ul className="divide-y divide-slate-100 dark:divide-slate-800">
        {skipped.items.map((item) => (
          <li key={item.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
            <span className="min-w-0 flex-1 truncate" title={item.title}>
              {item.title}
            </span>
            {saved.has(item.id) ? (
              <span className="text-emerald-600 dark:text-emerald-400">
                Dated {dates[item.id]}
              </span>
            ) : (
              <>
                <input
                  type="date"
                  aria-label={`Date for ${item.title}`}
                  value={dates[item.id] ?? ""}
                  onChange={(e) => setDates((d) => ({ ...d, [item.id]: e.target.value }))}
                  className="rounded-md border border-slate-300 bg-white px-2 py-1 dark:border-slate-700 dark:bg-slate-900"
                />
                <button
                  onClick={() => save(item.id)}
                  disabled={!dates[item.id] || busy !== null}
                  className="rounded-md border border-slate-300 px-3 py-1 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800"
                >
                  {busy === item.id ? "Saving…" : "Set date"}
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      {skipped.count > skipped.items.length && (
        <p className="text-sm text-slate-500 dark:text-slate-400">
          …and {skipped.count - skipped.items.length} more.
        </p>
      )}
      {error && <Banner tone="error">{error}</Banner>}
    </div>
  );
}

export function CatchUp() {
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [phase, setPhase] = useState<"idle" | "generating">("idle");
  const [runStatus, setRunStatus] = useState<string | null>(null);
  const [waited, setWaited] = useState(0);
  const [output, setOutput] = useState<AgentOutput | null>(null);
  const [stale, setStale] = useState(false);
  // Whether the run just triggered was answered from the cache (the output
  // endpoint resolves a cache hit to the run that holds the items, so the
  // output's own run never says so).
  const [cached, setCached] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const alive = useRef(true);
  const filled = useRef(false);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // Show whatever the last run produced, and whether the material has changed since.
  const load = useCallback(async () => {
    try {
      const [out, agents] = await Promise.all([api.agentOutput(AGENT_ID), api.agents()]);
      if (!alive.current) return;
      setOutput(out);
      setStale(agents.find((a) => a.manifest.agent_id === AGENT_ID)?.stale ?? false);
      // Start the pickers on the window last used, once.
      const d = detailsOf(out);
      if (!filled.current && d.since) {
        filled.current = true;
        setSince(d.since);
        setUntil(d.until ?? "");
      }
    } catch (e) {
      if (alive.current) setError(messageOf(e));
    } finally {
      if (alive.current) setLoaded(true);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  async function generate(window: { since: string; until: string }, force: boolean) {
    if (!window.since) {
      setError("Pick the first day you missed.");
      return;
    }
    if (window.until && window.until < window.since) {
      setError('"To" can\'t be before "From".');
      return;
    }
    setError(null);
    setWaited(0);
    setCached(false);
    setPhase("generating");
    try {
      // Same window over the same material is served from cache (free and
      // instant); "Regenerate" forces a fresh summary.
      let run = await api.triggerRun(
        AGENT_ID,
        window.until ? { since: window.since, until: window.until } : { since: window.since },
        force,
      );
      setRunStatus(run.status);
      const started = Date.now();
      while (alive.current && run.status !== "succeeded" && run.status !== "failed") {
        await sleep(POLL_MS);
        if (!alive.current) return;
        run = await api.run(run.id);
        setRunStatus(run.status);
        setWaited(Math.round((Date.now() - started) / 1000));
      }
      if (!alive.current) return;
      if (run.status === "failed") {
        setError(run.error ?? "The catch-up could not be generated.");
        return;
      }
      setCached(run.from_cache);
      await load();
    } catch (e) {
      if (alive.current) setError(messageOf(e));
    } finally {
      if (alive.current) setPhase("idle");
    }
  }

  const busy = phase === "generating";
  const details = detailsOf(output);
  const run = output?.run ?? null;
  const items = output?.items ?? [];
  const summary = run?.verification_summary ?? null;
  const dropped = summary?.items_dropped ?? 0;
  const agentNotes = summary ? summary.notes.slice(dropped) : [];
  const skipped = details.skipped_undated;
  const hasDetails = details.since !== undefined;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold">Catch-Up</h1>
        <p className="text-sm text-slate-600 dark:text-slate-300">
          Missed a few classes? Pick the dates and get what was taught, lecture by
          lecture, each point tied to your own slides, readings and notes.
        </p>
      </div>

      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          generate({ since, until }, false);
        }}
      >
        <label className="text-sm">
          <span className="mb-1 block text-slate-600 dark:text-slate-300">From</span>
          <input
            type="date"
            required
            value={since}
            onChange={(e) => setSince(e.target.value)}
            className="rounded-md border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-900"
          />
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-slate-600 dark:text-slate-300">
            To <span className="text-slate-400">(optional)</span>
          </span>
          <input
            type="date"
            value={until}
            onChange={(e) => setUntil(e.target.value)}
            className="rounded-md border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-900"
          />
        </label>
        <div className="flex gap-1 text-sm">
          {[7, 14].map((n) => (
            <button
              key={n}
              type="button"
              onClick={() => {
                setSince(daysAgo(n));
                setUntil(iso(new Date()));
              }}
              className="rounded-md border border-slate-300 px-2 py-1.5 hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
            >
              Last {n} days
            </button>
          ))}
        </div>
        <button
          type="submit"
          disabled={busy || !since}
          className="rounded-md bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200"
        >
          {busy ? "Generating…" : "Generate catch-up"}
        </button>
        {busy && (
          <span className="text-sm text-slate-500 dark:text-slate-400">
            {runStatus ?? "queued"}…
            {waited >= SLOW_AFTER_S &&
              runStatus === "queued" &&
              " still waiting for the worker — is it running?"}
          </span>
        )}
      </form>

      {error && <Banner tone="error">{error}</Banner>}

      {loaded && run === null && !busy && (
        <p className="text-sm text-slate-500 dark:text-slate-400">
          No catch-up yet. Pick the days you missed and press Generate.
        </p>
      )}

      {run && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="text-lg font-semibold">
              {hasDetails ? `Catch-up: ${windowLabel(details)}` : "Latest catch-up"}
            </h2>
            {stale && (
              <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs text-amber-800 dark:bg-amber-900/50 dark:text-amber-300">
                out of date
              </span>
            )}
            {cached && (
              <span className="text-xs text-slate-500 dark:text-slate-400">
                from cache — your material hasn't changed
              </span>
            )}
          </div>

          {stale && (
            <Banner tone="warn">
              <div className="flex flex-wrap items-center gap-3">
                <span>
                  Your course material or its dates changed since this was written.
                </span>
                <button
                  disabled={busy || !hasDetails}
                  onClick={() =>
                    generate({ since: details.since ?? since, until: details.until ?? "" }, true)
                  }
                  className="rounded-md border border-amber-400 px-3 py-1 hover:bg-amber-100 disabled:opacity-50 dark:border-amber-700 dark:hover:bg-amber-900/50"
                >
                  Regenerate
                </button>
              </div>
            </Banner>
          )}

          {hasDetails && (
            <p className="text-sm text-slate-600 dark:text-slate-300">
              {details.lectures_summarized} of {details.lectures_in_window} lecture(s) in
              the window summarized
              {dropped > 0 && `; ${dropped} section(s) failed verification and were left out`}
              . Everything shown was checked against the passage it cites.
            </p>
          )}
          {agentNotes.map((note, i) => (
            <Banner key={i} tone="info">
              {note}
            </Banner>
          ))}

          {items.length > 0 ? (
            <div className="rounded-lg border border-slate-200 bg-white px-4 py-2 dark:border-slate-800 dark:bg-slate-900">
              {items.map((item) => {
                const Renderer = getRenderer(item.archetype);
                const day = details.section_days?.[item.position];
                const heading = item.payload.heading;
                const payload =
                  day && typeof heading === "string"
                    ? { ...item.payload, heading: `${heading} · ${day}` }
                    : item.payload;
                return Renderer ? (
                  <Renderer key={item.id} payload={payload} />
                ) : (
                  <UnknownArchetype key={item.id} archetype={item.archetype} />
                );
              })}
            </div>
          ) : (
            <p className="text-sm text-slate-500 dark:text-slate-400">
              Nothing to show for this window.
            </p>
          )}

          {skipped && skipped.count > 0 && (
            <Undated skipped={skipped} onDated={load} />
          )}
        </div>
      )}
    </div>
  );
}
