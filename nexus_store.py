"""Single-host SQLite ledger. Never hold a transaction across provider I/O."""

import base64
import hmac
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from uuid import uuid4

from cryptography.fernet import Fernet

from nexus_provider import Chat, GatewayError, Selection, Settings, select

DAY = 86400
SESSION_TTL = 900
SCHEMA = (
    "CREATE TABLE meta (key_check TEXT NOT NULL)",
    """CREATE TABLE sessions (
        tenant TEXT, sid TEXT, policy TEXT NOT NULL, alias TEXT NOT NULL,
        model TEXT NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY (tenant,sid))""",
    """CREATE TABLE calls (
        tenant TEXT, rid TEXT, sid TEXT, fingerprint TEXT NOT NULL,
        attempt TEXT UNIQUE NOT NULL, trace_id TEXT, started INTEGER NOT NULL, deadline INTEGER NOT NULL,
        alias TEXT NOT NULL, model TEXT NOT NULL, reserved INTEGER NOT NULL,
        cost INTEGER NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','done','rejected','unknown')),
        input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER, reply BLOB,
        PRIMARY KEY(tenant,rid))""",
    "CREATE INDEX calls_time ON calls(started)",
    "CREATE INDEX calls_budget ON calls(tenant,started,cost)",
    "CREATE INDEX pending_time ON calls(deadline) WHERE state='pending'",
    "CREATE UNIQUE INDEX busy_session ON calls(tenant,sid) WHERE state='pending'",
    "CREATE INDEX session_expiry ON sessions(expires)",
)


@dataclass(frozen=True)
class Ticket:
    attempt: str
    policy: str
    selection: Selection


class Ledger:
    def __init__(self, config: Settings, clock=time.time):
        self.config, self.clock = config, clock
        secret = config.data_key.get_secret_value().encode()
        self.cipher = Fernet(secret)
        self.key = hmac.digest(base64.urlsafe_b64decode(secret), b"nexus/ids/v1", "sha256")
        self.check = self.digest("nexus-ledger-v1")
        config.database.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        config.database.touch(mode=0o600, exist_ok=True)
        with self.transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    raise RuntimeError("Refusing to initialize an unrecognized database")
                for statement in SCHEMA:
                    db.execute(statement)
                db.execute("INSERT INTO meta VALUES (?)", (self.check,))
                db.execute("PRAGMA user_version = 1")
            self._verify(db)
            self._expire(db, int(self.clock()))

    def digest(self, value) -> str:
        data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        return hmac.digest(self.key, data, "sha256").hex()

    @contextmanager
    def transaction(self, *, read=False):
        with closing(sqlite3.connect(self.config.database, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN" if read else "BEGIN IMMEDIATE")
            yield db

    def _verify(self, db):
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise RuntimeError("Unsupported Nexus database version")
        row = db.execute("SELECT key_check FROM meta").fetchone()
        if not row or not hmac.compare_digest(row[0], self.check):
            raise RuntimeError("Database key mismatch")

    @staticmethod
    def _expire(db, now):
        # A crash may follow a successful upstream call. Never retry it automatically.
        db.execute("UPDATE calls SET state='unknown' WHERE state='pending' AND deadline<=?", (now,))
        db.execute("DELETE FROM calls WHERE started<=?", (now - DAY,))
        db.execute("DELETE FROM sessions WHERE expires<=?", (now,))

    def maintain(self):
        with self.transaction() as db:
            self._verify(db)
            self._expire(db, int(self.clock()))

    def ready(self):
        with self.transaction() as db:
            self._verify(db)
            db.execute("UPDATE calls SET cost=cost WHERE 0")

    def totals(self):
        now = int(self.clock())
        with self.transaction(read=True) as db:
            return {
                row[0]: (row[1], row[2])
                for row in db.execute(
                    "SELECT state, COUNT(*), SUM(cost) FROM calls WHERE started>=? GROUP BY state",
                    (now - now % DAY,),
                )
            }

    def begin(
        self,
        tenant: str,
        sid: str | None,
        rid: str,
        chat: Chat,
        policy: str,
        preview: bool,
        trace_id: str | None = None,
    ) -> Ticket | dict:
        owner = self.digest(["client", tenant])
        session = self.digest([owner, "session", sid]) if sid else None
        key = self.digest([owner, "request", rid])
        fingerprint = self.digest([session, policy, chat.model_dump()])
        attempt = uuid4().hex
        with self.transaction(read=preview) as db:
            self._verify(db)
            now = int(self.clock())
            if not preview:
                self._expire(db, now)
                previous = db.execute(
                    "SELECT * FROM calls WHERE tenant=? AND rid=?", (owner, key)
                ).fetchone()
                if previous:
                    if previous["fingerprint"] != fingerprint:
                        raise GatewayError(409, "request_conflict")
                    if previous["state"] != "done":
                        raise GatewayError(409, "request_" + previous["state"])
                    decoded = json.loads(self.cipher.decrypt(previous["reply"]))
                    if decoded["attempt"] != previous["attempt"]:
                        raise RuntimeError("Reply does not match ledger")
                    return decoded["response"]

            pin = None
            if session:
                busy = db.execute(
                    "SELECT 1 FROM calls WHERE tenant=? AND sid=? AND state='pending' AND deadline>?",
                    (owner, session, now),
                ).fetchone()
                if busy:
                    raise GatewayError(409, "session_busy")
                saved = db.execute(
                    "SELECT * FROM sessions WHERE tenant=? AND sid=? AND expires>?",
                    (owner, session, now),
                ).fetchone()
                if saved:
                    if policy != saved["policy"]:
                        raise GatewayError(409, "policy_conflict")
                    if policy != "r1":
                        pin = saved["alias"]
                        if (
                            pin not in self.config.models
                            or self.config.models[pin].model != saved["model"]
                        ):
                            raise GatewayError(409, "session_model_changed")

            start = now - now % DAY
            spent = db.execute(
                "SELECT COALESCE(SUM(cost),0) FROM calls WHERE tenant=? AND started>=?",
                (owner, start),
            ).fetchone()[0]
            choice = select(self.config, chat, self.config.daily_limit - spent, pin)
            if not preview:
                count = db.execute(
                    "SELECT COUNT(*) FROM calls WHERE tenant=? AND started>?", (owner, now - 60)
                ).fetchone()[0]
                if count >= self.config.rpm:
                    raise GatewayError(429, "rate_limited")
                db.execute(
                    """INSERT INTO calls
                    (tenant,rid,sid,fingerprint,attempt,trace_id,started,deadline,alias,model,reserved,cost,state)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'pending')""",
                    (
                        owner,
                        key,
                        session,
                        fingerprint,
                        attempt,
                        trace_id,
                        now,
                        now + self.config.timeout + 30,
                        choice.alias,
                        self.config.models[choice.alias].model,
                        choice.reserve,
                        choice.reserve,
                    ),
                )
            return Ticket(attempt, policy, choice)

    def fail(self, ticket: Ticket, rejected: bool):
        with self.transaction() as db:
            db.execute(
                """UPDATE calls SET state=?, cost=? WHERE attempt=? AND state='pending'""",
                (
                    "rejected" if rejected else "unknown",
                    0 if rejected else ticket.selection.reserve,
                    ticket.attempt,
                ),
            )

    def finish(self, ticket: Ticket, response: dict, cost: int):
        usage = response["usage"]
        blob = self.cipher.encrypt(
            json.dumps({"attempt": ticket.attempt, "response": response}).encode()
        )
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM calls WHERE attempt=? AND state='pending'", (ticket.attempt,)
            ).fetchone()
            if not row:
                raise GatewayError(503, "settlement_unavailable")
            db.execute(
                """UPDATE calls SET state='done', cost=?, reply=?, input_tokens=?,
                       cached_tokens=?, output_tokens=? WHERE attempt=?""",
                (
                    cost,
                    blob,
                    usage["prompt_tokens"],
                    usage["prompt_tokens_details"]["cached_tokens"],
                    usage["completion_tokens"],
                    ticket.attempt,
                ),
            )
            if row["sid"]:
                db.execute(
                    "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?)",
                    (
                        row["tenant"],
                        row["sid"],
                        ticket.policy,
                        row["alias"],
                        row["model"],
                        int(self.clock()) + SESSION_TTL,
                    ),
                )
