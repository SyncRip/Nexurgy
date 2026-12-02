"""Self-service password changes and bearer-session revocation."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..errors import bad_request, not_found
from ..models import AuthToken, User
from ..security import current_user, hash_password, verify_password


def change(
    db: Session,
    user: User,
    *,
    token: str,
    current_password: str,
    new_password: str,
    confirm_password: str,
) -> None:
    """Replace ``user``'s password and expire every bearer session atomically.

    The user row lock serializes concurrent password changes and login token
    issuance. Rechecking the acting token after acquiring the lock prevents a
    request that waited on a prior change from reusing a revoked session.
    """
    if new_password != confirm_password:
        raise bad_request("password_mismatch", "new passwords do not match")

    target = db.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if target is None:
        raise not_found("user")

    current_user(token=token, db=db)
    if not verify_password(target.password_hash, current_password):
        raise bad_request("current_password_incorrect", "current password is incorrect")

    target.password_hash = hash_password(new_password)
    db.execute(
        update(AuthToken)
        .where(AuthToken.user_id == target.id, AuthToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )
