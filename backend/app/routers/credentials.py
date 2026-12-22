"""Enter, replace, check and remove the GitLab PAT.

Write-only by design: no endpoint ever returns the token, only whether one is
stored and when it was last saved. The token reaches the backend over the
request body (never the URL, so it stays out of access logs) and goes
straight into SecretStore.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.secret_store import GITLAB_PAT_REF, SecretStore, SecretStoreError
from app.database import get_db
from app.schemas.api import CredentialSet, CredentialStatus

router = APIRouter(prefix="/api/credentials", tags=["credentials"])

# Only the one account-scoped PAT is storable; arbitrary refs are refused.
KNOWN_REFS = {GITLAB_PAT_REF}


def _check_ref(credential_ref: str) -> None:
    if credential_ref not in KNOWN_REFS:
        raise HTTPException(404, "unknown credential")


def _status(db: Session, credential_ref: str) -> CredentialStatus:
    updated = SecretStore(db).updated_at(credential_ref)
    return CredentialStatus(
        credential_ref=credential_ref,
        configured=updated is not None,
        updated_at=updated,
    )


@router.get("/{credential_ref}")
def credential_status(
    credential_ref: str, db: Session = Depends(get_db)
) -> CredentialStatus:
    _check_ref(credential_ref)
    return _status(db, credential_ref)


@router.put("/{credential_ref}")
def set_credential(
    credential_ref: str, body: CredentialSet, db: Session = Depends(get_db)
) -> CredentialStatus:
    """Store the token, replacing any existing one."""
    _check_ref(credential_ref)
    try:
        SecretStore(db).save(credential_ref, body.token.get_secret_value())
    except SecretStoreError as exc:
        raise HTTPException(422, str(exc)) from None
    return _status(db, credential_ref)


@router.delete("/{credential_ref}")
def delete_credential(
    credential_ref: str, db: Session = Depends(get_db)
) -> CredentialStatus:
    _check_ref(credential_ref)
    SecretStore(db).delete(credential_ref)
    return _status(db, credential_ref)
