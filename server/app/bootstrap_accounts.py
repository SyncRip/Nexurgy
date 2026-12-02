"""Validated default-account credentials shared by CI packaging and runtime seed.

This module intentionally uses only the standard library: the Shell Runner can
prepare the Secret Manager payload without installing application dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

ACCOUNT_EMAILS: dict[str, str] = {
    "admin": "admin@partroute.test",
    "designer": "designer@partroute.test",
    "process": "process@partroute.test",
    "quoter": "quoter@partroute.test",
    "viewer": "viewer@partroute.test",
    "outsider": "outsider@partroute.test",
}
MIN_PASSWORD_LENGTH = 10
DEVELOPMENT_PASSWORD = "partroute-dev"
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_INVALID = "Invalid seed account configuration: supply six unique emails and non-development passwords of 10 to 200 characters."


def validate_accounts(value: object) -> dict[str, dict[str, str]]:
    """Validate without including supplied values in errors or tracebacks."""
    if not isinstance(value, dict) or set(value) != set(ACCOUNT_EMAILS):
        raise ValueError(_INVALID)
    accounts: dict[str, dict[str, str]] = {}
    for role in ACCOUNT_EMAILS:
        account = value[role]
        if not isinstance(account, dict) or set(account) != {"email", "password"}:
            raise ValueError(_INVALID)
        email, password = account["email"], account["password"]
        if not isinstance(email, str) or not isinstance(password, str):
            raise ValueError(_INVALID)
        email = email.strip().lower()
        if not _EMAIL.fullmatch(email) or len(email) > 320 or not MIN_PASSWORD_LENGTH <= len(password) <= 200 or password == DEVELOPMENT_PASSWORD:
            raise ValueError(_INVALID)
        accounts[role] = {"email": email, "password": password}
    if len({account["email"] for account in accounts.values()}) != len(accounts):
        raise ValueError(_INVALID)
    return accounts


def accounts_from_environment(environment: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """An individual password overrides the common initial password."""
    common = environment.get("SEED_DEFAULT_PASSWORD", "")
    return validate_accounts({
        role: {
            "email": environment.get(f"SEED_{role.upper()}_EMAIL") or email,
            "password": environment.get(f"SEED_{role.upper()}_PASSWORD") or common,
        }
        for role, email in ACCOUNT_EMAILS.items()
    })


def accounts_from_json(raw: str) -> dict[str, dict[str, str]]:
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        raise ValueError(_INVALID) from None
    return validate_accounts(value)


def write_config(path: Path, environment: Mapping[str, str]) -> None:
    accounts = accounts_from_environment(environment)
    # Refuse an existing path/symlink rather than following it with secret data.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as output:
        json.dump(accounts, output, ensure_ascii=False)
        output.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare private account bootstrap JSON for Secret Manager.")
    parser.add_argument("--write-config", type=Path, required=True)
    arguments = parser.parse_args()
    try:
        write_config(arguments.write_config, os.environ)
    except (ValueError, OSError):
        print("Unable to prepare seed account configuration; check account variables and the output path.", file=sys.stderr)
        return 1
    print("Prepared configuration for six default accounts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
