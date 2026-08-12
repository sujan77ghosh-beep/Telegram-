#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram Hosting Bot - Admin Bot
Python 3.10+
python-telegram-bot 22.8+
Uses the same Hosting.db as Bot.py.
No third-party process-monitoring library. No shell=True.

Run:
    python Admin.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import Application, ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

# ============================================================
# CONFIGURATION PLACEHOLDERS
# ============================================================
ADMIN_BOT_TOKEN = "8920252982:AAFYqWC3Vjzc93cpPd7M3wJ1Nn8hCHhhO0Y"
ADMIN_USERNAME = "@hellosujan"
ADMIN_ID = 8978999854

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "Hosting.db"
HOSTED_DIR = BASE_DIR / "hosted_bots"
UPLOAD_DIR = BASE_DIR / "bot_uploads"
RUNTIME_LOG_DIR = BASE_DIR / "runtime_logs"
APP_LOG_PATH = BASE_DIR / "hosting_admin.log"

HOSTED_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
RUNTIME_LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    handlers=[logging.FileHandler(APP_LOG_PATH, encoding="utf-8"), logging.StreamHandler()],
)
LOGGER = logging.getLogger("hosting.admin")

PAGE_SIZE = 8
ADMIN_KB = [
    ["📊 Dashboard", "👥 Users", "🤖 All Bots"],
    ["⏳ Approval", "💎 VIP Users", "💾 Storage"],
    ["📢 Broadcast", "⚙️ Settings", "❌ Cancel"],
]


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
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def human_size(n: int) -> str:
    v = float(n or 0)
    for u in ["B", "KB", "MB", "GB", "TB"]:
        if v < 1024 or u == "TB":
            return f"{int(v)} {u}" if u == "B" else f"{v:.1f} {u}"
        v /= 1024
    return f"{v:.1f} TB"


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=20, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def init_db() -> None:
    defaults = {
        "welcome_message": "🚀 Welcome to Telegram Hosting!\n\nHost and manage your Telegram bots easily.\n\nChoose an option below 👇",
        "max_file_mb": "20",
        "default_storage_mb": "100",
        "max_bots_user": "5",
        "vip_storage_mb": "1000",
        "vip_bot_limit": "25",
        "contact_admin_url": f"https://t.me/{ADMIN_USERNAME.lstrip('@')}",
    }
    with db_connect() as conn:
        conn.executescript(SCHEMA)
        for k, v in defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        conn.commit()


def setting(key: str, fallback: str = "") -> str:
    with db_connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else fallback


def set_setting(key: str, value: str) -> None:
    with db_connect() as conn:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        conn.commit()


def log_event(level: str, event: str, user_id: int | None = None, bot_id: int | None = None, details: str = "") -> None:
    try:
        with db_connect() as conn:
            conn.execute(
                "INSERT INTO logs(level,event,user_id,bot_id,details,created_at) VALUES(?,?,?,?,?,?)",
                (level, event, user_id, bot_id, details[:5000], utc_now()),
            )
            conn.commit()
    except Exception:
        LOGGER.exception("Failed DB event log")


def keyboard():
    return ReplyKeyboardMarkup(ADMIN_KB, resize_keyboard=True, is_persistent=True)


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


async def guard(update: Update) -> bool:
    if not is_admin(update):
        if update.effective_message:
            await update.effective_message.reply_text("⛔ Unauthorized access.")
        return False
    return True


def set_op(operation: str, payload: dict) -> None:
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO user_operations(user_id,operation,payload,updated_at)
               VALUES(?,?,?,?)
               ON CONFLICT(user_id) DO UPDATE SET operation=excluded.operation,payload=excluded.payload,updated_at=excluded.updated_at""",
            (ADMIN_ID, operation, json.dumps(payload), utc_now()),
        )
        conn.commit()


def get_op():
    with db_connect() as conn:
        row = conn.execute("SELECT operation,payload FROM user_operations WHERE user_id=?", (ADMIN_ID,)).fetchone()
    if not row:
        return None
    try:
        return row["operation"], json.loads(row["payload"])
    except Exception:
        return row["operation"], {}


def clear_op():
    with db_connect() as conn:
        conn.execute("DELETE FROM user_operations WHERE user_id=?", (ADMIN_ID,))
        conn.commit()


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    init_db()
    await update.message.reply_text("🛡 Telegram Hosting Admin Panel\n\nChoose an option below.", reply_markup=keyboard())


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    await update.message.reply_text("Use the admin reply keyboard to manage users, bots, approvals, VIP, storage, broadcasts and settings.", reply_markup=keyboard())


# ============================================================
# DASHBOARD
# ============================================================
async def dashboard(update: Update):
    if not await guard(update):
        return
    with db_connect() as conn:
        total_users = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
        active_users = conn.execute("SELECT COUNT(*) c FROM users WHERE banned=0").fetchone()["c"]
        vip = conn.execute("SELECT COUNT(*) c FROM users WHERE vip=1").fetchone()["c"]
        total_bots = conn.execute("SELECT COUNT(*) c FROM bots WHERE status!='deleted'").fetchone()["c"]
        running = conn.execute("SELECT COUNT(*) c FROM bots WHERE status='running'").fetchone()["c"]
        stopped = conn.execute("SELECT COUNT(*) c FROM bots WHERE status='stopped'").fetchone()["c"]
        pending = conn.execute("SELECT COUNT(*) c FROM bots WHERE status IN ('pending','awaiting_approval') OR approval_status='pending'").fetchone()["c"]
        storage = conn.execute("SELECT COALESCE(SUM(storage_used),0) s FROM users").fetchone()["s"]
        today = datetime.now(timezone.utc).date().isoformat()
        deployments = conn.execute("SELECT COUNT(*) c FROM deployments WHERE started_at LIKE ?", (today + "%",)).fetchone()["c"]
        failed = conn.execute("SELECT COUNT(*) c FROM deployments WHERE status='failed' AND started_at LIKE ?", (today + "%",)).fetchone()["c"]
    text = (
        "📊 Hosting Dashboard\n\n"
        f"👥 Total Users: {total_users}\n"
        f"🟢 Active Users: {active_users}\n"
        f"💎 VIP Users: {vip}\n\n"
        f"🤖 Total Bots: {total_bots}\n"
        f"🟢 Running: {running}\n"
        f"🔴 Stopped: {stopped}\n"
        f"⏳ Pending: {pending}\n\n"
        f"💾 Storage Used: {human_size(storage)}\n"
        f"📅 Today's Deployments: {deployments}\n"
        f"❌ Failed: {failed}"
    )
    await update.message.reply_text(text, reply_markup=keyboard())


# ============================================================
# USERS + PAGINATION
# ============================================================
async def users_list(update: Update, page: int = 0):
    if not await guard(update):
        return
    offset = page * PAGE_SIZE
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY joined_at DESC LIMIT ? OFFSET ?",
            (PAGE_SIZE, offset),
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    lines = [f"👥 Users — Page {page+1}/{pages}\n"]
    for i, row in enumerate(rows, 1):
        name = f"@{row['username']}" if row["username"] else str(row["telegram_id"])
        lines.append(f"{i}️⃣ {name} — {'💎 VIP' if row['vip'] else '👤 User'}{' — 🚫 Banned' if row['banned'] else ''}")
    if len(rows) == 0:
        lines.append("No users.")
    set_op("user_page", {"page": page})
    await update.message.reply_text(
        "\n".join(lines) + "\n\nReply with a number to open a user.",
        reply_markup=ReplyKeyboardMarkup([["⬅️ Previous", "➡️ Next"], ["🏠 Back", "❌ Cancel"]], resize_keyboard=True),
    )


async def user_selected(update: Update, index_text: str):
    op = get_op()
    if not op or op[0] != "user_page":
        return False
    try:
        idx = int(index_text) - 1
    except ValueError:
        return False
    page = int(op[1]["page"])
    with db_connect() as conn:
        rows = conn.execute("SELECT * FROM users ORDER BY joined_at DESC LIMIT ? OFFSET ?", (PAGE_SIZE, page * PAGE_SIZE)).fetchall()
    if idx < 0 or idx >= len(rows):
        await update.message.reply_text("❌ Invalid user number.")
        return True
    user_id = int(rows[idx]["telegram_id"])
    set_op("selected_user", {"user_id": user_id})
    await user_details(update, user_id)
    return True


async def user_details(update: Update, user_id: int):
    with db_connect() as conn:
        u = conn.execute("SELECT * FROM users WHERE telegram_id=?", (user_id,)).fetchone()
        stats = conn.execute(
            "SELECT COUNT(*) c FROM bots WHERE owner_id=? AND status!='deleted'", (user_id,)
        ).fetchone()["c"]
    if not u:
        await update.message.reply_text("❌ User not found.", reply_markup=keyboard())
        return
    username = f"@{u['username']}" if u["username"] else "(no username)"
    text = (
        "👤 User Information\n\n"
        f"Username: {username}\n"
        f"ID: {u['telegram_id']}\n"
        f"Status: {'🚫 Banned' if u['banned'] else '🟢 Active'}\n"
        f"VIP: {'💎 Yes' if u['vip'] else 'No'}\n"
        f"Bots: {stats}\n"
        f"Storage: {human_size(u['storage_used'])} / {human_size(u['storage_limit'])}\n"
        f"Joined: {u['joined_at'][:10]}"
    )
    await update.message.reply_text(
        text,
        reply_markup=ReplyKeyboardMarkup(
            [["🤖 Bots", "🤖 Bot Limit", "💾 Storage"], ["💎 VIP", "🚫 Ban", "🗑 Delete"], ["⬅️ Back", "❌ Cancel"]],
            resize_keyboard=True,
        ),
    )


async def user_bots(update: Update, user_id: int):
    with db_connect() as conn:
        rows = conn.execute("SELECT id,name,status FROM bots WHERE owner_id=? AND status!='deleted' ORDER BY id DESC", (user_id,)).fetchall()
    if not rows:
        await update.message.reply_text("🤖 No bots.", reply_markup=keyboard())
        return
    text = "🤖 User Bots\n\n" + "\n".join(
        f"{i+1}️⃣ {r['name']} — {r['status']}" for i, r in enumerate(rows[:PAGE_SIZE])
    )
    await update.message.reply_text(text, reply_markup=ReplyKeyboardMarkup([["⬅️ Back"], ["❌ Cancel"]], resize_keyboard=True))


async def modify_user_quota(update: Update, kind: str):
    op = get_op()
    if not op or op[0] != "selected_user":
        await update.message.reply_text("ℹ️ Select a user first.", reply_markup=keyboard())
        return
    user_id = int(op[1]["user_id"])
    with db_connect() as conn:
        u = conn.execute("SELECT * FROM users WHERE telegram_id=?", (user_id,)).fetchone()
    if not u:
        await update.message.reply_text("❌ User not found.")
        return
    set_op(f"set_{kind}", {"user_id": user_id})
    if kind == "bot_limit":
        await update.message.reply_text(f"🤖 Current Bot Limit: {u['bot_limit']}\n\nEnter the new bot limit:")
    else:
        await update.message.reply_text(
            f"💾 Current Storage Limit: {human_size(u['storage_limit'])}\n📦 Used: {human_size(u['storage_used'])}\n\nEnter the new storage limit in MB:"
        )


# ============================================================
# APPROVALS
# ============================================================
async def approvals_list(update: Update):
    if not await guard(update):
        return
    with db_connect() as conn:
        rows = conn.execute(
            """SELECT a.id,a.bot_id,b.name,u.username,b.storage_used
               FROM approvals a JOIN bots b ON b.id=a.bot_id JOIN users u ON u.telegram_id=a.owner_id
               WHERE a.status='pending' ORDER BY a.id DESC LIMIT ?""",
            (PAGE_SIZE,),
        ).fetchall()
    if not rows:
        await update.message.reply_text("⏳ Pending Approvals\n\nNo pending approvals.", reply_markup=keyboard())
        return
    text = "⏳ Pending Approvals\n\n"
    for i, r in enumerate(rows, 1):
        owner = f"@{r['username']}" if r['username'] else str(r['bot_id'])
        text += f"{i}️⃣ {r['name']} 👤 {owner} 💾 {human_size(r['storage_used'])}\n"
    set_op("approval_list", {"ids": [r["id"] for r in rows]})
    await update.message.reply_text(
        text + "\nReply with the approval number.",
        reply_markup=ReplyKeyboardMarkup([["🏠 Back", "❌ Cancel"]], resize_keyboard=True),
    )


async def approval_selected(update: Update, idx_text: str) -> bool:
    op = get_op()
    if not op or op[0] != "approval_list":
        return False
    try:
        idx = int(idx_text) - 1
    except ValueError:
        return False
    ids = op[1]["ids"]
    if idx < 0 or idx >= len(ids):
        await update.message.reply_text("❌ Invalid approval number.")
        return True
    approval_id = int(ids[idx])
    with db_connect() as conn:
        row = conn.execute(
            """SELECT a.*,b.name,b.storage_used,u.username
               FROM approvals a JOIN bots b ON b.id=a.bot_id JOIN users u ON u.telegram_id=a.owner_id
               WHERE a.id=?""", (approval_id,)
        ).fetchone()
    if not row:
        await update.message.reply_text("❌ Approval not found.", reply_markup=keyboard())
        return True
    set_op("selected_approval", {"approval_id": approval_id})
    owner = f"@{row['username']}" if row["username"] else str(row["owner_id"])
    await update.message.reply_text(
        f"⏳ Approval Details\n\n"
        f"🤖 Bot: {row['name']}\n"
        f"👤 Owner: {owner}\n"
        f"📦 Storage: {human_size(row['storage_used'])}",
        reply_markup=ReplyKeyboardMarkup([["✅ Approve", "❌ Reject"], ["⬅️ Back", "❌ Cancel"]], resize_keyboard=True),
    )
    return True


async def approve_selected(update: Update):
    op = get_op()
    if not op or op[0] != "selected_approval":
        await update.message.reply_text("ℹ️ Select an approval first.", reply_markup=keyboard())
        return
    approval_id = int(op[1]["approval_id"])
    with db_connect() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id=? AND status='pending'", (approval_id,)).fetchone()
        if not row:
            await update.message.reply_text("❌ Approval is no longer pending.", reply_markup=keyboard())
            return
        conn.execute(
            "UPDATE approvals SET status='approved',decided_at=?,decided_by=? WHERE id=?",
            (utc_now(), ADMIN_ID, approval_id),
        )
        conn.execute(
            "UPDATE bots SET approval_status='approved',status='deploying' WHERE id=?",
            (row["bot_id"],),
        )
        conn.commit()
    clear_op()
    await update.message.reply_text("✅ Approval accepted. Deployment has started in the user bot process.", reply_markup=keyboard())
    log_event("INFO", "approval_approved", row["owner_id"], row["bot_id"])
    try:
        await update.application.bot.send_message(row["owner_id"], "✅ Your bot has been approved.\n⚙️ Processing your deployment...")
    except Exception:
        LOGGER.exception("Could not notify user")
    # Shared DB flag is the hand-off mechanism. User bot sees it on next managed action.
    # For immediate deployment, start a detached copy of Bot.py with a one-shot mode is intentionally avoided.
    # Instead use a tiny async trigger through a localhost-free approach: the user bot's next polling cycle will process it.
    # To guarantee immediate deployment while keeping one main file, we store a deployment request consumed by Bot.py's ticker.
    with db_connect() as conn:
        conn.execute(
            "INSERT INTO logs(level,event,user_id,bot_id,details,created_at) VALUES(?,?,?,?,?,?)",
            ("INFO", "deployment_requested", row["owner_id"], row["bot_id"], "approved_by_admin", utc_now()),
        )
        conn.commit()


async def reject_selected(update: Update):
    op = get_op()
    if not op or op[0] != "selected_approval":
        await update.message.reply_text("ℹ️ Select an approval first.", reply_markup=keyboard())
        return
    set_op("reject_reason", {"approval_id": int(op[1]["approval_id"])})
    await update.message.reply_text("❌ Enter optional rejection reason. Send '-' for no specific reason.")


# ============================================================
# VIP
# ============================================================
async def vip_menu(update: Update):
    if not await guard(update):
        return
    with db_connect() as conn:
        count = conn.execute("SELECT COUNT(*) c FROM users WHERE vip=1").fetchone()["c"]
    await update.message.reply_text(
        f"💎 VIP Management\n\n👥 Total VIP: {count}",
        reply_markup=ReplyKeyboardMarkup([["➕ Add VIP", "➖ Remove VIP"], ["📋 VIP List"], ["🏠 Back"]], resize_keyboard=True),
    )


async def vip_list(update: Update):
    with db_connect() as conn:
        rows = conn.execute("SELECT telegram_id,username FROM users WHERE vip=1 ORDER BY telegram_id DESC LIMIT ?", (PAGE_SIZE,)).fetchall()
    if not rows:
        await update.message.reply_text("💎 No VIP users.", reply_markup=keyboard())
        return
    text = "💎 VIP Users\n\n" + "\n".join(
        f"{i+1}️⃣ @{r['username']}" if r["username"] else f"{i+1}️⃣ {r['telegram_id']}"
        for i, r in enumerate(rows)
    )
    await update.message.reply_text(text, reply_markup=ReplyKeyboardMarkup([["⬅️ Back"], ["❌ Cancel"]], resize_keyboard=True))


async def vip_add_prompt(update: Update, add: bool):
    set_op("vip_add" if add else "vip_remove", {})
    cmd = "/addvip @username" if add else "/removevip @username"
    await update.message.reply_text(f"Send command:\n{cmd}", reply_markup=ReplyKeyboardMarkup([["⬅️ Back"], ["❌ Cancel"]], resize_keyboard=True))


async def vip_command(update: Update, context: ContextTypes.DEFAULT_TYPE, add: bool):
    if not await guard(update):
        return
    if not context.args:
        await update.message.reply_text("Usage: /addvip @username" if add else "Usage: /removevip @username")
        return
    username = context.args[0].lstrip("@")
    with db_connect() as conn:
        row = conn.execute(
            "SELECT telegram_id FROM users WHERE lower(username)=lower(?)", (username,)
        ).fetchone()
        if not row:
            await update.message.reply_text("❌ User not found.")
            return
        uid = int(row["telegram_id"])
        conn.execute("UPDATE users SET vip=? WHERE telegram_id=?", (1 if add else 0, uid))
        if add:
            conn.execute(
                "INSERT OR REPLACE INTO vip_users(user_id,added_at,added_by) VALUES(?,?,?)",
                (uid, utc_now(), ADMIN_ID),
            )
            # VIP quota upgrade.
            storage = int(setting("vip_storage_mb", "1000")) * 1024 * 1024
            limit = int(setting("vip_bot_limit", "25"))
            conn.execute(
                "UPDATE users SET storage_limit=?, bot_limit=? WHERE telegram_id=?",
                (storage, limit, uid),
            )
        else:
            conn.execute("DELETE FROM vip_users WHERE user_id=?", (uid,))
        conn.commit()
    clear_op()
    await update.message.reply_text("✅ VIP status updated.", reply_markup=keyboard())
    log_event("INFO", "vip_change", uid, details=f"vip={add}")


# ============================================================
# ALL BOTS + CONTROL
# ============================================================
async def all_bots(update: Update):
    if not await guard(update):
        return
    with db_connect() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM bots").fetchone()["c"]
        running = conn.execute("SELECT COUNT(*) c FROM bots WHERE status='running'").fetchone()["c"]
        stopped = conn.execute("SELECT COUNT(*) c FROM bots WHERE status='stopped'").fetchone()["c"]
    await update.message.reply_text(
        f"🤖 Bot Management\n\n📦 Total Bots: {total}\n🟢 Running: {running}\n⏹ Stopped: {stopped}",
        reply_markup=ReplyKeyboardMarkup([["🟢 Running", "⏹ Stopped"], ["🏠 Back"]], resize_keyboard=True),
    )


async def bot_category(update: Update, status: str):
    with db_connect() as conn:
        rows = conn.execute(
            "SELECT id,name,status,owner_id FROM bots WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, PAGE_SIZE),
        ).fetchall()
    if not rows:
        await update.message.reply_text("No bots in this category.", reply_markup=keyboard())
        return
    text = f"🤖 {status.title()} Bots\n\n"
    for i, r in enumerate(rows, 1):
        text += f"{i}️⃣ {r['name']} — owner {r['owner_id']}\n"
    set_op("admin_bot_list", {"ids": [r["id"] for r in rows]})
    await update.message.reply_text(text + "\nReply with a number.", reply_markup=ReplyKeyboardMarkup([["⬅️ Back"], ["❌ Cancel"]], resize_keyboard=True))


async def admin_bot_selected(update: Update, text: str) -> bool:
    op = get_op()
    if not op or op[0] != "admin_bot_list":
        return False
    try:
        idx = int(text) - 1
    except ValueError:
        return False
    ids = op[1]["ids"]
    if idx < 0 or idx >= len(ids):
        await update.message.reply_text("❌ Invalid bot number.")
        return True
    bot_id = int(ids[idx])
    with db_connect() as conn:
        b = conn.execute("SELECT b.*,u.username FROM bots b JOIN users u ON u.telegram_id=b.owner_id WHERE b.id=?", (bot_id,)).fetchone()
        fc = conn.execute("SELECT COUNT(*) c FROM bot_files WHERE bot_id=?", (bot_id,)).fetchone()["c"]
    if not b:
        await update.message.reply_text("❌ Bot not found.", reply_markup=keyboard())
        return True
    set_op("selected_admin_bot", {"bot_id": bot_id})
    owner = f"@{b['username']}" if b["username"] else str(b["owner_id"])
    await update.message.reply_text(
        f"🤖 {b['name']}\n\nOwner: {owner}\nBot ID: {bot_id}\nStatus: {b['status']}\nFiles: {fc}\nStorage: {human_size(b['storage_used'])}\nCreated: {b['created_at'][:10]}\nLast Restart: {b['last_restart'] or 'Never'}",
        reply_markup=ReplyKeyboardMarkup([["📁 Files", "▶️ Start", "⏹ Stop"], ["🔄 Restart", "📜 Logs", "🗑 Delete"], ["⬅️ Back", "❌ Cancel"]], resize_keyboard=True),
    )
    return True


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        if os.name == "nt":
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


async def signal_pid(pid: int, force: bool = False) -> bool:
    try:
        if not pid_alive(pid):
            return True
        if os.name == "nt":
            cmd = ["taskkill", "/PID", str(pid), "/T", "/F"]
            proc = await asyncio.create_subprocess_exec(*cmd)
            await proc.wait()
            return proc.returncode == 0
        os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        return True
    except Exception:
        LOGGER.exception("PID operation failed")
        return False


async def admin_bot_control(update: Update, action: str):
    op = get_op()
    if not op or op[0] != "selected_admin_bot":
        await update.message.reply_text("ℹ️ Select a bot first.", reply_markup=keyboard())
        return
    bot_id = int(op[1]["bot_id"])
    with db_connect() as conn:
        b = conn.execute("SELECT * FROM bots WHERE id=?", (bot_id,)).fetchone()
    if not b:
        await update.message.reply_text("❌ Bot not found.")
        return

    if action == "stop":
        ok = await signal_pid(int(b["pid"])) if b["pid"] else True
        with db_connect() as conn:
            conn.execute("UPDATE bots SET status='stopped',pid=NULL WHERE id=?", (bot_id,))
            conn.commit()
        await update.message.reply_text("⏹ Bot stopped." if ok else "❌ Stop failed.", reply_markup=keyboard())
    elif action in {"start", "restart"}:
        # Admin changes state to a deployment request consumed by Bot.py's managed ticker.
        with db_connect() as conn:
            conn.execute("UPDATE bots SET status='deploying' WHERE id=?", (bot_id,))
            conn.execute(
                "INSERT INTO logs(level,event,user_id,bot_id,details,created_at) VALUES(?,?,?,?,?,?)",
                ("INFO", f"admin_{action}_requested", b["owner_id"], bot_id, "", utc_now()),
            )
            conn.commit()
        await update.message.reply_text(
            f"⚙️ {action.title()} requested. The user bot process manager will execute it.",
            reply_markup=keyboard(),
        )
    elif action == "delete":
        set_op("confirm_admin_delete", {"bot_id": bot_id})
        await update.message.reply_text("⚠️ Reply YES to confirm deletion.")
    elif action == "logs":
        p = RUNTIME_LOG_DIR / f"{b['internal_id']}.log"
        if not p.exists():
            await update.message.reply_text("📜 No logs available.", reply_markup=keyboard())
            return
        data = p.read_text(encoding="utf-8", errors="replace")[-7000:]
        await update.message.reply_text(f"📜 Logs\n\n{data}", reply_markup=keyboard())
    elif action == "files":
        with db_connect() as conn:
            files = conn.execute("SELECT original_filename,file_size,uploaded_at FROM bot_files WHERE bot_id=? ORDER BY id ASC LIMIT ?", (bot_id, PAGE_SIZE)).fetchall()
        text = "📁 Files\n\n" + ("\n".join(f"{i+1}️⃣ {f['original_filename']} — {human_size(f['file_size'])}" for i,f in enumerate(files)) if files else "No files.")
        await update.message.reply_text(text, reply_markup=keyboard())


# ============================================================
# STORAGE
# ============================================================
async def storage_dashboard(update: Update):
    if not await guard(update):
        return
    total, used = shutil.disk_usage(BASE_DIR)
    with db_connect() as conn:
        users_storage = conn.execute("SELECT COALESCE(SUM(storage_used),0) s FROM users").fetchone()["s"]
        rows = conn.execute(
            "SELECT username,storage_used FROM users ORDER BY storage_used DESC LIMIT 5"
        ).fetchall()
    text = (
        "💾 Storage\n\n"
        f"Total: {human_size(total)}\n"
        f"Used: {human_size(used)}\n"
        f"Free: {human_size(total-used)}\n\n"
        f"Tracked User Storage: {human_size(users_storage)}\n\n"
        "Top Users:\n"
    )
    for r in rows:
        name = f"@{r['username']}" if r["username"] else "(no username)"
        text += f"👤 {name} — {human_size(r['storage_used'])}\n"
    await update.message.reply_text(text, reply_markup=keyboard())


# ============================================================
# BROADCAST
# ============================================================
async def broadcast_prompt(update: Update):
    if not await guard(update):
        return
    set_op("broadcast_message", {})
    await update.message.reply_text("📨 Send your broadcast message:", reply_markup=ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True))


async def run_broadcast(update: Update, audience: str, message: str):
    if audience == "vip":
        where = "WHERE vip=1 AND banned=0"
    elif audience == "nonvip":
        where = "WHERE vip=0 AND banned=0"
    else:
        where = "WHERE banned=0"
    with db_connect() as conn:
        users = [r["telegram_id"] for r in conn.execute(f"SELECT telegram_id FROM users {where}").fetchall()]
        cur = conn.execute(
            "INSERT INTO broadcasts(admin_id,audience,message,created_at) VALUES(?,?,?,?)",
            (ADMIN_ID, audience, message, utc_now()),
        )
        broadcast_id = cur.lastrowid
        conn.commit()
    sent = failed = 0
    for uid in users:
        try:
            await update.application.bot.send_message(uid, message)
            sent += 1
            await asyncio.sleep(0.05)
        except Exception as exc:
            failed += 1
            LOGGER.warning("Broadcast failed to %s: %s", uid, exc)
    with db_connect() as conn:
        conn.execute("UPDATE broadcasts SET sent=?,failed=? WHERE id=?", (sent, failed, broadcast_id))
        conn.commit()
    await update.message.reply_text(f"✅ Broadcast completed.\n\nSent: {sent}\nFailed: {failed}", reply_markup=keyboard())


# ============================================================
# SETTINGS
# ============================================================
async def settings_menu(update: Update):
    if not await guard(update):
        return
    await update.message.reply_text(
        "⚙️ Settings\n\n"
        f"📦 Max File Size: {setting('max_file_mb','20')} MB\n"
        f"💾 Default Storage: {setting('default_storage_mb','100')} MB\n"
        f"🤖 Max Bots/User: {setting('max_bots_user','5')}\n"
        f"🔗 Contact Admin URL: {setting('contact_admin_url','')}\n"
        f"📝 Welcome Message: {setting('welcome_message','')[:80]}",
        reply_markup=ReplyKeyboardMarkup(
            [["📦 Max File Size", "💾 Default Storage"], ["🤖 Max Bots/User", "🔗 Contact Admin URL"], ["📝 Welcome Message"], ["⬅️ Back"]],
            resize_keyboard=True,
        ),
    )


async def settings_prompt(update: Update, kind: str):
    set_op(f"setting_{kind}", {})
    prompts = {
        "max_file_size": f"Current: {setting('max_file_mb','20')} MB\nEnter new limit in MB:",
        "default_storage": f"Current: {setting('default_storage_mb','100')} MB\nEnter new default storage in MB:",
        "max_bots": f"Current: {setting('max_bots_user','5')}\nEnter new default max bots/user:",
        "contact_url": f"Current: {setting('contact_admin_url','')}\nEnter new Admin URL:",
        "welcome": f"Current welcome message:\n\n{setting('welcome_message','')}\n\nEnter the new welcome message:",
    }
    await update.message.reply_text(prompts[kind], reply_markup=ReplyKeyboardMarkup([["❌ Cancel"]], resize_keyboard=True))


def valid_url(value: str) -> bool:
    try:
        p = urlparse(value.strip())
        return p.scheme in {"http", "https"} and bool(p.netloc)
    except Exception:
        return False


async def handle_admin_input(update: Update, text: str) -> bool:
    op = get_op()
    if not op:
        return False

    typ, payload = op
    if typ.startswith("setting_"):
        kind = typ[8:]
        try:
            if kind == "max_file_size":
                n = int(text)
                if not 1 <= n <= 2048:
                    raise ValueError
                set_setting("max_file_mb", str(n))
            elif kind == "default_storage":
                n = int(text)
                if not 1 <= n <= 1024 * 1024:
                    raise ValueError
                set_setting("default_storage_mb", str(n))
            elif kind == "max_bots":
                n = int(text)
                if not 1 <= n <= 100:
                    raise ValueError
                set_setting("max_bots_user", str(n))
            elif kind == "contact_url":
                if not valid_url(text):
                    raise ValueError
                set_setting("contact_admin_url", text.strip())
            elif kind == "welcome":
                if not text.strip() or len(text) > 4000:
                    raise ValueError
                set_setting("welcome_message", text)
            else:
                return False
        except ValueError:
            await update.message.reply_text("❌ Invalid value. Please try again.")
            return True
        clear_op()
        await update.message.reply_text("✅ Setting updated successfully.", reply_markup=keyboard())
        log_event("INFO", "admin_setting_changed", details=kind)
        return True

    if typ in {"set_bot_limit", "set_storage_limit"}:
        try:
            n = int(text)
            if n < 1:
                raise ValueError
        except ValueError:
            await update.message.reply_text("❌ Enter a valid positive number.")
            return True
        uid = int(payload["user_id"])
        with db_connect() as conn:
            if typ == "set_bot_limit":
                conn.execute("UPDATE users SET bot_limit=? WHERE telegram_id=?", (n, uid))
            else:
                conn.execute("UPDATE users SET storage_limit=? WHERE telegram_id=?", (n * 1024 * 1024, uid))
            conn.commit()
        clear_op()
        await update.message.reply_text("✅ User quota updated successfully.", reply_markup=keyboard())
        return True

    if typ == "reject_reason":
        approval_id = int(payload["approval_id"])
        reason = "" if text.strip() == "-" else text[:500]
        with db_connect() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE id=? AND status='pending'", (approval_id,)).fetchone()
            if not row:
                await update.message.reply_text("❌ Approval is no longer pending.", reply_markup=keyboard())
                clear_op()
                return True
            conn.execute(
                "UPDATE approvals SET status='rejected',decided_at=?,decided_by=?,reason=? WHERE id=?",
                (utc_now(), ADMIN_ID, reason, approval_id),
            )
            conn.execute("UPDATE bots SET approval_status='rejected',status='rejected' WHERE id=?", (row["bot_id"],))
            conn.commit()
        clear_op()
        try:
            await update.application.bot.send_message(
                row["owner_id"],
                "❌ Your bot hosting request was rejected." + (f"\nReason: {reason}" if reason else ""),
                reply_markup=ReplyKeyboardMarkup([["➕ New Bot", "🤖 My Bots"], ["💾 My Storage", "💎 VIP"], ["❌ Cancel"]], resize_keyboard=True),
            )
        except Exception:
            LOGGER.exception("User notification failed")
        await update.message.reply_text("✅ Approval rejected.", reply_markup=keyboard())
        log_event("INFO", "approval_rejected", row["owner_id"], row["bot_id"], reason)
        return True

    if typ == "broadcast_message":
        clear_op()
        set_op("broadcast_audience", {"message": text})
        await update.message.reply_text(
            "Who should receive it?",
            reply_markup=ReplyKeyboardMarkup([["💎 VIP Users", "👤 Non-VIP Users"], ["👥 All Users", "❌ Cancel"]], resize_keyboard=True),
        )
        return True

    if typ == "broadcast_audience":
        audience_map = {"💎 VIP Users": "vip", "👤 Non-VIP Users": "nonvip", "👥 All Users": "all"}
        audience = audience_map.get(text)
        if not audience:
            return False
        msg = payload.get("message", "")
        clear_op()
        await update.message.reply_text("📢 Broadcast started…", reply_markup=keyboard())
        asyncio.create_task(run_broadcast(update, audience, msg))
        return True

    if typ == "confirm_admin_delete":
        if text.strip().upper() != "YES":
            clear_op()
            await update.message.reply_text("Deletion cancelled.", reply_markup=keyboard())
            return True
        bot_id = int(payload["bot_id"])
        with db_connect() as conn:
            b = conn.execute("SELECT * FROM bots WHERE id=?", (bot_id,)).fetchone()
        if not b:
            clear_op()
            await update.message.reply_text("❌ Bot not found.", reply_markup=keyboard())
            return True
        if b["pid"]:
            await signal_pid(int(b["pid"]), force=True)
        shutil.rmtree(HOSTED_DIR / b["internal_id"], ignore_errors=True)
        shutil.rmtree(UPLOAD_DIR / b["internal_id"], ignore_errors=True)
        with db_connect() as conn:
            conn.execute("UPDATE users SET storage_used=MAX(storage_used-?,0) WHERE telegram_id=?", (b["storage_used"], b["owner_id"]))
            conn.execute("DELETE FROM bots WHERE id=?", (bot_id,))
            conn.commit()
        clear_op()
        await update.message.reply_text("🗑 Bot deleted.", reply_markup=keyboard())
        return True

    return False


# ============================================================
# ADMIN MESSAGE ROUTER
# ============================================================
async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    text = (update.message.text or "").strip()

    # Main buttons
    if text == "📊 Dashboard":
        await dashboard(update); return
    if text == "👥 Users":
        await users_list(update, 0); return
    if text == "🤖 All Bots":
        await all_bots(update); return
    if text == "⏳ Approval":
        await approvals_list(update); return
    if text == "💎 VIP Users":
        await vip_menu(update); return
    if text == "💾 Storage":
        await storage_dashboard(update); return
    if text == "📢 Broadcast":
        await broadcast_prompt(update); return
    if text == "⚙️ Settings":
        await settings_menu(update); return
    if text == "❌ Cancel":
        clear_op(); await update.message.reply_text("✅ Current admin operation cancelled.", reply_markup=keyboard()); return
    if text in {"🏠 Back", "⬅️ Back"}:
        clear_op(); await update.message.reply_text("🏠 Admin menu", reply_markup=keyboard()); return
    if text == "⬅️ Previous":
        op = get_op()
        if op and op[0] == "user_page":
            await users_list(update, max(0, int(op[1]["page"]) - 1))
        else:
            await update.message.reply_text("No previous page.", reply_markup=keyboard())
        return
    if text == "➡️ Next":
        op = get_op()
        if op and op[0] == "user_page":
            await users_list(update, int(op[1]["page"]) + 1)
        else:
            await update.message.reply_text("No next page.", reply_markup=keyboard())
        return

    # User details
    op = get_op()
    if op and op[0] == "selected_user":
        uid = int(op[1]["user_id"])
        if text == "🤖 Bots":
            await user_bots(update, uid); return
        if text == "🤖 Bot Limit":
            await modify_user_quota(update, "bot_limit"); return
        if text == "💾 Storage":
            await modify_user_quota(update, "storage_limit"); return
        if text == "💎 VIP":
            with db_connect() as conn:
                u = conn.execute("SELECT vip FROM users WHERE telegram_id=?", (uid,)).fetchone()
                new = 0 if u["vip"] else 1
                conn.execute("UPDATE users SET vip=? WHERE telegram_id=?", (new, uid))
                conn.commit()
            await update.message.reply_text("✅ VIP status updated.", reply_markup=keyboard()); return
        if text == "🚫 Ban":
            with db_connect() as conn:
                conn.execute("UPDATE users SET banned=1,status='banned' WHERE telegram_id=?", (uid,))
                conn.commit()
            await update.message.reply_text("✅ User banned.", reply_markup=keyboard()); return
        if text == "🗑 Delete":
            # Safe destructive behavior: require explicit confirmation.
            set_op("confirm_delete_user", {"user_id": uid})
            await update.message.reply_text("⚠️ Reply YES to permanently delete this user and all their bots.")
            return

    if await user_selected(update, text):
        return
    if await approval_selected(update, text):
        return
    if await admin_bot_selected(update, text):
        return
    if await handle_admin_input(update, text):
        return

    # Settings buttons
    if text == "📦 Max File Size":
        await settings_prompt(update, "max_file_size"); return
    if text == "💾 Default Storage":
        await settings_prompt(update, "default_storage"); return
    if text == "🤖 Max Bots/User":
        await settings_prompt(update, "max_bots"); return
    if text == "🔗 Contact Admin URL":
        await settings_prompt(update, "contact_url"); return
    if text == "📝 Welcome Message":
        await settings_prompt(update, "welcome"); return

    # VIP
    if text == "➕ Add VIP":
        await vip_add_prompt(update, True); return
    if text == "➖ Remove VIP":
        await vip_add_prompt(update, False); return
    if text == "📋 VIP List":
        await vip_list(update); return

    # Approval
    if text == "✅ Approve":
        await approve_selected(update); return
    if text == "❌ Reject":
        await reject_selected(update); return

    # Bot categories/actions
    if text == "🟢 Running":
        await bot_category(update, "running"); return
    if text == "⏹ Stopped":
        await bot_category(update, "stopped"); return
    if text == "▶️ Start":
        await admin_bot_control(update, "start"); return
    if text == "⏹ Stop":
        await admin_bot_control(update, "stop"); return
    if text == "🔄 Restart":
        await admin_bot_control(update, "restart"); return
    if text == "📜 Logs":
        await admin_bot_control(update, "logs"); return
    if text == "📁 Files":
        await admin_bot_control(update, "files"); return
    if text == "🗑 Delete":
        await admin_bot_control(update, "delete"); return

    # Confirmation to delete user
    if op and op[0] == "confirm_delete_user":
        if text.upper() != "YES":
            clear_op()
            await update.message.reply_text("Deletion cancelled.", reply_markup=keyboard())
            return
        uid = int(op[1]["user_id"])
        with db_connect() as conn:
            bots = conn.execute("SELECT internal_id,storage_used FROM bots WHERE owner_id=?", (uid,)).fetchall()
            total = sum(int(b["storage_used"]) for b in bots)
            conn.execute("DELETE FROM users WHERE telegram_id=?", (uid,))
            conn.commit()
        for b in bots:
            shutil.rmtree(HOSTED_DIR / b["internal_id"], ignore_errors=True)
            shutil.rmtree(UPLOAD_DIR / b["internal_id"], ignore_errors=True)
        clear_op()
        await update.message.reply_text("🗑 User and owned data deleted.", reply_markup=keyboard())
        log_event("INFO", "user_deleted", uid, details=f"storage={total}")
        return

    # Commands typed during VIP flow are better handled by dedicated command handlers.
    await update.message.reply_text("ℹ️ Use the admin buttons below.", reply_markup=keyboard())


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    LOGGER.error("Unhandled admin error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text("❌ Something went wrong.")
        except Exception:
            pass


async def post_init(application: Application):
    init_db()


def build_app():
    app = ApplicationBuilder().token(ADMIN_BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("addvip", lambda u, c: vip_command(u, c, True)))
    app.add_handler(CommandHandler("removevip", lambda u, c: vip_command(u, c, False)))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(error_handler)
    return app


def main():
    if ADMIN_BOT_TOKEN == "YOUR_ADMIN_BOT_TOKEN":
        raise SystemExit("Please set ADMIN_BOT_TOKEN in Admin.py before starting.")
    if ADMIN_ID <= 0:
        raise SystemExit("Please set a valid ADMIN_ID in Admin.py.")
    init_db()
    LOGGER.info("Starting admin bot")
    app = build_app()
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()
