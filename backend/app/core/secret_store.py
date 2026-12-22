"""SecretStore — encrypted-at-rest storage for the GitLab Personal Access Token.

Design (and why):

- AES-256-GCM (authenticated encryption) from `cryptography`. The ciphertext
  is `version byte | 12-byte random nonce | ciphertext+tag`, stored in
  `credentials.encrypted_value`. A fresh nonce per save means saving the same
  token twice yields different bytes.
- The `credential_ref` is bound in as GCM associated data, so a ciphertext
  copied onto another row (or another ref) fails to decrypt instead of
  silently yielding a token.
- The key is NOT in the database. It comes from the `SECRET_KEY` environment
  variable if set, otherwise from a key file generated once (mode 0600) on a
  dedicated volume mounted into the backend (read-write) and the worker
  (read-only). A leaked database dump or `mysql_data` volume therefore holds
  only ciphertext; the attacker also needs the separate key volume.
- The token is never logged, never put in an exception message, and never
  returned by any API: `get()` is called only by the repo-fetch path, which
  hands it to git through an environment-variable header (see repo_fetch.py).
  Errors raised here are written for the user, so they are safe to surface in
  the UI (they become `Resource.ingest_error`).

A single stored PAT (credential_ref="gitlab-pat") covers the personal lecture
repo and any project repos the account can read.
"""

import base64
import binascii
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Credential

GITLAB_PAT_REF = "gitlab-pat"

_VERSION = b"\x01"
_NONCE_BYTES = 12
_KEY_BYTES = 32
_KEY_HELP = (
    'generate one with: python -c "import os,base64;'
    'print(base64.urlsafe_b64encode(os.urandom(32)).decode())"'
)


class SecretStoreError(Exception):
    """A credential problem. The message is safe to show the user."""


class NoTokenStored(SecretStoreError):
    """No token has been saved under this credential_ref."""


class SecretKeyError(SecretStoreError):
    """The encryption key is missing, malformed, or cannot open the stored token."""


def _decode_key(raw: str, where: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode(raw.strip().encode())
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != _KEY_BYTES:
        raise SecretKeyError(
            f"The encryption key in {where} is not a valid 32-byte "
            f"urlsafe-base64 value ({_KEY_HELP})."
        )
    return key


def _load_key(create: bool) -> bytes:
    """The AES key: SECRET_KEY if set, else the key file (made on first save)."""
    settings = get_settings()
    if settings.secret_key.strip():
        return _decode_key(settings.secret_key, "SECRET_KEY")

    path = Path(settings.secret_key_file)
    try:
        return _decode_key(path.read_text(), str(path))
    except FileNotFoundError:
        if not create:
            raise SecretKeyError(
                "The encryption key is missing, so the stored token cannot be "
                "decrypted. Enter the GitLab token again on the Resources page."
            ) from None

    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        encoded = base64.urlsafe_b64encode(os.urandom(_KEY_BYTES))
        # O_EXCL: if another process created the key first, use theirs.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
    except FileExistsError:
        pass
    except OSError as exc:
        raise SecretKeyError(
            f"Cannot create the encryption key file at {path} ({exc.strerror}). "
            "Mount a writable volume there or set SECRET_KEY."
        ) from None
    return _decode_key(path.read_text(), str(path))


class SecretStore:
    def __init__(self, db: Session) -> None:
        self.db = db

    def save(self, credential_ref: str, token: str) -> None:
        """Encrypt `token` and store it under `credential_ref`, replacing any
        token already there."""
        token = token.strip()
        if not token:
            raise SecretStoreError("The token is empty.")
        nonce = os.urandom(_NONCE_BYTES)
        sealed = AESGCM(_load_key(create=True)).encrypt(
            nonce, token.encode(), credential_ref.encode()
        )
        blob = _VERSION + nonce + sealed

        row = self._row(credential_ref)
        if row is None:
            self.db.add(Credential(credential_ref=credential_ref, encrypted_value=blob))
        else:
            row.encrypted_value = blob
        self.db.commit()

    def get(self, credential_ref: str) -> str:
        """The decrypted token. Raises NoTokenStored if none was saved and
        SecretKeyError if the key is missing or no longer matches."""
        row = self._row(credential_ref)
        if row is None or not row.encrypted_value:
            raise NoTokenStored(
                "No GitLab access token is stored, so this private repository "
                "cannot be fetched. Add a token under 'GitLab access token' on "
                "the Resources page, then click re-ingest."
            )
        blob = bytes(row.encrypted_value)
        nonce = blob[1 : 1 + _NONCE_BYTES]
        if blob[:1] != _VERSION or len(blob) <= 1 + _NONCE_BYTES:
            raise SecretKeyError(_UNREADABLE)
        try:
            plain = AESGCM(_load_key(create=False)).decrypt(
                nonce, blob[1 + _NONCE_BYTES :], credential_ref.encode()
            )
        except InvalidTag:
            raise SecretKeyError(_UNREADABLE) from None
        return plain.decode()

    def delete(self, credential_ref: str) -> bool:
        """Forget the token. Returns whether there was one."""
        row = self._row(credential_ref)
        if row is None:
            return False
        self.db.delete(row)
        self.db.commit()
        return True

    def updated_at(self, credential_ref: str):
        """When the token was last saved, or None. Never touches the key."""
        row = self._row(credential_ref)
        return row.updated_at if row is not None and row.encrypted_value else None

    def _row(self, credential_ref: str) -> Credential | None:
        return self.db.scalar(
            select(Credential).where(Credential.credential_ref == credential_ref)
        )


_UNREADABLE = (
    "The stored GitLab token cannot be decrypted with the current encryption "
    "key (the key changed or was lost). Enter the token again on the Resources page."
)
