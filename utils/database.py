"""Persistent SQLite database for agreements, verifications, guild members, settings, and audit log."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import uuid4

import aiosqlite
from cryptography.fernet import Fernet

DB_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
DB_PATH = os.path.join(DB_DIR, "agegate.db")


class Database:
    def __init__(self, encryption_key: str) -> None:
        self._db: Optional[aiosqlite.Connection] = None
        self._fernet = Fernet(
            encryption_key.encode() if isinstance(encryption_key, str) else encryption_key
        )

    # ── Encryption helpers ─────────────────────────────────────────

    def _encrypt(self, value: Any) -> Optional[str]:
        if value is None:
            return None
        return self._fernet.encrypt(str(value).encode()).decode()

    def _decrypt(self, token: Optional[str]) -> Optional[str]:
        if token is None:
            return None
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except Exception:
            return None

    @staticmethod
    def _hash_api_key(api_key: str) -> str:
        return hashlib.sha256(api_key.encode()).hexdigest()

    # ── Connection ─────────────────────────────────────────────────

    async def connect(self) -> None:
        os.makedirs(DB_DIR, exist_ok=True)
        self._db = await aiosqlite.connect(DB_PATH)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA foreign_keys=ON")
        await self._init_tables()
        # Restrict DB file permissions
        try:
            os.chmod(DB_PATH, 0o600)
        except OSError:
            pass

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    # ── Schema ────────────────────────────────────────────────────

    async def _init_tables(self) -> None:
        await self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS agreements (
                agreement_id  TEXT PRIMARY KEY,
                user_id       INTEGER NOT NULL UNIQUE,
                document_text TEXT NOT NULL,
                document_hash TEXT NOT NULL,
                signed_at     TEXT NOT NULL,
                version       INTEGER DEFAULT 1,
                revoked       INTEGER DEFAULT 0,
                revoked_at    TEXT DEFAULT NULL
            );

            CREATE TABLE IF NOT EXISTS verifications (
                verification_id TEXT PRIMARY KEY,
                user_id         INTEGER NOT NULL UNIQUE,
                age_detected    TEXT,
                dob_extracted   TEXT,
                tamper_score    REAL,
                confidence      REAL,
                image_hash      TEXT,
                flags           TEXT DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS guild_members (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       INTEGER NOT NULL,
                guild_id      INTEGER NOT NULL,
                guild_name    TEXT NOT NULL,
                joined_at     TEXT NOT NULL,
                role_assigned INTEGER DEFAULT 1,
                UNIQUE(user_id, guild_id)
            );

            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id      INTEGER PRIMARY KEY,
                guild_name    TEXT NOT NULL,
                owner_id      INTEGER NOT NULL,
                api_key_hash  TEXT UNIQUE,
                webhook_url   TEXT DEFAULT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                action    TEXT NOT NULL,
                user_id   INTEGER,
                guild_id  INTEGER,
                details   TEXT,
                actor_id  INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_agreements_user ON agreements(user_id);
            CREATE INDEX IF NOT EXISTS idx_verifications_user ON verifications(user_id);
            CREATE INDEX IF NOT EXISTS idx_guild_members_user ON guild_members(user_id);
            CREATE INDEX IF NOT EXISTS idx_guild_members_guild ON guild_members(guild_id);
            CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id);
            CREATE INDEX IF NOT EXISTS idx_audit_guild ON audit_log(guild_id);
            """
        )

    # ── Agreements ────────────────────────────────────────────────

    async def save_agreement(
        self,
        user_id: int,
        document_text: str,
        document_hash: str,
        version: int = 1,
    ) -> str:
        agreement_id = uuid4().hex[:16]
        now = datetime.now(timezone.utc).isoformat()
        await self._db.execute(
            """INSERT OR REPLACE INTO agreements
               (agreement_id, user_id, document_text, document_hash, signed_at, version)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (agreement_id, user_id, document_text, document_hash, now, version),
        )
        await self._db.commit()
        return agreement_id

    # Alias for cog-facing code
    store_agreement = save_agreement

    async def get_agreement_by_user(self, user_id: int) -> Optional[dict]:
        cur = await self._db.execute("SELECT * FROM agreements WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    # Alias for cog-facing code
    get_agreement = get_agreement_by_user

    async def get_agreement_by_id(self, agreement_id: str) -> Optional[dict]:
        cur = await self._db.execute(
            "SELECT * FROM agreements WHERE agreement_id = ?", (agreement_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def revoke_agreement(self, user_id: int) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        cur = await self._db.execute(
            "UPDATE agreements SET revoked = 1, revoked_at = ? WHERE user_id = ? AND revoked = 0",
            (now, user_id),
        )
        await self._db.commit()
        return cur.rowcount > 0

    # ── Verifications ─────────────────────────────────────────────

    async def save_verification(
        self,
        user_id: int,
        age_detected: Optional[int] = None,
        dob_extracted: Optional[str] = None,
        tamper_score: Optional[float] = None,
        confidence: Optional[float] = None,
        image_hash: Optional[str] = None,
        flags: Optional[list[str]] = None,
    ) -> str:
        vid = uuid4().hex[:16]
        await self._db.execute(
            """INSERT OR REPLACE INTO verifications
               (verification_id, user_id, age_detected, dob_extracted,
                tamper_score, confidence, image_hash, flags)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                vid,
                user_id,
                self._encrypt(age_detected),
                self._encrypt(dob_extracted),
                tamper_score,
                confidence,
                image_hash,
                json.dumps(flags or []),
            ),
        )
        await self._db.commit()
        return vid

    # Alias for cog-facing code
    store_verification = save_verification

    async def get_verification(self, user_id: int) -> Optional[dict]:
        cur = await self._db.execute("SELECT * FROM verifications WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        if not row:
            return None
        result = dict(row)
        # Decrypt sensitive fields
        age_raw = self._decrypt(result.get("age_detected"))
        result["age_detected"] = int(age_raw) if age_raw and age_raw.isdigit() else None
        result["dob_extracted"] = self._decrypt(result.get("dob_extracted"))
        return result

    # ── Cross-Check ───────────────────────────────────────────────

    async def is_fully_cleared(self, user_id: int) -> bool:
        agreement = await self.get_agreement_by_user(user_id)
        verification = await self.get_verification(user_id)
        return (
            agreement is not None
            and verification is not None
            and agreement.get("revoked", 0) == 0
        )

    # ── Guild Members ─────────────────────────────────────────────

    async def register_guild_member(
        self, user_id: int, guild_id: int, guild_name: str
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._db.execute(
            """INSERT OR IGNORE INTO guild_members (user_id, guild_id, guild_name, joined_at)
               VALUES (?, ?, ?, ?)""",
            (user_id, guild_id, guild_name, now),
        )
        await self._db.commit()

    async def get_user_guilds(self, user_id: int) -> list[dict]:
        cur = await self._db.execute(
            "SELECT * FROM guild_members WHERE user_id = ?", (user_id,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_guild_members(self, guild_id: int) -> list[dict]:
        cur = await self._db.execute(
            """SELECT gm.*, v.age_detected, v.dob_extracted, a.agreement_id, a.signed_at AS agreement_date
               FROM guild_members gm
               LEFT JOIN verifications v ON gm.user_id = v.user_id
               LEFT JOIN agreements a ON gm.user_id = a.user_id
               WHERE gm.guild_id = ?
               ORDER BY gm.joined_at DESC""",
            (guild_id,),
        )
        rows = [dict(r) for r in await cur.fetchall()]
        # Decrypt sensitive fields from joined verification data
        for row in rows:
            if row.get("age_detected"):
                age_raw = self._decrypt(row["age_detected"])
                row["age_detected"] = int(age_raw) if age_raw and age_raw.isdigit() else None
            if row.get("dob_extracted"):
                row["dob_extracted"] = self._decrypt(row["dob_extracted"])
        return rows

    async def remove_guild_member(self, user_id: int, guild_id: int) -> None:
        await self._db.execute(
            "DELETE FROM guild_members WHERE user_id = ? AND guild_id = ?",
            (user_id, guild_id),
        )
        await self._db.commit()

    # ── Guild Settings ────────────────────────────────────────────

    async def register_guild(self, guild_id: int, guild_name: str, owner_id: int) -> str:
        existing = await self.get_guild_settings(guild_id)
        if existing:
            await self._db.execute(
                "UPDATE guild_settings SET guild_name = ?, owner_id = ? WHERE guild_id = ?",
                (guild_name, owner_id, guild_id),
            )
            await self._db.commit()
            return ""  # Key already exists; plaintext not recoverable

        api_key = "ag_" + secrets.token_urlsafe(32)
        key_hash = self._hash_api_key(api_key)
        await self._db.execute(
            """INSERT INTO guild_settings (guild_id, guild_name, owner_id, api_key_hash)
               VALUES (?, ?, ?, ?)""",
            (guild_id, guild_name, owner_id, key_hash),
        )
        await self._db.commit()
        return api_key  # Plaintext shown once

    async def get_guild_settings(self, guild_id: int) -> Optional[dict]:
        cur = await self._db.execute(
            "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def get_guild_by_api_key(self, api_key: str) -> Optional[dict]:
        key_hash = self._hash_api_key(api_key)
        cur = await self._db.execute(
            "SELECT * FROM guild_settings WHERE api_key_hash = ?", (key_hash,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def rotate_api_key(self, guild_id: int) -> str:
        new_key = "ag_" + secrets.token_urlsafe(32)
        key_hash = self._hash_api_key(new_key)
        await self._db.execute(
            "UPDATE guild_settings SET api_key_hash = ? WHERE guild_id = ?",
            (key_hash, guild_id),
        )
        await self._db.commit()
        return new_key  # Plaintext shown once

    # Alias for cog-facing code
    regenerate_api_key = rotate_api_key

    # ── Audit Log ─────────────────────────────────────────────────

    async def audit(
        self,
        action: str,
        user_id: Optional[int] = None,
        guild_id: Optional[int] = None,
        details: Optional[str] = None,
        actor_id: Optional[int] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        await self._db.execute(
            """INSERT INTO audit_log (timestamp, action, user_id, guild_id, details, actor_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (now, action, user_id, guild_id, details, actor_id),
        )
        await self._db.commit()

    # Alias for cog-facing code
    add_audit_entry = audit

    async def get_audit_log(
        self, guild_id: Optional[int] = None, user_id: Optional[int] = None, limit: int = 15
    ) -> list[dict]:
        if user_id:
            cur = await self._db.execute(
                "SELECT * FROM audit_log WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        elif guild_id:
            cur = await self._db.execute(
                "SELECT * FROM audit_log WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
                (guild_id, limit),
            )
        else:
            cur = await self._db.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
            )
        return [dict(r) for r in await cur.fetchall()]

    # ── Stats ─────────────────────────────────────────────────────

    async def get_guild_stats(self, guild_id: int) -> dict:
        cur = await self._db.execute(
            "SELECT COUNT(*) as c FROM guild_members WHERE guild_id = ?", (guild_id,)
        )
        total = (await cur.fetchone())["c"]

        cur = await self._db.execute(
            """SELECT COUNT(*) as c FROM guild_members gm
               JOIN agreements a ON gm.user_id = a.user_id AND a.revoked = 0
               WHERE gm.guild_id = ?""",
            (guild_id,),
        )
        with_agreement = (await cur.fetchone())["c"]

        return {"total_verified": total, "with_agreement": with_agreement}

    async def get_global_stats(self) -> dict:
        cur = await self._db.execute("SELECT COUNT(*) as c FROM verifications")
        total_v = (await cur.fetchone())["c"]
        cur = await self._db.execute("SELECT COUNT(*) as c FROM agreements WHERE revoked = 0")
        total_a = (await cur.fetchone())["c"]
        cur = await self._db.execute("SELECT COUNT(DISTINCT guild_id) as c FROM guild_settings")
        total_g = (await cur.fetchone())["c"]
        return {
            "total_verifications": total_v,
            "total_agreements": total_a,
            "total_guilds": total_g,
        }

    # ── GDPR Purge ────────────────────────────────────────────────

    async def purge_user(self, user_id: int) -> None:
        await self._db.execute("DELETE FROM agreements WHERE user_id = ?", (user_id,))
        await self._db.execute("DELETE FROM verifications WHERE user_id = ?", (user_id,))
        await self._db.execute("DELETE FROM guild_members WHERE user_id = ?", (user_id,))
        await self._db.commit()

    # ── Search ────────────────────────────────────────────────────

    @staticmethod
    def _sanitize_query(query: str) -> str:
        """Strip SQL wildcard characters to prevent injection via LIKE patterns."""
        return query.replace("%", "").replace("_", "").replace("[", "").replace("]", "")

    async def search_users(self, query: str) -> list[dict]:
        query = self._sanitize_query(query.strip())
        if not query:
            return []

        results = []
        # Try as user ID
        if query.isdigit():
            uid = int(query)
            v = await self.get_verification(uid)
            if v:
                results.append(v)
                return results
        # Try as agreement ID
        a = await self.get_agreement_by_id(query)
        if a:
            v = await self.get_verification(a["user_id"])
            results.append(v or a)
            return results
        return results

    # ── Rate Limiting ─────────────────────────────────────────────

    async def count_recent_attempts(self, user_id: int, hours: int = 24) -> int:
        cur = await self._db.execute(
            """SELECT COUNT(*) as c FROM audit_log
               WHERE user_id = ? AND action IN ('VERIFICATION_PASSED', 'VERIFICATION_FAILED')
               AND timestamp > datetime('now', ?)""",
            (user_id, f"-{hours} hours"),
        )
        return (await cur.fetchone())["c"]

    # Alias for cog-facing code
    get_attempt_count = count_recent_attempts
