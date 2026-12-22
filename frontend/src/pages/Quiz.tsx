import { useCallback, useEffect, useRef, useState } from "react";
import { SourceRefs } from "../archetypes/SourceRefs";
import {
  api,
  type QuizAttempt,
  type QuizAttemptSummary,
  type QuizQuestion,
} from "../lib/api";

const POLL_MS = 1500;
const SLOW_AFTER_S = 45;
const PLACEHOLDER =
  "e.g. Quiz me on lectures 1-3 with 10 multiple choice questions";

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

// The API reports problems as `409 Conflict: {"detail": "..."}`; show the detail.
function messageOf(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  const body = raw.slice(raw.indexOf(": ") + 2);
  try {
    const detail = JSON.parse(body).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return detail.map((d) => d.msg ?? String(d)).join("; ");
  } catch {
    /* not JSON: fall through */
  }
  return raw;
}

// The server stores naive UTC timestamps.
function when(timestamp: string): string {
  const utc = /Z|[+-]\d\d:\d\d$/.test(timestamp) ? timestamp : timestamp + "Z";
  return new Date(utc).toLocaleString();
}

const letter = (i: number) => String.fromCharCode(65 + i);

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
    <div role={tone === "error" ? "alert" : "status"} className={`rounded border p-3 text-sm ${colors}`}>
      {children}
    </div>
  );
}

function TopicChip({ topic }: { topic: string }) {
  return (
    <span className="rounded-full bg-slate-100 dark:bg-slate-800 px-2 py-0.5 text-xs text-slate-600 dark:text-slate-300">
      {topic}
    </span>
  );
}

/** What was asked for, what was delivered, and why (the agent's own words). */
function Disclosure({ attempt }: { attempt: QuizAttempt }) {
  const short = attempt.requested !== null && attempt.total < attempt.requested;
  if (!short && attempt.notes.length === 0 && !attempt.scope_label) return null;
  return (
    <Banner tone={short ? "warn" : "info"}>
      {short && (
        <p className="font-medium">
          Showing {attempt.total} of {attempt.requested} requested questions — only
          these could be verified against your course material.
        </p>
      )}
      {attempt.scope_label && <p>Scope: {attempt.scope_label}</p>}
      {attempt.notes.map((note, i) => (
        <p key={i}>{note}</p>
      ))}
    </Banner>
  );
}

function Taking({
  attempt,
  onSubmitted,
}: {
  attempt: QuizAttempt;
  onSubmitted: (result: QuizAttempt) => void;
}) {
  const [answers, setAnswers] = useState<Record<number, number>>({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const answered = Object.keys(answers).length;
  const unanswered = attempt.total - answered;

  async function submit() {
    if (
      unanswered > 0 &&
      !window.confirm(`${unanswered} unanswered question(s) will count as wrong. Submit anyway?`)
    ) {
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const result = await api.submitQuizAttempt(
        attempt.id,
        attempt.questions.map((q) => ({
          question_id: q.id,
          choice_index: answers[q.id] ?? null,
        })),
      );
      onSubmitted(result);
    } catch (e) {
      setError(messageOf(e));
      setSubmitting(false);
    }
  }

  return (
    <div className="space-y-4">
      <Disclosure attempt={attempt} />
      <ol className="space-y-4">
        {attempt.questions.map((q, n) => (
          <li
            key={q.id}
            className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4"
          >
            <fieldset>
              <legend className="mb-2 flex flex-wrap items-center gap-2 font-medium">
                <span className="text-slate-400">{n + 1}.</span>
                <span>{q.question}</span>
                <TopicChip topic={q.topic} />
              </legend>
              <div className="space-y-1">
                {q.choices.map((choice, i) => (
                  <label
                    key={i}
                    className={`flex cursor-pointer items-start gap-2 rounded px-2 py-1 text-sm hover:bg-slate-50 dark:hover:bg-slate-800 ${
                      answers[q.id] === i ? "bg-blue-50 dark:bg-blue-950/40" : ""
                    }`}
                  >
                    <input
                      type="radio"
                      name={`q-${q.id}`}
                      checked={answers[q.id] === i}
                      onChange={() => setAnswers((a) => ({ ...a, [q.id]: i }))}
                      className="mt-1"
                    />
                    <span>
                      <span className="mr-1 text-slate-400">{letter(i)}.</span>
                      {choice}
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          </li>
        ))}
      </ol>
      {error && <Banner tone="error">{error}</Banner>}
      <div className="flex items-center gap-3">
        <button
          onClick={submit}
          disabled={submitting}
          className="rounded-md bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200"
        >
          {submitting ? "Scoring…" : "Submit answers"}
        </button>
        <span className="text-sm text-slate-500 dark:text-slate-400">
          {answered} of {attempt.total} answered
        </span>
      </div>
    </div>
  );
}

function ReviewedQuestion({ q, n }: { q: QuizQuestion; n: number }) {
  const review = q.review!;
  return (
    <li
      className={`rounded-lg border p-4 ${
        review.is_correct
          ? "border-emerald-200 dark:border-emerald-900 bg-white dark:bg-slate-900"
          : "border-red-200 dark:border-red-900 bg-white dark:bg-slate-900"
      }`}
    >
      <div className="mb-2 flex flex-wrap items-center gap-2 font-medium">
        <span className="text-slate-400">{n + 1}.</span>
        <span>{q.question}</span>
        <TopicChip topic={q.topic} />
        <span
          className={`text-sm ${review.is_correct ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}`}
        >
          {review.is_correct ? "✓ Correct" : "✗ Wrong"}
        </span>
      </div>
      <ol className="space-y-1">
        {q.choices.map((choice, i) => {
          const isRight = i === review.correct_index;
          const isYours = i === review.student_answer_index;
          return (
            <li
              key={i}
              className={`rounded px-2 py-1 text-sm ${
                isRight
                  ? "bg-emerald-100 dark:bg-emerald-900/50 text-emerald-800 dark:text-emerald-300"
                  : isYours
                    ? "bg-red-100 dark:bg-red-900/50 text-red-800 dark:text-red-300"
                    : "text-slate-600 dark:text-slate-300"
              }`}
            >
              {letter(i)}. {choice}
              {isRight && " — correct answer"}
              {isYours && " — your answer"}
            </li>
          );
        })}
      </ol>
      {review.student_answer_index === null && (
        <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">You left this blank.</p>
      )}
      {review.source_refs.map((ref, i) =>
        ref.excerpt ? (
          <blockquote
            key={i}
            className="mt-2 border-l-4 border-blue-300 dark:border-blue-800 bg-blue-50 dark:bg-blue-950/50 p-2 text-sm italic"
          >
            “{ref.excerpt}”
          </blockquote>
        ) : null,
      )}
      <SourceRefs refs={review.source_refs.map((r) => ({
        resource_item_id: r.resource_item_id,
        ...(r.excerpt ? { excerpt: r.excerpt } : {}),
      }))} />
    </li>
  );
}

function Results({
  attempt,
  onRetake,
  onNew,
}: {
  attempt: QuizAttempt;
  onRetake: (() => void) | null;
  onNew: () => void;
}) {
  const score = attempt.score ?? 0;
  const wrongCount = attempt.questions.filter((q) => !q.review!.is_correct).length;
  const [onlyWrong, setOnlyWrong] = useState(wrongCount > 0);
  const shown = attempt.questions
    .map((q, n) => ({ q, n }))
    .filter(({ q }) => !onlyWrong || !q.review!.is_correct);

  return (
    <div className="space-y-4">
      <Disclosure attempt={attempt} />
      <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4">
        <div className="text-3xl font-semibold">
          {score} / {attempt.total}
          <span className="ml-2 text-lg font-normal text-slate-500 dark:text-slate-400">
            {attempt.total ? Math.round((100 * score) / attempt.total) : 0}%
          </span>
        </div>
        {attempt.topics.length > 0 && (
          <div className="mt-3 space-y-1">
            <div className="text-xs uppercase tracking-wide text-slate-500 dark:text-slate-400">
              By topic, weakest first
            </div>
            {attempt.topics.map((t) => (
              <div key={t.topic} className="flex items-center gap-2 text-sm">
                <span className="w-40 truncate" title={t.topic}>
                  {t.topic}
                </span>
                <div className="h-2 flex-1 rounded bg-slate-100 dark:bg-slate-800">
                  <div
                    className="h-2 rounded bg-emerald-500"
                    style={{ width: `${(100 * t.correct) / t.total}%` }}
                  />
                </div>
                <span className="w-12 text-right text-slate-500 dark:text-slate-400">
                  {t.correct}/{t.total}
                </span>
              </div>
            ))}
          </div>
        )}
        <div className="mt-4 flex flex-wrap gap-2">
          {onRetake && (
            <button
              onClick={onRetake}
              className="rounded-md border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              Retake this quiz
            </button>
          )}
          <button
            onClick={onNew}
            className="rounded-md border border-slate-300 dark:border-slate-700 px-3 py-1.5 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
          >
            New quiz
          </button>
          {wrongCount > 0 && (
            <button
              onClick={() => setOnlyWrong((v) => !v)}
              className="rounded-md px-3 py-1.5 text-sm text-blue-600 hover:underline dark:text-blue-400"
            >
              {onlyWrong ? "Show all questions" : "Show only the ones I got wrong"}
            </button>
          )}
        </div>
      </div>
      <h2 className="text-lg font-semibold">
        {onlyWrong ? `Review: ${wrongCount} wrong` : "Review"}
      </h2>
      {shown.length === 0 ? (
        <p className="text-sm text-slate-500 dark:text-slate-400">Every answer was correct.</p>
      ) : (
        <ol className="space-y-4">
          {shown.map(({ q, n }) => (
            <ReviewedQuestion key={q.id} q={q} n={n} />
          ))}
        </ol>
      )}
    </div>
  );
}

export function Quiz() {
  const [text, setText] = useState("");
  const [phase, setPhase] = useState<"idle" | "generating" | "starting">("idle");
  const [runStatus, setRunStatus] = useState<string | null>(null);
  const [waited, setWaited] = useState(0);
  const [attempt, setAttempt] = useState<QuizAttempt | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [history, setHistory] = useState<QuizAttemptSummary[]>([]);
  const [hasQuiz, setHasQuiz] = useState(false);
  const alive = useRef(true);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await api.quizAttempts());
    } catch {
      /* the history is a convenience; the quiz still works without it */
    }
  }, []);

  useEffect(() => {
    refreshHistory();
  }, [refreshHistory]);

  async function generate(force: boolean) {
    const request = text.trim();
    if (!request) return;
    setError(null);
    setAttempt(null);
    setWaited(0);
    setPhase("generating");
    try {
      // Same request, same material: the harness serves it from cache (free
      // and instant). "Make a fresh one" forces a new run.
      let run = await api.triggerRun("quiz_agent", { text: request }, force);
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
        setError(run.error ?? "The quiz could not be generated.");
        return;
      }
      setPhase("starting");
      const fresh = await api.startQuizAttempt(run.id);
      if (!alive.current) return;
      setAttempt(fresh);
      setHasQuiz(true);
      refreshHistory();
    } catch (e) {
      if (alive.current) setError(messageOf(e));
    } finally {
      if (alive.current) setPhase("idle");
    }
  }

  async function open(id: number) {
    setError(null);
    try {
      setAttempt(await api.quizAttempt(id));
    } catch (e) {
      setError(messageOf(e));
    }
  }

  async function retake(runId: number) {
    setError(null);
    try {
      setAttempt(await api.startQuizAttempt(runId));
      refreshHistory();
    } catch (e) {
      setError(messageOf(e));
    }
  }

  const busy = phase !== "idle";

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">Quiz</h1>

      <div className="space-y-2">
        <label htmlFor="quiz-request" className="text-sm text-slate-600 dark:text-slate-300">
          Describe the quiz you want, in your own words.
        </label>
        <textarea
          id="quiz-request"
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={3}
          maxLength={1000}
          placeholder={PLACEHOLDER}
          className="w-full rounded-md border border-slate-300 bg-white p-2 text-sm dark:border-slate-700 dark:bg-slate-900"
        />
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={() => generate(false)}
            disabled={busy || !text.trim()}
            className="rounded-md bg-slate-900 px-4 py-2 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200"
          >
            {phase === "idle" ? "Generate quiz" : "Generating…"}
          </button>
          {hasQuiz && (
            <button
              onClick={() => generate(true)}
              disabled={busy || !text.trim()}
              className="rounded-md border border-slate-300 px-3 py-2 text-sm hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800"
              title="Ask for a fresh set of questions instead of reusing the last one"
            >
              Make a fresh one
            </button>
          )}
          {phase === "generating" && (
            <span className="text-sm text-slate-500 dark:text-slate-400">
              {runStatus ?? "queued"}…
              {waited >= SLOW_AFTER_S && runStatus === "queued" &&
                " still waiting for the worker — is it running?"}
            </span>
          )}
        </div>
      </div>

      {error && <Banner tone="error">{error}</Banner>}

      {attempt &&
        (attempt.completed_at ? (
          <Results
            attempt={attempt}
            onRetake={attempt.agent_run_id !== null ? () => retake(attempt.agent_run_id!) : null}
            onNew={() => {
              setAttempt(null);
              setText("");
              setHasQuiz(false);
            }}
          />
        ) : (
          <Taking
            key={attempt.id}
            attempt={attempt}
            onSubmitted={(result) => {
              setAttempt(result);
              refreshHistory();
            }}
          />
        ))}

      {history.length > 0 && (
        <div className="space-y-2">
          <h2 className="text-lg font-semibold">Past attempts</h2>
          <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white dark:divide-slate-800 dark:border-slate-800 dark:bg-slate-900">
            {history.map((h) => (
              <li key={h.id} className="flex items-center gap-3 px-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate" title={h.raw_request}>
                  {h.raw_request || "(no request recorded)"}
                </span>
                <span className="text-slate-500 dark:text-slate-400">{when(h.created_at)}</span>
                <span className="w-20 text-right font-medium">
                  {h.completed_at ? `${h.score}/${h.total}` : "in progress"}
                </span>
                <button
                  onClick={() => open(h.id)}
                  className="text-blue-600 hover:underline dark:text-blue-400"
                >
                  {h.completed_at ? "Review" : "Resume"}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
