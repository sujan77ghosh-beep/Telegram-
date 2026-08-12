#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram Hosting Bot - User Bot
Python 3.10+
python-telegram-bot 22.8+
No third-party process-monitoring library. No shell=True.

Run:
    python Bot.py
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import signal
import sqlite3
import sys
import time
import traceback
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from telegram import ReplyKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ============================================================
# CONFIGURATION PLACEHOLDERS
# ============================================================
USER_BOT_TOKEN = "8919737629:AAHRp13ZAGWsDE3ud8PgeeZKGUcCmWY6k9w"
ADMIN_USERNAME = "@hellosujan"
ADMIN_ID = 8978999854
ADMIN_CONTACT_URL = "https://t.me/@hellosujan"

# ============================================================
# PATHS / LOGGING
# ============================================================
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "Hosting.db"
HOSTED_DIR = BASE_DIR / "hosted_bots"
UPLOAD_DIR = BASE_DIR / "bot_uploads"
RUNTIME_LOG_DIR = BASE_DIR / "runtime_logs"
APP_LOG_PATH = BASE_DIR / "hosting_bot.log"

HOSTED_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
RUNTIME_LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.FileHandler(APP_LOG_PATH, encoding="utf-8"), logging.StreamHandler()],
)
LOGGER = logging.getLogger("hosting.user")

# ============================================================
# CONSTANTS / UI
# ============================================================
MAIN_KB = [
    ["⏹ Stop", "🔄 Restart", "➕ New Bot"],
    ["🤖 My Bots", "💎 VIP", "💾 My Storage"],
    ["❌ Cancel"],
]

UPLOAD_FINISH = "✅ Done"
PAGE_SIZE = 8
MAX_FILE_NAME = 180
ALLOWED_EXTENSIONS = {
    ".py", ".zip", ".txt", ".json", ".toml", ".yaml", ".yml",
    ".ini", ".cfg", ".env", ".md", ".html", ".css", ".js"
}

DEFAULTS = {
    "welcome_message": "🚀 Welcome to Telegram Hosting!\n\nHost and manage your Telegram bots easily.\n\nChoose an option below 👇",
    "max_file_mb": "20",
    "default_storage_mb": "100",
    "max_bots_user": "5",
    "vip_storage_mb": "1000",
    "vip_bot_limit": "25",
    "contact_admin_url": ADMIN_CONTACT_URL,
}


# ============================================================
# DATABASE
# ============================================================
SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    vip INTEGER NOT NULL DEFAULT 0,
    joined_at TEXT NOT NULL,
    bot_limit INTEGER NOT NULL DEFAULT 5,
    storage_limit INTEGER NOT NULL DEFAULT 104857600,
    storage_used INTEGER NOT NULL DEFAULT 0,
    banned INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    internal_id TEXT NOT NULL UNIQUE,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    telegram_username TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    approval_status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    last_restart TEXT,
    startup_at TEXT,
    pid INTEGER,
    storage_used INTEGER NOT NULL DEFAULT 0,
    entry_file TEXT,
    runtime_dir TEXT NOT NULL,
    FOREIGN KEY(owner_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS bot_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    original_filename TEXT NOT NULL,
    safe_filename TEXT NOT NULL,
    telegram_file_id TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    uploaded_at TEXT NOT NULL,
    sha256 TEXT,
    FOREIGN KEY(bot_id) REFERENCES bots(id) ON DELETE CASCADE,
    FOREIGN KEY(owner_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    requested_at TEXT NOT NULL,
    decided_at TEXT,
    decided_by INTEGER,
    reason TEXT,
    FOREIGN KEY(bot_id) REFERENCES bots(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS vip_users (
    user_id INTEGER PRIMARY KEY,
    added_at TEXT NOT NULL,
    added_by INTEGER,
    FOREIGN KEY(user_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    reason TEXT,
    FOREIGN KEY(bot_id) REFERENCES bots(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    level TEXT NOT NULL,
    event TEXT NOT NULL,
    user_id INTEGER,
    bot_id INTEGER,
    details TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS broadcasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    admin_id INTEGER NOT NULL,
    audience TEXT NOT NULL,
    message TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_operations (
    user_id INTEGER PRIMARY KEY,
    operation TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bots_owner ON bots(owner_id);
CREATE INDEX IF NOT EXISTS idx_bots_status ON bots(status);
CREATE INDEX IF NOT EXISTS idx_files_bot ON bot_files(bot_id);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
CREATE INDEX IF NOT EXISTS idx_logs_created ON logs(created_at);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def human_size(num: int) -> str:
    num = int(num or 0)
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(num)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db() -> None:
    with db_connect() as conn:
        conn.executescript(SCHEMA)
        for key, value in DEFAULTS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                (key, value),
            )
        conn.commit()


def setting(key: str, fallback: str = "") -> str:
    with db_connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else fallback


def log_event(level: str, event: str, user_id: int | None = None, bot_id: int | None = None, details: str = "") -> None:
    try:
        with db_connect() as conn:
            conn.execute(
                "INSERT INTO logs(level,event,user_id,bot_id,details,created_at) VALUES(?,?,?,?,?,?)",
                (level, event, user_id, bot_id, details[:5000], utc_now()),
            )
            conn.commit()
    except Exception:
        LOGGER.exception("SQLite event logging failed")


def register_user(tg_user) -> sqlite3.Row:
    now = utc_now()
    username = tg_user.username or ""
    first_name = tg_user.first_name or ""
    with db_connect() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE telegram_id=?", (tg_user.id,)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE users SET username=?, first_name=?, status='active' WHERE telegram_id=?",
                (username, first_name, tg_user.id),
            )
        else:
            default_storage = int(setting("default_storage_mb", DEFAULTS["default_storage_mb"])) * 1024 * 1024
            default_limit = int(setting("max_bots_user", DEFAULTS["max_bots_user"]))
            conn.execute(
                """INSERT INTO users
                   (telegram_id,username,first_name,status,vip,joined_at,bot_limit,storage_limit,storage_used,banned)
                   VALUES(?,?,?,?,0,?,?,?,0,0)""",
                (tg_user.id, username, first_name, "active", now, default_limit, default_storage),
            )
            log_event("INFO", "user_registration", tg_user.id, details=username)
        conn.commit()
        return conn.execute("SELECT * FROM users WHERE telegram_id=?", (tg_user.id,)).fetchone()


def is_banned(user_id: int) -> bool:
    with db_connect() as conn:
        row = conn.execute("SELECT banned FROM users WHERE telegram_id=?", (user_id,)).fetchone()
    return bool(row and row["banned"])


def user_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        MAIN_KB,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choose an action…",
    )


def short_name(name: str, max_len: int = 55) -> str:
    return name if len(name) <= max_len else name[:max_len - 3] + "..."


def safe_filename(name: str) -> str:
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip().strip(".")
    if not name:
        raise ValueError("Invalid filename")
    return name[:MAX_FILE_NAME]


def valid_bot_name(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{1,49}", name))


def normalize_bot_username(value: str) -> str:
    value = value.strip()
    if value.startswith("https://t.me/"):
        value = "@" + value.rstrip("/").split("/")[-1]
    if not value.startswith("@"):
        value = "@" + value
    if not re.fullmatch(r"@[A-Za-z0-9_]{4,32}", value):
        raise ValueError("Invalid Telegram bot username")
    return value


def authorized_owner(bot_id: int, user_id: int) -> sqlite3.Row | None:
    with db_connect() as conn:
        return conn.execute(
            """SELECT b.*, u.username AS owner_username, u.vip AS owner_vip
               FROM bots b JOIN users u ON u.telegram_id=b.owner_id
               WHERE b.id=? AND b.owner_id=?""",
            (bot_id, user_id),
        ).fetchone()


def get_bot(bot_id: int) -> sqlite3.Row | None:
    with db_connect() as conn:
        return conn.execute("SELECT * FROM bots WHERE id=?", (bot_id,)).fetchone()


def set_operation(user_id: int, operation: str, payload: dict) -> None:
    import json
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO user_operations(user_id,operation,payload,updated_at)
               VALUES(?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET operation=excluded.operation,payload=excluded.payload,updated_at=excluded.updated_at""",
            (user_id, operation, json.dumps(payload), utc_now()),
        )
        conn.commit()


def get_operation(user_id: int) -> tuple[str, dict] | None:
    import json
    with db_connect() as conn:
        row = conn.execute("SELECT operation,payload FROM user_operations WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        return None
    try:
        return row["operation"], json.loads(row["payload"])
    except Exception:
        return row["operation"], {}


def clear_operation(user_id: int) -> None:
    with db_connect() as conn:
        conn.execute("DELETE FROM user_operations WHERE user_id=?", (user_id,))
        conn.commit()


# ============================================================
# PROCESS MANAGER - STANDARD LIBRARY ONLY
# ============================================================
def bot_runtime_dir(bot: sqlite3.Row) -> Path:
    path = HOSTED_DIR / bot["internal_id"]
    path.mkdir(parents=True, exist_ok=True)
    return path


def logs_path(bot: sqlite3.Row) -> Path:
    return RUNTIME_LOG_DIR / f"{bot['internal_id']}.log"


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        if os.name == "nt":
            # OpenProcess with PROCESS_QUERY_LIMITED_INFORMATION.
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


async def stop_process(pid: int, timeout: float = 8.0) -> bool:
    if not pid_alive(pid):
        return True
    try:
        if os.name == "nt":
            # CTRL_BREAK is not reliable for arbitrary child processes; terminate is safer.
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c",
                "import os,signal,sys; os.kill(int(sys.argv[1]), signal.SIGTERM)",
                str(pid),
            )
            await proc.wait()
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:
        LOGGER.exception("Graceful stop failed for pid=%s", pid)

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not pid_alive(pid):
            return True
        await asyncio.sleep(0.35)

    try:
        if os.name == "nt":
            proc = await asyncio.create_subprocess_exec(
                "taskkill", "/PID", str(pid), "/T", "/F"
            )
            await proc.wait()
        else:
            os.kill(pid, signal.SIGKILL)
    except Exception:
        return False
    return not pid_alive(pid)


def choose_entry(runtime_dir: Path) -> Optional[str]:
    preferred = ["main.py", "bot.py", "app.py", "run.py", "server.py", "Bot.py"]
    for name in preferred:
        if (runtime_dir / name).is_file():
            return name
    candidates = sorted(p.name for p in runtime_dir.glob("*.py") if p.is_file())
    return candidates[0] if len(candidates) == 1 else None


def validate_zip_members(zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        total_uncompressed = 0
        for info in zf.infolist():
            member = info.filename.replace("\\", "/")
            if member.startswith("/") or re.match(r"^[A-Za-z]:", member):
                raise ValueError("Archive contains an unsafe absolute path")
            parts = Path(member).parts
            if ".." in parts:
                raise ValueError("Archive contains path traversal")
            if len(member) > 240:
                raise ValueError("Archive filename is too long")
            total_uncompressed += int(info.file_size)
            if total_uncompressed > 100 * 1024 * 1024:
                raise ValueError("Archive expands beyond the safety limit")


def extract_zip_safe(zip_path: Path, target: Path) -> None:
    validate_zip_members(zip_path)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = safe_filename(Path(info.filename).name)
            # Preserve only one flat level for predictable hosting.
            out = target / name
            with zf.open(info, "r") as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)


async def install_requirements(runtime_dir: Path) -> tuple[bool, str]:
    req = runtime_dir / "requirements.txt"
    if not req.is_file():
        return True, ""
    # Explicitly supported dependency installation: requirements.txt only.
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req),
            cwd=str(runtime_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await proc.communicate()
        text = (output or b"").decode("utf-8", "replace")
        if proc.returncode != 0:
            return False, "Dependency installation failed."
        return True, ""
    except Exception:
        LOGGER.exception("requirements installation failed")
        return False, "Dependency installation could not be completed."


async def deploy_bot(bot_id: int) -> tuple[bool, str]:
    bot = get_bot(bot_id)
    if not bot:
        return False, "Bot no longer exists."

    runtime_dir = bot_runtime_dir(bot)
    with db_connect() as conn:
        files = conn.execute("SELECT * FROM bot_files WHERE bot_id=?", (bot_id,)).fetchall()

    deployment_id = None
    try:
        with db_connect() as conn:
            cur = conn.execute(
                "INSERT INTO deployments(bot_id,status,started_at) VALUES(?,?,?)",
                (bot_id, "running", utc_now()),
            )
            deployment_id = cur.lastrowid
            conn.execute(
                "UPDATE bots SET status='deploying' WHERE id=?", (bot_id,)
            )
            conn.commit()

        # Fresh runtime contents, then rebuild from stored upload copies.
        for child in runtime_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

        for item in files:
            source = UPLOAD_DIR / bot["internal_id"] / item["safe_filename"]
            if not source.exists():
                return await deployment_failure(bot_id, deployment_id, "Uploaded file is missing.")
            dest = runtime_dir / item["safe_filename"]
            shutil.copy2(source, dest)

        # Extract ZIPs safely and remove archives after successful extraction.
        for zip_file in runtime_dir.glob("*.zip"):
            try:
                extract_zip_safe(zip_file, runtime_dir)
                zip_file.unlink(missing_ok=True)
            except Exception:
                return await deployment_failure(bot_id, deployment_id, "Unsafe or invalid ZIP archive.")

        entry = choose_entry(runtime_dir)
        if not entry:
            return await deployment_failure(bot_id, deployment_id, "Missing main Python file.")

        ok, reason = await install_requirements(runtime_dir)
        if not ok:
            return await deployment_failure(bot_id, deployment_id, reason)

        old_pid = bot["pid"]
        if old_pid:
            await stop_process(int(old_pid))

        log_file = logs_path(bot)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(log_file, "ab", buffering=0)

        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-u", entry,
            cwd=str(runtime_dir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log_handle,
            stderr=asyncio.subprocess.STDOUT,
        )
        log_handle.close()

        await asyncio.sleep(1.5)
        if proc.returncode is not None:
            return await deployment_failure(bot_id, deployment_id, "The bot exited during startup.")

        with db_connect() as conn:
            conn.execute(
                """UPDATE bots SET status='running', approval_status='approved',
                   pid=?, startup_at=?, last_restart=?, entry_file=? WHERE id=?""",
                (proc.pid, utc_now(), utc_now(), entry, bot_id),
            )
            conn.execute(
                "UPDATE deployments SET status='success',finished_at=? WHERE id=?",
                (utc_now(), deployment_id),
            )
            conn.commit()
        log_event("INFO", "deployment_success", bot["owner_id"], bot_id, entry)
        return True, ""

    except Exception:
        LOGGER.exception("Deployment failed")
        return await deployment_failure(bot_id, deployment_id, "Deployment could not be completed safely.")


async def deployment_failure(bot_id: int, deployment_id: int | None, reason: str) -> tuple[bool, str]:
    try:
        with db_connect() as conn:
            conn.execute(
                "UPDATE bots SET status='error' WHERE id=?", (bot_id,)
            )
            if deployment_id:
                conn.execute(
                    "UPDATE deployments SET status='failed',finished_at=?,reason=? WHERE id=?",
                    (utc_now(), reason, deployment_id),
                )
            conn.commit()
        log_event("ERROR", "deployment_failure", bot_id=bot_id, details=reason)
    except Exception:
        LOGGER.exception("Failed to persist deployment failure")
    return False, reason


async def background_deploy(application: Application, bot_id: int, owner_id: int) -> None:
    ok, reason = await deploy_bot(bot_id)
    try:
        if ok:
            await application.bot.send_message(
                owner_id,
                "✅ Bot Hosted Successfully!\n\n"
                f"🤖 Bot: {short_name(get_bot(bot_id)['name'])}\n"
                "📌 Status: 🟢 Running",
                reply_markup=user_keyboard(),
            )
        else:
            await application.bot.send_message(
                owner_id,
                f"❌ Bot Hosting Failed\n\nReason: {reason}",
                reply_markup=user_keyboard(),
            )
    except Exception:
        LOGGER.exception("Could not notify owner after deployment")


async def orphan_recovery() -> None:
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id,pid,status FROM bots WHERE pid IS NOT NULL AND status IN ('running','starting','deploying')"
        ).fetchall()
        for row in rows:
            if not pid_alive(row["pid"]):
                conn.execute(
                    "UPDATE bots SET status='stopped',pid=NULL WHERE id=?",
                    (row["id"],),
                )
        conn.commit()


# ============================================================
# TELEGRAM HELPERS
# ============================================================
async def safe_send(update: Update, text: str, reply_markup=None) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(text, reply_markup=reply_markup)


async def require_active(update: Update) -> bool:
    uid = update.effective_user.id
    register_user(update.effective_user)
    if is_banned(uid):
        await safe_send(update, "⛔ Your account is banned from using hosting functions.")
        return False
    return True


def main_text(text: str) -> str:
    return text.strip()


# ============================================================
# /START, /HELP
# ============================================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user:
        return
    user = register_user(update.effective_user)
    if user["banned"]:
        await safe_send(update, "⛔ Your account is banned from using hosting functions.")
        return
    await safe_send(update, setting("welcome_message", DEFAULTS["welcome_message"]), user_keyboard())


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_active(update):
        return
    await safe_send(
        update,
        "ℹ️ Hosting Help\n\n"
        "Use the buttons to create, manage and monitor your hosted bots.\n"
        "For approval, deployment and quota questions, contact the administrator.",
        user_keyboard(),
    )


# ============================================================
# CANCEL / SIMPLE NAVIGATION
# ============================================================
async def cancel_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_active(update):
        return
    clear_operation(update.effective_user.id)
    await safe_send(update, "✅ Current operation cancelled.", user_keyboard())


async def show_storage(update: Update) -> None:
    uid = update.effective_user.id
    with db_connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE telegram_id=?", (uid,)).fetchone()
        stats = conn.execute(
            """SELECT
               COUNT(*) total,
               SUM(status='running') running,
               SUM(status='stopped') stopped,
               SUM(status IN ('pending','deploying','awaiting_approval')) pending
               FROM bots WHERE owner_id=?""",
            (uid,),
        ).fetchone()
    username = f"@{user['username']}" if user["username"] else str(uid)
    vip = "Yes 💎" if user["vip"] else "No"
    await safe_send(
        update,
        "💾 My Storage\n\n"
        f"👤 User: {username}\n"
        f"🟢 Status: {'Banned' if user['banned'] else 'Active'}\n"
        f"💎 VIP: {vip}\n\n"
        f"🤖 Total Bots: {stats['total'] or 0}\n"
        f"📦 Storage Used: {human_size(user['storage_used'])}\n"
        f"💾 Storage Limit: {human_size(user['storage_limit'])}\n\n"
        f"🟢 Running Bots: {stats['running'] or 0}\n"
        f"⏹ Stopped Bots: {stats['stopped'] or 0}\n"
        f"⏳ Pending Bots: {stats['pending'] or 0}",
        user_keyboard(),
    )


async def show_vip(update: Update) -> None:
    uid = update.effective_user.id
    with db_connect() as conn:
        user = conn.execute("SELECT vip FROM users WHERE telegram_id=?", (uid,)).fetchone()
    if user and user["vip"]:
        text = (
            "💎 Premium User\n\n"
            "You are a VIP user. Thank you for supporting our hosting service! ❤️\n\n"
            "✅ Unlimited Approval\n✅ Higher Storage\n✅ Higher Bot Limit\n✅ Priority Deployment"
        )
        await safe_send(update, text, user_keyboard())
        return
    await safe_send(
        update,
        "💎 VIP Benefits\n\n"
        "✅ Unlimited Approval\n✅ Higher Storage\n✅ Higher Bot Limit\n✅ Priority Deployment\n\n"
        "Upgrade to VIP for premium hosting.",
        ReplyKeyboardMarkup(
            [["👑 Contact Admin"], ["❌ Cancel"]],
            resize_keyboard=True,
            is_persistent=True,
        ),
    )


async def contact_admin(update: Update) -> None:
    await safe_send(
        update,
        f"👑 Contact Admin\n\nUse the configured admin contact:\n{setting('contact_admin_url', ADMIN_CONTACT_URL)}",
        user_keyboard(),
    )


# ============================================================
# NEW BOT FLOW
# ============================================================
async def new_bot_start(update: Update) -> None:
    if not await require_active(update):
        return
    uid = update.effective_user.id
    with db_connect() as conn:
        user = conn.execute("SELECT * FROM users WHERE telegram_id=?", (uid,)).fetchone()
        count = conn.execute("SELECT COUNT(*) c FROM bots WHERE owner_id=? AND status!='deleted'", (uid,)).fetchone()["c"]
    limit = int(user["bot_limit"])
    if not user["vip"] and count >= limit:
        await safe_send(update, f"❌ Bot limit reached.\nYour current limit is {limit} bots.", user_keyboard())
        return
    set_operation(uid, "new_bot_name", {})
    await safe_send(update, "🤖 Enter your Bot Name.\n\nThe name must be unique.", ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True))


async def handle_new_bot_name(update: Update, text: str) -> bool:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "new_bot_name":
        return False
    if not valid_bot_name(text):
        await safe_send(update, "❌ Invalid bot name.\nUse 2–50 letters, numbers, spaces, dots, dashes or underscores.")
        return True
    with db_connect() as conn:
        exists = conn.execute("SELECT 1 FROM bots WHERE name=? COLLATE NOCASE AND status!='deleted'", (text,)).fetchone()
    if exists:
        await safe_send(update, "❌ That bot name is already in use. Please choose another name.")
        return True
    set_operation(update.effective_user.id, "new_bot_username", {"name": text})
    await safe_send(update, "🔗 Enter your Telegram Bot Username.\nExample: @MyExampleBot")
    return True


async def handle_new_bot_username(update: Update, text: str) -> bool:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "new_bot_username":
        return False
    try:
        username = normalize_bot_username(text)
    except ValueError:
        await safe_send(update, "❌ Invalid Telegram bot username. Example: @MyExampleBot")
        return True
    name = op[1]["name"]
    internal_id = uuid.uuid4().hex
    runtime_dir = HOSTED_DIR / internal_id
    staging_dir = UPLOAD_DIR / internal_id
    runtime_dir.mkdir(parents=True, exist_ok=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    with db_connect() as conn:
        cur = conn.execute(
            """INSERT INTO bots(internal_id,owner_id,name,telegram_username,status,approval_status,created_at,runtime_dir)
               VALUES(?,?,?,?,'awaiting_files','pending',?,?)""",
            (internal_id, update.effective_user.id, name, username, utc_now(), str(runtime_dir)),
        )
        bot_id = cur.lastrowid
        conn.commit()
    set_operation(update.effective_user.id, "upload_files", {"bot_id": bot_id})
    log_event("INFO", "bot_created", update.effective_user.id, bot_id, name)
    await safe_send(
        update,
        "📦 Upload your bot files.\n\n"
        "You can upload multiple files. Supported: .py, .zip, .txt, .json and common configuration files.\n\n"
        f"When finished, press: {UPLOAD_FINISH}",
        ReplyKeyboardMarkup([[UPLOAD_FINISH], ["❌ Cancel"]], resize_keyboard=True),
    )
    return True


async def handle_document_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_active(update):
        return
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "upload_files":
        return
    bot_id = int(op[1]["bot_id"])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        clear_operation(update.effective_user.id)
        await safe_send(update, "❌ This upload session is no longer valid.", user_keyboard())
        return

    doc = update.message.document
    filename = safe_filename(doc.file_name or "file")
    ext = Path(filename).suffix.lower()
    if ext and ext not in ALLOWED_EXTENSIONS:
        await safe_send(update, "❌ This file type is not allowed.")
        return
    max_bytes = int(setting("max_file_mb", DEFAULTS["max_file_mb"])) * 1024 * 1024
    if doc.file_size and doc.file_size > max_bytes:
        await safe_send(update, f"❌ File too large. Maximum allowed is {setting('max_file_mb', DEFAULTS['max_file_mb'])} MB.")
        return

    user = register_user(update.effective_user)
    current = int(user["storage_used"])
    if current + int(doc.file_size or 0) > int(user["storage_limit"]):
        await safe_send(update, "❌ Storage limit exceeded.")
        return

    staging = UPLOAD_DIR / bot["internal_id"]
    staging.mkdir(parents=True, exist_ok=True)
    dest = staging / filename
    if dest.exists():
        await safe_send(update, "❌ A file with that name already exists for this bot.")
        return

    try:
        tg_file = await context.bot.get_file(doc.file_id)
        await tg_file.download_to_drive(custom_path=str(dest))
        sha = hashlib.sha256(dest.read_bytes()).hexdigest()
        with db_connect() as conn:
            conn.execute(
                """INSERT INTO bot_files(bot_id,owner_id,original_filename,safe_filename,telegram_file_id,file_size,uploaded_at,sha256)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (bot_id, update.effective_user.id, filename, filename, doc.file_id, int(doc.file_size or 0), utc_now(), sha),
            )
            conn.execute(
                "UPDATE bots SET storage_used=storage_used+? WHERE id=?",
                (int(doc.file_size or 0), bot_id),
            )
            conn.execute(
                "UPDATE users SET storage_used=storage_used+? WHERE telegram_id=?",
                (int(doc.file_size or 0), update.effective_user.id),
            )
            conn.commit()
        log_event("INFO", "file_upload", update.effective_user.id, bot_id, filename)
        await safe_send(update, f"✅ Uploaded: {filename}\n💾 Size: {human_size(int(doc.file_size or 0))}")
    except Exception:
        LOGGER.exception("Upload failed")
        await safe_send(update, "❌ Upload failed. Please try again.")


async def finish_uploads(update: Update) -> None:
    if not await require_active(update):
        return
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "upload_files":
        await safe_send(update, "ℹ️ No active upload operation found.", user_keyboard())
        return
    bot_id = int(op[1]["bot_id"])
    with db_connect() as conn:
        file_count = conn.execute("SELECT COUNT(*) c FROM bot_files WHERE bot_id=?", (bot_id,)).fetchone()["c"]
        bot = conn.execute("SELECT * FROM bots WHERE id=?", (bot_id,)).fetchone()
    if not bot or not file_count:
        await safe_send(update, "❌ Please upload at least one file before finishing.")
        return

    with db_connect() as conn:
        user = conn.execute("SELECT vip FROM users WHERE telegram_id=?", (update.effective_user.id,)).fetchone()
        vip = bool(user and user["vip"])
        if vip:
            conn.execute(
                "INSERT INTO approvals(bot_id,owner_id,status,requested_at,decided_at,decided_by,reason) VALUES(?,?,?,?,?,?,?)",
                (bot_id, update.effective_user.id, "approved", utc_now(), utc_now(), ADMIN_ID, "VIP auto-approval"),
            )
            conn.execute(
                "UPDATE bots SET status='deploying',approval_status='approved' WHERE id=?",
                (bot_id,),
            )
        else:
            cur = conn.execute(
                "INSERT INTO approvals(bot_id,owner_id,status,requested_at) VALUES(?,?,?,?)",
                (bot_id, update.effective_user.id, "pending", utc_now()),
            )
            conn.execute(
                "UPDATE bots SET status='pending',approval_status='pending' WHERE id=?",
                (bot_id,),
            )
        conn.commit()
    clear_operation(update.effective_user.id)
    if vip:
        await safe_send(
            update,
            "💎 VIP auto-approval complete.\n\n⚙️ Processing your deployment...",
            user_keyboard(),
        )
        # The user bot's deployment ticker consumes the shared DB request.
        log_event("INFO", "vip_auto_approval", update.effective_user.id, bot_id)
    else:
        await safe_send(
            update,
            "⏳ Your bot has been submitted successfully.\n\nWaiting for admin approval...",
            user_keyboard(),
        )
        log_event("INFO", "approval_requested", update.effective_user.id, bot_id, "pending")


# ============================================================
# BOT LIST / DETAILS / ACTIONS
# ============================================================
def bot_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [["▶️ Start", "⏹ Stop", "🔄 Restart"], ["📁 Files", "📜 Logs", "🗑 Delete"], ["⬅️ Back", "❌ Cancel"]],
        resize_keyboard=True,
        is_persistent=True,
    )


async def show_my_bots(update: Update) -> None:
    if not await require_active(update):
        return
    uid = update.effective_user.id
    with db_connect() as conn:
        rows = conn.execute(
            """SELECT id,name,status FROM bots
               WHERE owner_id=? AND status!='deleted'
               ORDER BY id DESC LIMIT ?""",
            (uid, PAGE_SIZE),
        ).fetchall()
    if not rows:
        await safe_send(update, "🤖 My Bots\n\nYou have no hosted bots yet.", user_keyboard())
        return
    text = "🤖 My Bots\n\n"
    for i, row in enumerate(rows, 1):
        icon = {"running": "🟢", "stopped": "⏹", "pending": "⏳", "deploying": "⚙️", "error": "🔴", "awaiting_files": "📦"}.get(row["status"], "•")
        text += f"{i}️⃣ {short_name(row['name'])} — {icon} {row['status'].title()}\n"
    # ReplyKeyboard-only list navigation is the requested primary UX; use text selection.
    set_operation(uid, "select_bot", {"ids": [r["id"] for r in rows]})
    await safe_send(update, text + "\nReply with the bot number to open it, or use Cancel.", ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True))


async def select_bot_by_number(update: Update, text: str) -> bool:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "select_bot":
        return False
    try:
        index = int(text) - 1
    except ValueError:
        await safe_send(update, "❌ Enter the bot number shown in the list.")
        return True
    ids = op[1].get("ids", [])
    if index < 0 or index >= len(ids):
        await safe_send(update, "❌ Invalid bot number.")
        return True
    bot_id = int(ids[index])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.")
        clear_operation(update.effective_user.id)
        return True
    clear_operation(update.effective_user.id)
    await show_bot_details(update, bot_id)
    return True


async def show_bot_details(update: Update, bot_id: int) -> None:
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ You do not have access to this bot.", user_keyboard())
        return
    with db_connect() as conn:
        files = conn.execute("SELECT COUNT(*) c FROM bot_files WHERE bot_id=?", (bot_id,)).fetchone()["c"]
        user = conn.execute("SELECT username FROM users WHERE telegram_id=?", (bot["owner_id"],)).fetchone()
    username = f"@{user['username']}" if user and user["username"] else str(bot["owner_id"])
    await safe_send(
        update,
        f"🤖 {bot['name']}\n\n"
        f"Owner: {username}\n"
        f"Status: {bot['status']}\n"
        f"Files: {files}\n"
        f"Storage: {human_size(bot['storage_used'])}\n"
        f"Created: {bot['created_at'][:10]}\n"
        f"Last Restart: {(bot['last_restart'] or 'Never')}",
        bot_menu_keyboard(),
    )
    set_operation(update.effective_user.id, "selected_bot", {"bot_id": bot_id})


async def start_user_bot(update: Update) -> None:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "selected_bot":
        await safe_send(update, "ℹ️ Select a bot from My Bots first.", user_keyboard())
        return
    bot_id = int(op[1]["bot_id"])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return
    if bot["approval_status"] != "approved":
        await safe_send(update, "⏳ This bot is not approved yet.", bot_menu_keyboard())
        return
    if pid_alive(bot["pid"]):
        await safe_send(update, "🟢 Bot is already running.", bot_menu_keyboard())
        return
    await safe_send(update, "⚙️ Starting bot…", bot_menu_keyboard())
    ok, reason = await deploy_bot(bot_id)
    await safe_send(update, "✅ Bot started successfully." if ok else f"❌ Start failed.\nReason: {reason}", bot_menu_keyboard())


async def stop_user_bot(update: Update) -> None:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "selected_bot":
        await safe_send(update, "ℹ️ Select a bot first.", user_keyboard())
        return
    bot_id = int(op[1]["bot_id"])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return
    pid = bot["pid"]
    ok = await stop_process(int(pid)) if pid else True
    with db_connect() as conn:
        conn.execute("UPDATE bots SET status='stopped',pid=NULL WHERE id=?", (bot_id,))
        conn.commit()
    await safe_send(update, "⏹ Bot stopped." if ok else "❌ Could not stop the bot.", bot_menu_keyboard())
    log_event("INFO", "bot_stop", update.effective_user.id, bot_id)


async def restart_user_bot(update: Update) -> None:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "selected_bot":
        await safe_send(update, "ℹ️ Select a bot first.", user_keyboard())
        return
    bot_id = int(op[1]["bot_id"])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return
    await safe_send(update, "🔄 Restarting bot…", bot_menu_keyboard())
    ok, reason = await deploy_bot(bot_id)
    await safe_send(update, "✅ Bot restarted successfully." if ok else f"❌ Restart failed.\nReason: {reason}", bot_menu_keyboard())
    log_event("INFO" if ok else "ERROR", "bot_restart", update.effective_user.id, bot_id, reason)


async def logs_user_bot(update: Update) -> None:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "selected_bot":
        await safe_send(update, "ℹ️ Select a bot first.", user_keyboard())
        return
    bot = authorized_owner(int(op[1]["bot_id"]), update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return
    path = logs_path(bot)
    if not path.exists():
        await safe_send(update, "📜 No runtime logs are available yet.", bot_menu_keyboard())
        return
    data = path.read_text(encoding="utf-8", errors="replace")
    data = data[-5000:] if data else "No logs."
    await safe_send(update, f"📜 Logs\n\n{data}", bot_menu_keyboard())


async def files_user_bot(update: Update) -> None:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "selected_bot":
        await safe_send(update, "ℹ️ Select a bot first.", user_keyboard())
        return
    bot = authorized_owner(int(op[1]["bot_id"]), update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return
    with db_connect() as conn:
        files = conn.execute(
            "SELECT * FROM bot_files WHERE bot_id=? ORDER BY id ASC LIMIT ?",
            (bot["id"], PAGE_SIZE),
        ).fetchall()
    if not files:
        await safe_send(update, "📁 No files uploaded.", bot_menu_keyboard())
        return
    text = f"📁 {bot['name']} Files\n\n"
    for idx, f in enumerate(files, 1):
        text += f"{idx}️⃣ {f['original_filename']} — {human_size(f['file_size'])}\n"
    await safe_send(update, text + "\nFile editing/replacement is intentionally limited in this build; deployment always rebuilds from stored files.", bot_menu_keyboard())


async def delete_user_bot(update: Update) -> None:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "selected_bot":
        await safe_send(update, "ℹ️ Select a bot first.", user_keyboard())
        return
    bot_id = int(op[1]["bot_id"])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return
    set_operation(update.effective_user.id, "confirm_delete_bot", {"bot_id": bot_id})
    await safe_send(update, "⚠️ Delete this bot and its stored files?\nReply YES to confirm or ❌ Cancel.")


async def confirm_delete(update: Update, text: str) -> bool:
    op = get_operation(update.effective_user.id)
    if not op or op[0] != "confirm_delete_bot":
        return False
    if text.strip().upper() != "YES":
        await safe_send(update, "Deletion cancelled.")
        clear_operation(update.effective_user.id)
        return True
    bot_id = int(op[1]["bot_id"])
    bot = authorized_owner(bot_id, update.effective_user.id)
    if not bot:
        clear_operation(update.effective_user.id)
        await safe_send(update, "⛔ Access denied.", user_keyboard())
        return True
    try:
        if bot["pid"]:
            await stop_process(int(bot["pid"]))
        staging = UPLOAD_DIR / bot["internal_id"]
        runtime = HOSTED_DIR / bot["internal_id"]
        shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(runtime, ignore_errors=True)
        with db_connect() as conn:
            storage = conn.execute("SELECT storage_used FROM bots WHERE id=?", (bot_id,)).fetchone()["storage_used"]
            conn.execute("UPDATE users SET storage_used=MAX(storage_used-?,0) WHERE telegram_id=?", (storage, update.effective_user.id))
            conn.execute("DELETE FROM bots WHERE id=?", (bot_id,))
            conn.commit()
        clear_operation(update.effective_user.id)
        await safe_send(update, "🗑 Bot deleted successfully.", user_keyboard())
        log_event("INFO", "bot_deleted", update.effective_user.id, bot_id)
    except Exception:
        LOGGER.exception("Delete bot failed")
        await safe_send(update, "❌ Could not delete the bot safely.", user_keyboard())
    return True


# ============================================================
# MESSAGE ROUTER
# ============================================================
BUTTONS = {
    "⏹ Stop": stop_user_bot,
    "🔄 Restart": restart_user_bot,
    "📜 Logs": logs_user_bot,
    "📁 Files": files_user_bot,
    "🗑 Delete": delete_user_bot,
}


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not update.message:
        return
    if not await require_active(update):
        return
    text = main_text(update.message.text or "")

    # Primary navigation
    if text == "➕ New Bot":
        await new_bot_start(update)
        return
    if text == "🤖 My Bots":
        await show_my_bots(update)
        return
    if text == "💎 VIP":
        await show_vip(update)
        return
    if text == "💾 My Storage":
        await show_storage(update)
        return
    if text == "👑 Contact Admin":
        await contact_admin(update)
        return
    if text == "❌ Cancel":
        await cancel_action(update, context)
        return
    if text == "⬅️ Back":
        clear_operation(update.effective_user.id)
        await safe_send(update, "🏠 Main menu", user_keyboard())
        return
    if text == UPLOAD_FINISH:
        await finish_uploads(update)
        return
    if text in BUTTONS:
        await BUTTONS[text](update)
        return
    if text == "▶️ Start":
        await start_user_bot(update)
        return

    # Stateful input
    if await confirm_delete(update, text):
        return
    op = get_operation(update.effective_user.id)
    if op:
        if await handle_new_bot_name(update, text):
            return
        if await handle_new_bot_username(update, text):
            return
        if await select_bot_by_number(update, text):
            return

    # When a user is waiting for upload, plain text is fine.
    if op and op[0] == "upload_files":
        await safe_send(update, "📦 Please upload files, then press ✅ Done.")
        return

    await safe_send(update, "ℹ️ Please use the buttons below.", user_keyboard())


# ============================================================
# ERROR HANDLER
# ============================================================
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOGGER.error("Unhandled bot error: %s", context.error, exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("❌ Something went wrong. Please try again.")
        except Exception:
            pass



async def deployment_ticker(application: Application) -> None:
    """Consume DB deployment requests created by Admin.py.
    This runs in the user bot process, so it owns the async Telegram client and
    deployment subprocess. A short interval keeps the admin->user handoff responsive
    without high-frequency polling.
    """
    while True:
        try:
            with db_connect() as conn:
                rows = conn.execute(
                    """SELECT b.id,b.owner_id,b.status,b.approval_status
                       FROM bots b
                       WHERE b.status='deploying' AND b.approval_status='approved'
                       ORDER BY b.id ASC LIMIT 3"""
                ).fetchall()
                for row in rows:
                    conn.execute(
                        "UPDATE bots SET status='deployment_queued' WHERE id=?",
                        (row["id"],),
                    )
                conn.commit()
            for row in rows:
                await background_deploy(application, int(row["id"]), int(row["owner_id"]))
        except Exception:
            LOGGER.exception("Deployment ticker failure")
        await asyncio.sleep(2.0)


async def post_init(application: Application) -> None:
    init_db()
    await orphan_recovery()
    application.create_task(deployment_ticker(application), name='deployment-ticker')


def build_application() -> Application:
    application = (
        ApplicationBuilder()
        .token(USER_BOT_TOKEN)
        .post_init(post_init)
        .build()
    )
    application.add_handler(CommandHandler("start", start_cmd))
    application.add_handler(CommandHandler("help", help_cmd))
    application.add_handler(MessageHandler(filters.Document.ALL, handle_document_upload))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    application.add_error_handler(error_handler)
    return application


def main() -> None:
    if USER_BOT_TOKEN == "YOUR_USER_BOT_TOKEN":
        raise SystemExit("Please set USER_BOT_TOKEN in Bot.py before starting.")
    if ADMIN_ID <= 0:
        raise SystemExit("Please set a valid ADMIN_ID in Bot.py.")
    init_db()
    LOGGER.info("Starting user hosting bot")
    app = build_application()
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()
