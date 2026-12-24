import asyncio
import datetime as dt
import aiosqlite

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT,
    full_name TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    role TEXT NOT NULL DEFAULT 'user',
    is_online INTEGER NOT NULL DEFAULT 1,
    balance REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_admins (
    handle_or_id TEXT PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    media_file_id TEXT NOT NULL,
    reward_amount REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    claimed_by INTEGER REFERENCES users(telegram_id),
    claimed_at TEXT,
    expires_at TEXT NOT NULL,
    channel_message_id INTEGER,
    created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL REFERENCES tasks(id),
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    status TEXT NOT NULL DEFAULT 'waiting_approval',
    reviewed_by INTEGER,
    reviewed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    amount REAL NOT NULL,
    upi_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    delta_amount REAL NOT NULL,
    balance_after REAL NOT NULL,
    reason TEXT NOT NULL,
    ref_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    target_id TEXT,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


class Database:
    def __init__(self, path: str, owner_id: int, channel_id: str, support_username: str):
        self.path = path
        self.owner_id = owner_id
        self.channel_id = channel_id
        self.support_username = support_username
        self._lock = asyncio.Lock()

    async def init(self) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.executescript(SCHEMA_SQL)
            cur = await db.execute("PRAGMA table_info(withdrawals)")
            cols = {r[1] for r in await cur.fetchall()}
            if "upi_id" not in cols:
                await db.execute("ALTER TABLE withdrawals ADD COLUMN upi_id TEXT NOT NULL DEFAULT ''")

            ts = now_iso()
            defaults = [
                ("reward_per_task", "25.0"),
                ("min_withdrawal", "50.0"),
                ("max_withdrawal", "unlimited"),
                ("expiry_seconds", "270"),
                ("publisher_online", "1"),
                ("channel_id", self.channel_id),
                ("support_username", self.support_username),
            ]
            for k, v in defaults:
                await db.execute(
                    "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (k, v, ts),
                )
            await db.execute(
                """
                INSERT INTO users (telegram_id, username, full_name, status, role, is_online, balance, created_at, updated_at)
                VALUES (?, 'DarkEmperorX11', 'Owner', 'approved', 'owner', 1, 0.0, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET status='approved', role='owner', updated_at=excluded.updated_at
                """,
                (self.owner_id, ts, ts),
            )
            await db.commit()

    async def get_setting(self, key: str, default: str = "") -> str:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("SELECT value FROM settings WHERE key = ?", (key,))
            row = await cur.fetchone()
            return row[0] if row else default

    async def set_setting(self, key: str, value: str, actor_id: int) -> None:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                await db.execute(
                    """
                    INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, value, ts),
                )
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'setting_update', ?, ?, ?)",
                    (actor_id, key, f"{key}={value}", ts),
                )
                await db.commit()

    async def upsert_user(self, telegram_id: int, username: str | None, full_name: str) -> dict:
        ts = now_iso()
        clean_user = (username or "").lstrip("@").lower()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT telegram_id, status, role, is_online, balance FROM users WHERE telegram_id = ?", (telegram_id,))
                existing = await cur.fetchone()

                pending_role = None
                if clean_user:
                    pcur = await db.execute("SELECT role FROM pending_admins WHERE handle_or_id IN (?, ?)", (clean_user, str(telegram_id)))
                    prow = await pcur.fetchone()
                    if prow:
                        pending_role = prow[0]
                        await db.execute("DELETE FROM pending_admins WHERE handle_or_id IN (?, ?)", (clean_user, str(telegram_id)))
                else:
                    pcur = await db.execute("SELECT role FROM pending_admins WHERE handle_or_id = ?", (str(telegram_id),))
                    prow = await pcur.fetchone()
                    if prow:
                        pending_role = prow[0]
                        await db.execute("DELETE FROM pending_admins WHERE handle_or_id = ?", (str(telegram_id),))

                if not existing:
                    role = "owner" if telegram_id == self.owner_id else (pending_role or "user")
                    status = "approved" if role in ("owner", "admin") else "pending"
                    await db.execute(
                        """
                        INSERT INTO users (telegram_id, username, full_name, status, role, is_online, balance, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, 1, 0.0, ?, ?)
                        """,
                        (telegram_id, username, full_name, status, role, ts, ts),
                    )
                else:
                    role = "owner" if telegram_id == self.owner_id else (pending_role or existing[2])
                    status = "approved" if (telegram_id == self.owner_id or pending_role == "admin") else existing[1]
                    await db.execute(
                        "UPDATE users SET username=?, full_name=?, status=?, role=?, updated_at=? WHERE telegram_id=?",
                        (username, full_name, status, role, ts, telegram_id),
                    )
                await db.commit()
        return await self.get_user(telegram_id)

    async def get_user(self, telegram_id: int) -> dict | None:
        async with aiosqlite.connect(self.path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def set_user_status(self, telegram_id: int, status: str, actor_id: int) -> None:
        if telegram_id == self.owner_id and status != "approved":
            return
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                await db.execute("UPDATE users SET status=?, updated_at=? WHERE telegram_id=?", (status, ts, telegram_id))
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'user_status', ?, ?, ?)",
                    (actor_id, str(telegram_id), f"status={status}", ts),
                )
                await db.commit()

    async def set_admin_by_target(self, target: str, make_admin: bool, actor_id: int) -> str:
        t = target.strip().lstrip("@")
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                if t.isdigit():
                    uid = int(t)
                    if uid == self.owner_id and not make_admin:
                        await db.rollback()
                        return "Owner ko remove nahi kiya ja sakta."
                    cur = await db.execute("SELECT telegram_id FROM users WHERE telegram_id = ?", (uid,))
                    row = await cur.fetchone()
                    if row:
                        role = "admin" if make_admin else "user"
                        await db.execute("UPDATE users SET role=?, status='approved', updated_at=? WHERE telegram_id=?", (role, ts, uid))
                        msg = f"User {uid} ab {'ADMIN' if make_admin else 'USER'} hai."
                    elif make_admin:
                        await db.execute("INSERT OR REPLACE INTO pending_admins (handle_or_id, role, created_at) VALUES (?, 'admin', ?)", (str(uid), ts))
                        msg = f"User ID {uid} pending admin list mein save ho gaya; first /start par admin ban jayega."
                    else:
                        await db.execute("DELETE FROM pending_admins WHERE handle_or_id = ?", (str(uid),))
                        msg = f"Pending admin {uid} hata diya gaya."
                else:
                    low = t.lower()
                    cur = await db.execute("SELECT telegram_id FROM users WHERE lower(username) = ?", (low,))
                    row = await cur.fetchone()
                    if row:
                        uid = row[0]
                        if uid == self.owner_id and not make_admin:
                            await db.rollback()
                            return "Owner ko remove nahi kiya ja sakta."
                        role = "admin" if make_admin else "user"
                        await db.execute("UPDATE users SET role=?, status='approved', updated_at=? WHERE telegram_id=?", (role, ts, uid))
                        msg = f"@{low} ({uid}) ab {'ADMIN' if make_admin else 'USER'} hai."
                    elif make_admin:
                        await db.execute("INSERT OR REPLACE INTO pending_admins (handle_or_id, role, created_at) VALUES (?, 'admin', ?)", (low, ts))
                        msg = f"@{low} pending admin list mein save ho gaya; /start karte hi admin ban jayega."
                    else:
                        await db.execute("DELETE FROM pending_admins WHERE handle_or_id = ?", (low,))
                        msg = f"Pending admin @{low} hata diya gaya."

                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, ?, ?, ?, ?)",
                    (actor_id, "add_admin" if make_admin else "remove_admin", t, msg, ts),
                )
                await db.commit()
                return msg

    async def toggle_online(self, telegram_id: int) -> int:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT is_online FROM users WHERE telegram_id=?", (telegram_id,))
                row = await cur.fetchone()
                new_val = 0 if (row and row[0]) else 1
                await db.execute("UPDATE users SET is_online=?, updated_at=? WHERE telegram_id=?", (new_val, ts, telegram_id))
                await db.commit()
                return new_val

    async def adjust_balance(self, target: str, delta: float, reason: str, actor_id: int, ref_id: str | None = None) -> tuple[bool, str]:
        t = target.strip().lstrip("@")
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                if t.isdigit():
                    cur = await db.execute("SELECT telegram_id, balance FROM users WHERE telegram_id=?", (int(t),))
                else:
                    cur = await db.execute("SELECT telegram_id, balance FROM users WHERE lower(username)=?", (t.lower(),))
                row = await cur.fetchone()
                if not row:
                    await db.rollback()
                    return False, "User nahi mila."
                uid, bal = row[0], float(row[1])
                new_bal = round(bal + delta, 2)
                if new_bal < 0:
                    await db.rollback()
                    return False, f"Insufficient balance (current: ₹{bal:.2f})."
                await db.execute("UPDATE users SET balance=?, updated_at=? WHERE telegram_id=?", (new_bal, ts, uid))
                await db.execute(
                    "INSERT INTO ledger (user_id, delta_amount, balance_after, reason, ref_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (uid, delta, new_bal, reason, ref_id, ts),
                )
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'balance_adjust', ?, ?, ?)",
                    (actor_id, str(uid), f"delta={delta:+.2f}, old={bal:.2f}, new={new_bal:.2f}, reason={reason}", ts),
                )
                await db.commit()
                return True, f"User {uid} balance: ₹{bal:.2f} -> ₹{new_bal:.2f}"

    async def create_task(self, title: str, media_file_id: str, reward_amount: float, expiry_seconds: int, actor_id: int) -> dict:
        ts = now_iso()
        expires_at = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=expiry_seconds)).isoformat()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute(
                    """
                    INSERT INTO tasks (title, media_file_id, reward_amount, status, expires_at, created_by, created_at)
                    VALUES (?, ?, ?, 'open', ?, ?, ?)
                    """,
                    (title, media_file_id, reward_amount, expires_at, actor_id, ts),
                )
                tid = cur.lastrowid
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'task_create', ?, ?, ?)",
                    (actor_id, str(tid), f"title={title}, reward={reward_amount}, exp={expiry_seconds}s", ts),
                )
                await db.commit()
                return {"id": tid, "title": title, "reward_amount": reward_amount, "expires_at": expires_at}

    async def set_channel_message_id(self, task_id: int, msg_id: int) -> None:
        async with aiosqlite.connect(self.path) as db:
            await db.execute("UPDATE tasks SET channel_message_id=? WHERE id=?", (msg_id, task_id))
            await db.commit()

    async def claim_task(self, task_id: int, user_id: int) -> tuple[str, dict | None]:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                db.row_factory = aiosqlite.Row
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT * FROM tasks WHERE id=?", (task_id,))
                task = await cur.fetchone()
                if not task:
                    await db.rollback()
                    return "not_found", None
                if task["expires_at"] <= ts:
                    await db.execute("UPDATE tasks SET status='expired' WHERE id=? AND status='open'", (task_id,))
                    await db.commit()
                    return "expired", dict(task)
                if task["status"] != "open":
                    await db.rollback()
                    return task["status"], dict(task)

                upd = await db.execute(
                    "UPDATE tasks SET status='claimed', claimed_by=?, claimed_at=? WHERE id=? AND status='open' AND expires_at > ?",
                    (user_id, ts, task_id, ts),
                )
                if upd.rowcount == 0:
                    await db.rollback()
                    return "taken", dict(task)
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'task_claim', ?, ?, ?)",
                    (user_id, str(task_id), f"claimed_by={user_id}", ts),
                )
                await db.commit()
                return "claimed", dict(task)

    async def create_submission(self, task_id: int, user_id: int) -> int | None:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT status, claimed_by FROM tasks WHERE id=?", (task_id,))
                row = await cur.fetchone()
                if not row or row[0] != "claimed" or row[1] != user_id:
                    await db.rollback()
                    return None
                await db.execute("UPDATE tasks SET status='submitted' WHERE id=?", (task_id,))
                scur = await db.execute(
                    "INSERT INTO submissions (task_id, user_id, status, created_at) VALUES (?, ?, 'waiting_approval', ?)",
                    (task_id, user_id, ts),
                )
                sid = scur.lastrowid
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'submission_created', ?, ?, ?)",
                    (user_id, str(sid), f"task_id={task_id}", ts),
                )
                await db.commit()
                return sid

    async def review_submission(self, sub_id: int, approve: bool, actor_id: int) -> tuple[bool, str, dict | None]:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                db.row_factory = aiosqlite.Row
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute(
                    """
                    SELECT s.*, t.reward_amount, t.id AS tid
                    FROM submissions s JOIN tasks t ON s.task_id = t.id
                    WHERE s.id=? AND s.status='waiting_approval'
                    """,
                    (sub_id,),
                )
                sub = await cur.fetchone()
                if not sub:
                    await db.rollback()
                    return False, "Already reviewed ya nahi mila.", None
                new_status = "approved" if approve else "rejected"
                await db.execute(
                    "UPDATE submissions SET status=?, reviewed_by=?, reviewed_at=? WHERE id=?",
                    (new_status, actor_id, ts, sub_id),
                )
                await db.execute("UPDATE tasks SET status=? WHERE id=?", (new_status, sub["tid"]))
                credited = 0.0
                if approve:
                    credited = float(sub["reward_amount"])
                    ucur = await db.execute("SELECT balance FROM users WHERE telegram_id=?", (sub["user_id"],))
                    urow = await ucur.fetchone()
                    new_bal = round(float(urow[0]) + credited, 2)
                    await db.execute("UPDATE users SET balance=?, updated_at=? WHERE telegram_id=?", (new_bal, ts, sub["user_id"]))
                    await db.execute(
                        "INSERT INTO ledger (user_id, delta_amount, balance_after, reason, ref_id, created_at) VALUES (?, ?, ?, 'task_reward', ?, ?)",
                        (sub["user_id"], credited, new_bal, f"sub#{sub_id}", ts),
                    )
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, ?, ?, ?, ?)",
                    (actor_id, f"submission_{new_status}", str(sub_id), f"user={sub['user_id']}, amount={credited}", ts),
                )
                await db.commit()
                return True, f"Submission #{sub_id} {new_status}.", {"user_id": sub["user_id"], "credited": credited, "task_id": sub["tid"]}

    async def expire_due_tasks(self) -> list[dict]:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                db.row_factory = aiosqlite.Row
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT id, title, channel_message_id FROM tasks WHERE status='open' AND expires_at <= ?", (ts,))
                rows = [dict(r) for r in await cur.fetchall()]
                if rows:
                    ids = [r["id"] for r in rows]
                    q = ",".join("?" for _ in ids)
                    await db.execute(f"UPDATE tasks SET status='expired' WHERE id IN ({q})", ids)
                    for r in rows:
                        await db.execute(
                            "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (0, 'task_expired', ?, ?, ?)",
                            (str(r["id"]), r["title"], ts),
                        )
                await db.commit()
                return rows

    async def request_withdrawal(self, user_id: int, amount: float, upi_id: str) -> tuple[bool, str, int | None]:
        ts = now_iso()
        min_w = float(await self.get_setting("min_withdrawal", "50.0"))
        max_w_raw = await self.get_setting("max_withdrawal", "unlimited")
        if amount < min_w:
            return False, f"Minimum withdrawal ₹{min_w:.2f} hai.", None
        if max_w_raw != "unlimited" and amount > float(max_w_raw):
            return False, f"Maximum withdrawal ₹{float(max_w_raw):.2f} hai.", None

        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT balance FROM users WHERE telegram_id=?", (user_id,))
                row = await cur.fetchone()
                if not row or float(row[0]) < amount:
                    await db.rollback()
                    return False, "Balance kam hai.", None
                new_bal = round(float(row[0]) - amount, 2)
                await db.execute("UPDATE users SET balance=?, updated_at=? WHERE telegram_id=?", (new_bal, ts, user_id))
                wcur = await db.execute(
                    "INSERT INTO withdrawals (user_id, amount, upi_id, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
                    (user_id, amount, upi_id, ts),
                )
                wid = wcur.lastrowid
                await db.execute(
                    "INSERT INTO ledger (user_id, delta_amount, balance_after, reason, ref_id, created_at) VALUES (?, ?, ?, 'withdrawal_request', ?, ?)",
                    (user_id, -amount, new_bal, f"wd#{wid}", ts),
                )
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, 'withdrawal_req', ?, ?, ?)",
                    (user_id, str(wid), f"amount={amount:.2f}, upi={upi_id}", ts),
                )
                await db.commit()
                return True, f"Withdrawal #{wid} (₹{amount:.2f} -> {upi_id}) pending mein daal diya gaya.", wid

    async def review_withdrawal(self, wid: int, mark_paid: bool, actor_id: int) -> tuple[bool, str, dict | None]:
        ts = now_iso()
        async with self._lock:
            async with aiosqlite.connect(self.path) as db:
                db.row_factory = aiosqlite.Row
                await db.execute("BEGIN IMMEDIATE")
                cur = await db.execute("SELECT * FROM withdrawals WHERE id=? AND status='pending'", (wid,))
                wd = await cur.fetchone()
                if not wd:
                    await db.rollback()
                    return False, "Withdrawal nahi mila ya pehle hi process ho chuka.", None
                status = "paid" if mark_paid else "rejected"
                await db.execute("UPDATE withdrawals SET status=?, reviewed_by=? WHERE id=?", (status, actor_id, wid))
                if not mark_paid:
                    ucur = await db.execute("SELECT balance FROM users WHERE telegram_id=?", (wd["user_id"],))
                    urow = await ucur.fetchone()
                    new_bal = round(float(urow[0]) + float(wd["amount"]), 2)
                    await db.execute("UPDATE users SET balance=?, updated_at=? WHERE telegram_id=?", (new_bal, ts, wd["user_id"]))
                    await db.execute(
                        "INSERT INTO ledger (user_id, delta_amount, balance_after, reason, ref_id, created_at) VALUES (?, ?, ?, 'withdrawal_refund', ?, ?)",
                        (wd["user_id"], float(wd["amount"]), new_bal, f"wd#{wid}", ts),
                    )
                await db.execute(
                    "INSERT INTO audit_logs (actor_id, action, target_id, details, created_at) VALUES (?, ?, ?, ?, ?)",
                    (actor_id, f"withdrawal_{status}", str(wid), f"user={wd['user_id']}, amt={wd['amount']}, upi={wd['upi_id']}", ts),
                )
                await db.commit()
                return True, f"Withdrawal #{wid} {status}.", dict(wd)

    async def task_board_counts(self) -> dict:
        ts = now_iso()
        async with aiosqlite.connect(self.path) as db:
            pending = (await (await db.execute("SELECT COUNT(*) FROM tasks WHERE status='open' AND expires_at > ?", (ts,))).fetchone())[0]
            in_progress = (await (await db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('claimed','submitted')")).fetchone())[0]
            completed = (await (await db.execute("SELECT COUNT(*) FROM tasks WHERE status='approved'")).fetchone())[0]
            expired = (await (await db.execute("SELECT COUNT(*) FROM tasks WHERE status='expired'")).fetchone())[0]
            return {"pending": pending, "in_progress": in_progress, "completed": completed, "expired": expired}

    async def live_stats(self) -> dict:
        counts = await self.task_board_counts()
        async with aiosqlite.connect(self.path) as db:
            w = (await (await db.execute("SELECT COUNT(*) FROM users WHERE status='approved' AND is_online=1")).fetchone())[0]
            pub = await self.get_setting("publisher_online", "1")
            return {"workers_online": w, "tasks_available": counts["pending"], "publisher_online": pub == "1"}

    async def user_history(self, user_id: int) -> dict:
        async with aiosqlite.connect(self.path) as db:
            approved = (await (await db.execute("SELECT COUNT(*) FROM submissions WHERE user_id=? AND status='approved'", (user_id,))).fetchone())[0]
            rejected = (await (await db.execute("SELECT COUNT(*) FROM submissions WHERE user_id=? AND status='rejected'", (user_id,))).fetchone())[0]
            waiting = (await (await db.execute("SELECT COUNT(*) FROM submissions WHERE user_id=? AND status='waiting_approval'", (user_id,))).fetchone())[0]
            expired = (await (await db.execute("SELECT COUNT(*) FROM tasks WHERE claimed_by=? AND status='expired'", (user_id,))).fetchone())[0]
            total = approved + rejected
            rate = round((approved / total) * 100, 1) if total else 0.0
            cur = await db.execute(
                "SELECT reason, delta_amount, created_at FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 10",
                (user_id,),
            )
            recent = await cur.fetchall()
            return {"approved": approved, "rejected": rejected, "waiting": waiting, "expired": expired, "rate": rate, "recent": recent}

    async def get_admin_ids(self) -> list[int]:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("SELECT telegram_id FROM users WHERE status='approved' AND role IN ('admin','owner')")
            rows = [r[0] for r in await cur.fetchall()]
            if self.owner_id not in rows:
                rows.append(self.owner_id)
            return rows

    async def get_approved_user_ids(self) -> list[int]:
        async with aiosqlite.connect(self.path) as db:
            cur = await db.execute("SELECT telegram_id FROM users WHERE status='approved'")
            return [r[0] for r in await cur.fetchall()]
