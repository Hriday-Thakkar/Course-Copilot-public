import { useCallback, useEffect, useState } from "react";
import { api, type CredentialStatus } from "../lib/api";

// Enter / replace / remove the GitLab PAT. Write-only: the backend never
// returns the token, so this panel can only show whether one is stored.
export function GitlabTokenPanel({
  onChange,
}: {
  onChange?: (configured: boolean) => void;
}) {
  const [status, setStatus] = useState<CredentialStatus | null>(null);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ text: string; ok: boolean } | null>(null);

  const apply = useCallback(
    (next: CredentialStatus) => {
      setStatus(next);
      onChange?.(next.configured);
    },
    [onChange],
  );

  useEffect(() => {
    api.credentialStatus().then(apply).catch((e) => setMessage({ text: String(e), ok: false }));
  }, [apply]);

  async function save() {
    if (!token.trim()) return;
    setBusy(true);
    try {
      apply(await api.saveCredential(token));
      setMessage({
        text: "Token saved (encrypted). Click re-ingest on any repo that failed.",
        ok: true,
      });
    } catch (e) {
      setMessage({ text: String(e), ok: false });
    } finally {
      // Never keep the token in component state longer than the request.
      setToken("");
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      apply(await api.deleteCredential());
      setMessage({ text: "Token removed.", ok: true });
    } catch (e) {
      setMessage({ text: String(e), ok: false });
    } finally {
      setBusy(false);
    }
  }

  const configured = status?.configured ?? false;

  return (
    <section className="rounded-xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4 shadow-sm">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">GitLab access token</h2>
        {status && (
          <span
            className={`rounded-full px-2 py-0.5 text-xs ${
              configured
                ? "bg-emerald-100 dark:bg-emerald-900/50 text-emerald-700 dark:text-emerald-300"
                : "bg-amber-100 dark:bg-amber-900/50 text-amber-700 dark:text-amber-300"
            }`}
          >
            {configured ? "stored" : "not set"}
          </span>
        )}
        {configured && status?.updated_at && (
          <span className="text-xs text-slate-400 dark:text-slate-500">
            saved {new Date(status.updated_at + "Z").toLocaleString()}
          </span>
        )}
      </div>
      <form
        className="flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          save();
        }}
      >
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          className="min-w-64 flex-1 rounded border border-slate-300 dark:border-slate-600 dark:bg-slate-800 px-2 py-1.5 text-sm"
          placeholder={configured ? "paste a new token to replace it" : "glpat-…"}
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
        <button
          type="submit"
          disabled={busy || !token.trim()}
          className="rounded bg-blue-600 px-4 py-1.5 text-sm text-white hover:bg-blue-700 disabled:opacity-50"
        >
          {configured ? "Replace" : "Save"}
        </button>
        {configured && (
          <button
            type="button"
            onClick={remove}
            disabled={busy}
            className="rounded border border-red-300 dark:border-red-800 px-3 py-1.5 text-sm text-red-600 dark:text-red-400 hover:bg-red-50 dark:hover:bg-red-950/40 disabled:opacity-50"
          >
            Remove
          </button>
        )}
      </form>
      <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
        One personal access token (scope <code>read_repository</code>) covers
        your lecture repo and any project repo you can read. It is encrypted
        before it is stored and is never shown again.
      </p>
      {message && (
        <p
          className={`mt-2 text-xs ${
            message.ok
              ? "text-emerald-700 dark:text-emerald-300"
              : "text-red-600 dark:text-red-400"
          }`}
        >
          {message.text}
        </p>
      )}
    </section>
  );
}
