# SecretStore: how the GitLab token is kept

One account-scoped GitLab personal access token (`credential_ref = "gitlab-pat"`) covers the lecture repo and any project repo the student can read.

## Where the token goes

| Place | What is there |
|---|---|
| `credentials.encrypted_value` (DB) | `version byte | 12-byte nonce | AES-256-GCM ciphertext+tag`. Never the token. |
| Key | `SECRET_KEY` env var if set, otherwise a key file generated once (mode 0600) in the `secrets` Docker volume at `/data/secrets/secret.key`. |
| Repo clones (`/data/repos`) | The token is not in them. Git gets it as an `http.extraHeader` through environment variables for that one process, so `.git/config` never holds it. |
| Logs, API responses, error messages | Never. The PAT endpoints are write-only (they report "stored: yes/no" and a timestamp). Git's stderr is scrubbed of the raw token and of its Basic-auth form before it becomes `ingest_error`. |

## Design choices

- **AES-256-GCM, with the `credential_ref` as associated data.** Authenticated encryption means a flipped bit is detected rather than decrypted into garbage. Binding the ref means a ciphertext copied onto another row fails to open.
- **The key is not next to the ciphertext.** The database lives on `mysql_data`; the key lives on the separate `secrets` volume (or in the environment). A leaked DB dump or `mysql_data` volume holds only ciphertext. The worker mounts `secrets` read-only: only the backend can create the key.
- **Zero-config by default, overridable.** A fresh checkout works without editing `.env`: the first save creates the key. Setting `SECRET_KEY` hands key management to the student instead.
- **Losing the key is recoverable.** `get()` then raises an error saying the token cannot be decrypted and to enter it again, and saving replaces the unreadable row.
- **Honest failure.** With no token stored, a private repo resource shows "No GitLab access token is stored ... Add a token under 'GitLab access token' on the Resources page, then click re-ingest." Public repos never touch SecretStore.

## Limits (what this does not protect against)

Anyone who can read both the database and the `secrets` volume (or the backend container's environment) can decrypt the token. That matches the threat model for a single-user local tool: it protects against database dumps, backups, file greps, logs and clones, not against full compromise of the host.

## Entering the token

Resources page, "GitLab access token" panel: paste, Save (or Replace), Remove. API: `PUT/GET/DELETE /api/credentials/gitlab-pat`.
