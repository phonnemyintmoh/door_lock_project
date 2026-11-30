from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path


HASH_ITERATIONS = 600_000
MAX_WRONG_ATTEMPTS = 5
LOCKOUT_SECONDS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _hash_secret(secret: str, salt: bytes | None = None) -> tuple[str, str]:
    if not secret:
        raise ValueError("The password or passcode cannot be empty")
    actual_salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", secret.encode("utf-8"), actual_salt, HASH_ITERATIONS
    )
    return actual_salt.hex(), digest.hex()


def _secret_matches(secret: str, salt_hex: str, expected_hex: str) -> bool:
    _, candidate_hex = _hash_secret(secret, bytes.fromhex(salt_hex))
    return hmac.compare_digest(candidate_hex, expected_hex)


class PasscodeService:
    """Owns the guest-passcode database and exposes the integration methods."""

    def __init__(self, database_path: str | Path = "passcode.db") -> None:
        self.database_path = str(database_path)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS admins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_salt TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS guest_passcodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guest_name TEXT NOT NULL,
                    code_salt TEXT NOT NULL,
                    code_hash TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_by INTEGER REFERENCES admins(id),
                    created_at TEXT NOT NULL,
                    used_at TEXT,
                    revoked_at TEXT
                );
                CREATE TABLE IF NOT EXISTS passcode_attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    passcode_id INTEGER REFERENCES guest_passcodes(id),
                    succeeded INTEGER NOT NULL,
                    attempted_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_attempts_time
                    ON passcode_attempts (succeeded, attempted_at);
                """,
            )

    def create_admin(self, username: str, password: str) -> int:
        normalized_username = username.strip()
        if not normalized_username:
            raise ValueError("Administrator username cannot be empty")
        if len(password) < 8:
            raise ValueError("Administrator password must contain at least 8 characters")
        salt, password_hash = _hash_secret(password)
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO admins (username, password_salt, password_hash, created_at) VALUES (?, ?, ?, ?)",
                (normalized_username, salt, password_hash, _timestamp(_now())),
            )
        return int(cursor.lastrowid)

    def authenticate_admin(self, username: str, password: str) -> int | None:
        with self._connect() as connection:
            admin = connection.execute(
                "SELECT id, password_salt, password_hash FROM admins WHERE username = ?",
                (username.strip(),),
            ).fetchone()
        if admin and _secret_matches(
            password, admin["password_salt"], admin["password_hash"]
        ):
            return int(admin["id"])
        return None

    def generate_passcode(
        self,
        admin_username: str,
        admin_password: str,
        guest_name: str,
        valid_minutes: int = 10,
    ) -> dict:
        admin_id = self.authenticate_admin(admin_username, admin_password)
        if admin_id is None:
            raise PermissionError("Administrator authentication failed")
        return self.issue_passcode(guest_name, valid_minutes, admin_id)

    def issue_passcode(
        self, guest_name: str, valid_minutes: int = 10, admin_id: int | None = None
    ) -> dict:
        """Creates a one-time code. Callers must have authenticated the administrator already."""
        normalized_guest_name = guest_name.strip()
        if not normalized_guest_name:
            raise ValueError("Guest name cannot be empty")
        if not 1 <= valid_minutes <= 1440:
            raise ValueError("Validity must be between 1 minute and 24 hours")

        code = f"{secrets.randbelow(1_000_000):06d}"
        salt, code_hash = _hash_secret(code)
        created_at = _now()
        expires_at = created_at + timedelta(minutes=valid_minutes)
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO guest_passcodes (guest_name, code_salt, code_hash, expires_at, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    normalized_guest_name,
                    salt,
                    code_hash,
                    _timestamp(expires_at),
                    admin_id,
                    _timestamp(created_at),
                ),
            )
        return {
            "passcode_id": int(cursor.lastrowid),
            "guest_name": normalized_guest_name,
            "passcode": code,
            "expires_at": _timestamp(expires_at),
        }

    def verify_passcode(self, code: str) -> dict:
    
        if not (code.isdigit() and len(code) == 6):
            return {"result": "denied", "reason": "invalid_format"}

        now = _now()
        lockout_start = now - timedelta(seconds=LOCKOUT_SECONDS)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            recent_failures = connection.execute(
                "SELECT COUNT(*) FROM passcode_attempts WHERE succeeded = 0 AND attempted_at >= ?",
                (_timestamp(lockout_start),),
            ).fetchone()[0]
            if recent_failures >= MAX_WRONG_ATTEMPTS:
                return {"result": "denied", "reason": "temporarily_locked"}

            candidates = connection.execute(
                "SELECT id, guest_name, code_salt, code_hash FROM guest_passcodes WHERE used_at IS NULL AND revoked_at IS NULL AND expires_at > ?",
                (_timestamp(now),),
            ).fetchall()

            for candidate in candidates:
                if _secret_matches(
                    code, candidate["code_salt"], candidate["code_hash"]
                ):
                    connection.execute(
                        "UPDATE guest_passcodes SET used_at = ? WHERE id = ?",
                        (_timestamp(now), candidate["id"]),
                    )
                    connection.execute(
                        "INSERT INTO passcode_attempts (passcode_id, succeeded, attempted_at) VALUES (?, 1, ?)",
                        (candidate["id"], _timestamp(now)),
                    )
                    return {
                        "result": "granted",
                        "reason": "valid_passcode",
                        "passcode_id": int(candidate["id"]),
                        "guest_name": candidate["guest_name"],
                    }

            connection.execute(
                "INSERT INTO passcode_attempts (passcode_id, succeeded, attempted_at) VALUES (NULL, 0, ?)",
                (_timestamp(now),),
            )
            return {"result": "denied", "reason": "invalid_or_expired"}

    def revoke_passcode(
        self,
        admin_username: str,
        admin_password: str,
        passcode_id: int,
    ) -> bool:
        admin_id = self.authenticate_admin(admin_username, admin_password)
        if admin_id is None:
            raise PermissionError("Administrator authentication failed")
        return self.cancel_passcode(passcode_id)

    def cancel_passcode(self, passcode_id: int) -> bool:
        """Revokes an unused code. Callers must have authenticated the administrator already."""
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE guest_passcodes SET revoked_at = ? WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
                (_timestamp(_now()), passcode_id),
            )
        return cursor.rowcount == 1

    def list_passcodes(
        self, admin_username: str, admin_password: str
    ) -> list[dict]:
        admin_id = self.authenticate_admin(admin_username, admin_password)
        if admin_id is None:
            raise PermissionError("Administrator authentication failed")
        return self.all_passcodes()

    def active_count(self) -> int:
        with self._connect() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM guest_passcodes WHERE used_at IS NULL AND revoked_at IS NULL AND expires_at > ?",
                (_timestamp(_now()),),
            ).fetchone()[0]

    def all_passcodes(self) -> list[dict]:
        """Every code, newest first, without hashes. Callers must have authenticated the administrator already."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, guest_name, expires_at, created_by, created_at, used_at, revoked_at FROM guest_passcodes ORDER BY id DESC",
            ).fetchall()
        return [dict(row) for row in rows]


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="passcode.db")
    commands = parser.add_subparsers(dest="command", required=True)

    setup = commands.add_parser("setup-admin")
    setup.add_argument("username")

    generate = commands.add_parser("generate")
    generate.add_argument("admin_username")
    generate.add_argument("guest_name")
    generate.add_argument("--minutes", type=int, default=10)

    verify = commands.add_parser("verify")
    verify.add_argument("passcode")

    listing = commands.add_parser("list")
    listing.add_argument("admin_username")

    revoke = commands.add_parser("revoke")
    revoke.add_argument("admin_username")
    revoke.add_argument("passcode_id", type=int)
    return parser


def main() -> None:
    args = _build_cli().parse_args()
    service = PasscodeService(args.database)

    if args.command == "setup-admin":
        password = getpass.getpass("New administrator password: ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            raise SystemExit("Passwords do not match")
        print({"admin_id": service.create_admin(args.username, password)})
    elif args.command == "generate":
        password = getpass.getpass("Administrator password: ")
        print(
            service.generate_passcode(
                args.admin_username, password, args.guest_name, args.minutes
            )
        )
    elif args.command == "verify":
        print(service.verify_passcode(args.passcode))
    elif args.command == "list":
        password = getpass.getpass("Administrator password: ")
        for item in service.list_passcodes(args.admin_username, password):
            print(item)
    elif args.command == "revoke":
        password = getpass.getpass("Administrator password: ")
        print(
            {
                "revoked": service.revoke_passcode(
                    args.admin_username, password, args.passcode_id
                )
            }
        )


if __name__ == "__main__":
    main()

