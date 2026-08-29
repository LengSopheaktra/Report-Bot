"""
Telegram Video Report Bot
--------------------------
Auto-counts video submissions per person:
  - A video sent as a NEW message (not a reply)  -> counts as "Recorded"
  - A video sent as a REPLY to a raw video        -> counts as "Edited"

No video files are stored - only the event (who / when / recorded or edited)
is written to a local SQLite database. Admins manage the roster (who belongs
to which Team / Week) and can pull a live summary or export a formatted
Excel report at any time.
"""

import logging
import os
import sqlite3
from datetime import datetime

from dotenv import load_dotenv
from telegram import Update

load_dotenv()  # reads BOT_TOKEN / ADMIN_IDS / DB_PATH from .env automatically
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_IDS = {
    int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip().isdigit()
}
DB_PATH = os.environ.get("DB_PATH", "reports.db")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
log = logging.getLogger("video-bot")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS roster (
            chat_id     INTEGER NOT NULL,
            telegram_id INTEGER NOT NULL,
            name        TEXT NOT NULL,
            team        INTEGER NOT NULL,
            week        INTEGER,             -- NULL for editors (they span all weeks)
            round       INTEGER NOT NULL DEFAULT 1,
            role        TEXT NOT NULL DEFAULT 'recorder',  -- 'recorder' or 'editor'
            active      INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (chat_id, telegram_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS submissions (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id       INTEGER NOT NULL,
            kind              TEXT NOT NULL CHECK (kind IN ('recorded', 'edited')),
            chat_id           INTEGER NOT NULL,
            message_id        INTEGER NOT NULL,
            reply_to_message_id INTEGER,
            month             TEXT NOT NULL,   -- e.g. '2026-08'
            week              INTEGER,
            round             INTEGER,
            created_at        TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


def get_roster_entry(chat_id: int, telegram_id: int):
    conn = db()
    row = conn.execute(
        "SELECT * FROM roster WHERE chat_id = ? AND telegram_id = ? AND active = 1",
        (chat_id, telegram_id),
    ).fetchone()
    conn.close()
    return row


def find_submission_by_message(chat_id: int, message_id: int):
    conn = db()
    row = conn.execute(
        "SELECT * FROM submissions WHERE chat_id = ? AND message_id = ?",
        (chat_id, message_id),
    ).fetchone()
    conn.close()
    return row


def log_submission(telegram_id, kind, chat_id, message_id, reply_to_message_id, week, round_):
    conn = db()
    now = datetime.now()
    conn.execute(
        """
        INSERT INTO submissions
            (telegram_id, kind, chat_id, message_id, reply_to_message_id, month, week, round, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            telegram_id,
            kind,
            chat_id,
            message_id,
            reply_to_message_id,
            now.strftime("%Y-%m"),
            week,
            round_,
            now.isoformat(),
        ),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def is_editor(chat_id: int, user_id: int) -> bool:
    conn = db()
    row = conn.execute(
        "SELECT 1 FROM roster WHERE chat_id = ? AND telegram_id = ? AND role = 'editor' AND active = 1",
        (chat_id, user_id),
    ).fetchone()
    conn.close()
    return row is not None


def can_manage_round(chat_id: int, user_id: int) -> bool:
    return is_admin(user_id) or is_editor(chat_id, user_id)


def get_active_chat_ids():
    conn = db()
    rows = conn.execute("SELECT DISTINCT chat_id FROM roster WHERE active = 1").fetchall()
    conn.close()
    return [r["chat_id"] for r in rows]


def short_name(full_name: str) -> str:
    """Last whitespace-separated token of a name, for compact display."""
    parts = full_name.split()
    return parts[-1] if parts else full_name


def has_video(message) -> bool:
    if message is None:
        return False
    return bool(message.video or (message.document and (message.document.mime_type or "").startswith("video/")))


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Video report bot is running.\n"
        "Just post videos as normal - raw videos count as Recorded, "
        "and replying with the cut version counts as Edited.\n"
        "Admins: /register, /remove, /setround, /summary, /export, /myid"
    )


async def cmd_myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await update.message.reply_text(f"Your Telegram ID: {user.id}")


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Diagnostic: reply to someone's message with /debug to see exactly
    what the bot receives, so we can figure out why /register isn't
    detecting the reply (e.g. forum/topic groups behave differently)."""
    msg = update.message
    lines = [
        f"chat_id: {msg.chat_id}",
        f"chat type: {msg.chat.type}",
        f"is_topic_message: {getattr(msg, 'is_topic_message', None)}",
        f"message_thread_id: {getattr(msg, 'message_thread_id', None)}",
        f"has reply_to_message: {msg.reply_to_message is not None}",
    ]
    if msg.reply_to_message:
        rt = msg.reply_to_message
        lines.append(f"reply_to.from_user: {rt.from_user.full_name if rt.from_user else None}")
        lines.append(f"reply_to.from_user.id: {rt.from_user.id if rt.from_user else None}")
        lines.append(f"reply_to.message_id: {rt.message_id}")
        lines.append(f"reply_to.text: {rt.text!r}")
    await update.message.reply_text("\n".join(lines))


async def cmd_register(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin only. Usage (reply to the person's message):
    /register <Name> <Team> <Week> [Round]      -> recorder, tied to one Week
    /register <Name> <Team> editor [Round]      -> editor, spans all weeks
    """
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Admins only.")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to that person's message with:\n"
            "/register <Name> <Team> <Week> [Round]   (recorder)\n"
            "/register <Name> <Team> editor [Round]   (editor)"
        )
        return

    args = context.args
    if len(args) < 3:
        await update.message.reply_text(
            "Usage:\n/register <Name> <Team> <Week> [Round]\n/register <Name> <Team> editor [Round]"
        )
        return

    editor_positions = [i for i, tok in enumerate(args) if tok.lower() == "editor"]

    if editor_positions:
        idx = editor_positions[-1]
        if idx == 0 or not args[idx - 1].isdigit():
            await update.message.reply_text(
                "For an editor, put Team right before the word 'editor':\n"
                "/register <Name> <Team> editor [Round]"
            )
            return
        name = " ".join(args[:idx - 1])
        team = int(args[idx - 1])
        week = None
        role = "editor"
        trailing = args[idx + 1:]
        round_ = int(trailing[0]) if trailing and trailing[0].isdigit() else 1
    else:
        # Team and Week are always the last two OR last three tokens (if
        # Round is also given). Figure out how many trailing tokens are numbers.
        trailing_numeric = 0
        for tok in reversed(args):
            if tok.isdigit():
                trailing_numeric += 1
            else:
                break

        if trailing_numeric < 2:
            await update.message.reply_text(
                "Couldn't find Team and Week as numbers. Usage:\n"
                "/register <Name> <Team> <Week> [Round]\n/register <Name> <Team> editor [Round]"
            )
            return

        role = "recorder"
        if trailing_numeric >= 3:
            # Name Team Week Round
            name = " ".join(args[:-3])
            team = int(args[-3])
            week = int(args[-2])
            round_ = int(args[-1])
        else:
            # Name Team Week
            name = " ".join(args[:-2])
            team = int(args[-2])
            week = int(args[-1])
            round_ = 1

    if not name:
        await update.message.reply_text(
            "Missing name. Usage:\n/register <Name> <Team> <Week> [Round]\n/register <Name> <Team> editor [Round]"
        )
        return

    target = update.message.reply_to_message.from_user
    chat_id = update.effective_chat.id
    conn = db()
    conn.execute(
        """
        INSERT INTO roster (chat_id, telegram_id, name, team, week, round, role, active)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1)
        ON CONFLICT(chat_id, telegram_id) DO UPDATE SET
            name=excluded.name, team=excluded.team, week=excluded.week,
            round=excluded.round, role=excluded.role, active=1
        """,
        (chat_id, target.id, name, team, week, round_, role),
    )
    conn.commit()
    conn.close()

    if role == "editor":
        await update.message.reply_text("Done.")
    else:
        await update.message.reply_text("Done.")


async def cmd_remove(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin only. Reply to the person's message with /remove to deactivate them."""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Admins only.")
        return

    if not update.message.reply_to_message:
        await update.message.reply_text("Reply to that person's message with: /remove")
        return

    target = update.message.reply_to_message.from_user
    chat_id = update.effective_chat.id

    conn = db()
    cur = conn.execute(
        "UPDATE roster SET active = 0 WHERE chat_id = ? AND telegram_id = ?",
        (chat_id, target.id),
    )
    conn.commit()
    changed = cur.rowcount
    conn.close()

    if changed:
        await update.message.reply_text(f"Removed {target.full_name} from this group's roster.")
    else:
        await update.message.reply_text(f"{target.full_name} wasn't registered in this group.")


async def cmd_setround(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins, or anyone registered as 'editor' in this group, can change the
    current Round for a Team. Usage: /setround <Team> <NewRound>
    """
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id

    if not can_manage_round(chat_id, user_id):
        await update.message.reply_text("Only admins or editors can change the round.")
        return

    args = context.args
    if len(args) != 2 or not all(a.isdigit() for a in args):
        await update.message.reply_text("Usage: /setround <Team> <NewRound>")
        return

    team, new_round = int(args[0]), int(args[1])

    conn = db()
    cur = conn.execute(
        "UPDATE roster SET round = ? WHERE chat_id = ? AND team = ? AND active = 1",
        (new_round, chat_id, team),
    )
    conn.commit()
    changed = cur.rowcount
    conn.close()

    await update.message.reply_text(f"Team {team} is now Round {new_round}. ({changed} people updated)")


def build_summary_text(chat_id: int):
    """Returns the summary text for a chat, or None if nobody is registered there."""
    conn = db()
    rows = conn.execute(
        """
        SELECT r.name, r.team, r.week, r.round, r.role,
               SUM(CASE WHEN s.kind='recorded' THEN 1 ELSE 0 END) AS recorded,
               SUM(CASE WHEN s.kind='edited'   THEN 1 ELSE 0 END) AS edited
        FROM roster r
        LEFT JOIN submissions s ON s.telegram_id = r.telegram_id
            AND s.chat_id = r.chat_id
            AND s.month = strftime('%Y-%m','now')
        WHERE r.active = 1 AND r.chat_id = ?
        GROUP BY r.telegram_id
        ORDER BY r.team, r.round, r.role, r.week, r.name
        """,
        (chat_id,),
    ).fetchall()
    conn.close()

    if not rows:
        return None

    lines = [f"Summary for {datetime.now().strftime('%B %Y')}:"]
    current_key = None
    for row in rows:
        if row["role"] == "editor":
            continue  # editors' work is already credited to the raw video sender
        key = (row["team"], row["round"])
        if key != current_key:
            current_key = key
            lines.append(f"\nGroup {row['team']} Round {row['round']}")
        name = short_name(row["name"])
        lines.append(
            f" W{row['week']} : {name}: Rec {row['recorded']}, Edit {row['edited']}"
        )
    return "\n".join(lines)


async def cmd_summary(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    text = build_summary_text(chat_id)
    if text is None:
        await update.message.reply_text("No roster entries yet. Use /register first.")
        return
    await update.message.reply_text(text)


async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("Admins only.")
        return

    chat_id = update.effective_chat.id
    month = context.args[0] if context.args else datetime.now().strftime("%Y-%m")
    sent = await send_export(context.bot, chat_id, month)
    if not sent:
        await update.message.reply_text(f"No data found for {month}.")


async def send_export(bot, chat_id: int, month: str):
    """Generates and sends the Excel export for one chat/month.
    Used by both /export and the Saturday auto-export job."""
    from export_excel import export_month

    path = export_month(DB_PATH, month, chat_id)
    if path is None:
        return False

    month_label = datetime.strptime(month, "%Y-%m").strftime("%B %Y")
    pretty_name = f"Report {month_label}.xlsx"

    with open(path, "rb") as f:
        await bot.send_document(chat_id=chat_id, document=f, filename=pretty_name)
    return True


# ---------------------------------------------------------------------------
# Video auto-detection
# ---------------------------------------------------------------------------

async def on_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user

    if not has_video(message):
        return

    chat_id = message.chat_id
    entry = get_roster_entry(chat_id, user.id)
    if entry is None:
        # Unregistered sender - ignore silently (or notify admins if you prefer)
        log.info("Video from unregistered user %s (%s) in chat %s", user.id, user.full_name, chat_id)
        return

    message_id = message.message_id

    if message.reply_to_message and has_video(message.reply_to_message):
        # This is an EDITED submission - find who the original raw video belongs to
        original = find_submission_by_message(chat_id, message.reply_to_message.message_id)
        owner_id = original["telegram_id"] if original else user.id
        owner_entry = get_roster_entry(chat_id, owner_id) or entry
        log_submission(
            telegram_id=owner_id,
            kind="edited",
            chat_id=chat_id,
            message_id=message_id,
            reply_to_message_id=message.reply_to_message.message_id,
            week=owner_entry["week"],
            round_=owner_entry["round"],
        )
        log.info("Edited video logged for telegram_id=%s (editor=%s)", owner_id, user.id)
    else:
        # New raw video - RECORDED
        log_submission(
            telegram_id=user.id,
            kind="recorded",
            chat_id=chat_id,
            message_id=message_id,
            reply_to_message_id=None,
            week=entry["week"],
            round_=entry["round"],
        )
        log.info("Recorded video logged for telegram_id=%s", user.id)

        conn = db()
        count = conn.execute(
            """
            SELECT COUNT(*) AS c FROM submissions
            WHERE telegram_id = ? AND chat_id = ? AND kind = 'recorded'
                AND month = strftime('%Y-%m','now')
            """,
            (user.id, chat_id),
        ).fetchone()["c"]
        conn.close()

        if count == 16:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"congratulations🎉 {entry['name']} បានថត 16 Video 💗",
            )


async def weekly_summary_job(context: ContextTypes.DEFAULT_TYPE):
    for chat_id in get_active_chat_ids():
        text = build_summary_text(chat_id)
        if text:
            try:
                await context.bot.send_message(chat_id=chat_id, text=text)
            except Exception:
                log.exception("Failed to send weekly summary to chat %s", chat_id)


async def weekly_export_job(context: ContextTypes.DEFAULT_TYPE):
    month = datetime.now().strftime("%Y-%m")
    for chat_id in get_active_chat_ids():
        try:
            await send_export(context.bot, chat_id, month)
        except Exception:
            log.exception("Failed to send weekly export to chat %s", chat_id)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    if not BOT_TOKEN:
        raise SystemExit("Set BOT_TOKEN environment variable (see .env.example)")

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("myid", cmd_myid))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("register", cmd_register))
    app.add_handler(CommandHandler("remove", cmd_remove))
    app.add_handler(CommandHandler("setround", cmd_setround))
    app.add_handler(CommandHandler("summary", cmd_summary))
    app.add_handler(CommandHandler("export", cmd_export))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, on_video))

    # Scheduled jobs (Cambodia time, Asia/Phnom_Penh = UTC+7)
    from zoneinfo import ZoneInfo
    import datetime as dt

    tz = ZoneInfo("Asia/Phnom_Penh")
    app.job_queue.run_daily(
        weekly_summary_job, time=dt.time(hour=11, minute=0, tzinfo=tz), days=(0,)  # Monday
    )
    app.job_queue.run_daily(
        weekly_export_job, time=dt.time(hour=16, minute=0, tzinfo=tz), days=(5,)  # Saturday
    )

    log.info("Bot starting (polling)...")

    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
        log.error("Error handling update: %s", context.error, exc_info=context.error)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text(
                    f"Something went wrong: {context.error}"
                )
            except Exception:
                pass

    app.add_error_handler(on_error)

    import asyncio

    async def _run():
        async with app:
            await app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
            await app.start()
            try:
                # keep running until interrupted (Ctrl+C)
                await asyncio.Event().wait()
            finally:
                await app.updater.stop()
                await app.stop()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
