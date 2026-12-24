import asyncio
import logging
import re
from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import BOT_TOKEN, CHANNEL_ID, DB_PATH, LOG_CHAT_ID, OWNER_ID, SUPPORT_USERNAME
from db import Database
from keyboards import (
    admin_panel_kb,
    channel_claim_kb,
    pending_reply_kb,
    sub_review_kb,
    submit_task_kb,
    support_inline_kb,
    task_claim_kb,
    user_approval_kb,
    user_main_kb,
    wd_review_kb,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

UPI_PATTERN = re.compile(r"^[a-zA-Z0-9.\-_]{2,256}@[a-zA-Z]{2,64}$")


def build_channel_alert(task_id: int, title: str, reward: float, expiry: int, counts: dict) -> str:
    mins, secs = divmod(expiry, 60)
    return (
        f"🚨 Task #{task_id} aa gaya hai! Jao jaldi karo.\n\n"
        f"{title} — Reward: ₹{reward:.2f} | Timer: {mins}m {secs}s\n"
        f"Pending: {counts['pending']} | In-Review: {counts['in_progress']} | Completed: {counts['completed']}"
    )


def build_bot_task_board(task_id: int, title: str, reward: float, expiry: int, counts: dict) -> str:
    mins, secs = divmod(expiry, 60)
    return (
        f"⚡ Claim Your Task #{task_id} ({title})\n\n"
        f"Pending: {counts['pending']} | In-Review: {counts['in_progress']} | Completed: {counts['completed']} | Expired: {counts['expired']}\n"
        f"Reward: ₹{reward:.2f} | Timer: {mins}m {secs}s\n"
        f"QR image abhi hidden hai — jo sabse pehle Claim dabayega, sirf usi ke DM mein QR khulega."
    )


async def send_audit(context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    targets = {str(OWNER_ID)}
    if LOG_CHAT_ID:
        targets.add(str(LOG_CHAT_ID))
    for chat_id in targets:
        try:
            await context.bot.send_message(chat_id=chat_id, text=text)
        except Exception as exc:
            logger.warning("Audit log failed for %s: %s", chat_id, exc)


async def notify_admins(context: ContextTypes.DEFAULT_TYPE, db: Database, text: str, reply_markup=None) -> None:
    for aid in await db.get_admin_ids():
        try:
            await context.bot.send_message(chat_id=aid, text=text, reply_markup=reply_markup)
        except Exception as exc:
            logger.warning("Admin notify failed for %s: %s", aid, exc)


async def render_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE, db: Database, user: dict) -> None:
    stats = await db.live_stats()
    reward = float(await db.get_setting("reward_per_task", "25.0"))
    status_txt = "🟢 ONLINE" if user["is_online"] else "🔴 OFFLINE"
    pub_txt = "🟢 ONLINE" if stats["publisher_online"] else "🔴 OFFLINE"
    text = (
        f"BALANCE: ₹{float(user['balance']):.2f}\n"
        f"STATUS: {status_txt}\n"
        f"——— LIVE SCREEN ———\n"
        f"WORKERS ONLINE: {stats['workers_online']}\n"
        f"PUBLISHER: {pub_txt}\n"
        f"TASKS AVAILABLE: {stats['tasks_available']}\n"
        f"REWARD / TASK: ₹{reward:.2f}"
    )
    is_admin = user["role"] in ("admin", "owner") or user["telegram_id"] == OWNER_ID
    await update.effective_message.reply_text(text, reply_markup=user_main_kb(bool(user["is_online"]), is_admin))


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    tg_user = update.effective_user
    user = await db.upsert_user(tg_user.id, tg_user.username, tg_user.full_name or "User")

    if context.args and context.args[0].startswith("claim_") and user["status"] == "approved":
        try:
            tid = int(context.args[0].split("_", 1)[1])
            await handle_claim_logic(update, context, db, user["telegram_id"], tid)
            return
        except ValueError:
            pass

    if user["status"] != "approved":
        await update.effective_message.reply_text(
            f"⏳ Your account is under approval.\n\nPlease wait until the admin approves you.\n📞 Contact admin: @{SUPPORT_USERNAME}",
            reply_markup=pending_reply_kb(),
        )
        await update.effective_message.reply_text("Support:", reply_markup=support_inline_kb(SUPPORT_USERNAME))
        await notify_admins(
            context,
            db,
            f"🆕 New user approval request:\nID: {tg_user.id}\nUsername: @{tg_user.username or 'none'}\nName: {tg_user.full_name}",
            reply_markup=user_approval_kb(tg_user.id),
        )
        return

    await render_dashboard(update, context, db, user)


async def handle_claim_logic(update: Update, context: ContextTypes.DEFAULT_TYPE, db: Database, uid: int, tid: int) -> None:
    outcome, task = await db.claim_task(tid, uid)
    if outcome == "not_found":
        msg = "Task nahi mila."
    elif outcome == "expired":
        msg = "⏳ This QR is expired"
    elif outcome == "claimed":
        await send_audit(context, f"🔵 Task #{tid} claimed by user {uid}")
        await context.bot.send_photo(
            chat_id=uid,
            photo=task["media_file_id"],
            caption=(
                f"✅ Task #{tid} ({task['title']}) sirf aapko mila hai!\n"
                f"💰 Reward: ₹{float(task['reward_amount']):.2f}\n"
                f"Complete karke neeche Submit for Approval dabayein."
            ),
            reply_markup=submit_task_kb(tid),
        )
        if update.callback_query:
            await update.callback_query.answer("✅ QR aapke DM mein bhej diya gaya hai!", show_alert=False)
        return
    else:
        msg = "⚠️ Kisi aur ne pehle hi Claim kar liya hai, ab ye QR locked/taken hai."

    if update.callback_query:
        await update.callback_query.answer(msg, show_alert=True)
    else:
        await update.effective_message.reply_text(msg)


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    tg_user = update.effective_user
    txt = (update.effective_message.text or "").strip()
    user = await db.upsert_user(tg_user.id, tg_user.username, tg_user.full_name or "User")

    if user["status"] != "approved":
        await update.effective_message.reply_text(
            f"⏳ Your account is under approval.\n📞 Contact admin: @{SUPPORT_USERNAME}",
            reply_markup=pending_reply_kb(),
        )
        return

    is_admin = user["role"] in ("admin", "owner") or tg_user.id == OWNER_ID
    pending_action = context.user_data.get("admin_action")

    if is_admin and pending_action:
        context.user_data.pop("admin_action", None)
        if pending_action == "reward":
            val = float(txt)
            await db.set_setting("reward_per_task", str(val), tg_user.id)
            await update.effective_message.reply_text(f"✅ Reward updated to ₹{val:.2f}")
            await send_audit(context, f"💲 Admin {tg_user.id} changed reward_per_task to ₹{val:.2f}")
            return
        if pending_action == "expiry":
            sec = int(txt)
            await db.set_setting("expiry_seconds", str(sec), tg_user.id)
            await update.effective_message.reply_text(f"✅ Expiry updated to {sec}s")
            await send_audit(context, f"⏱ Admin {tg_user.id} changed expiry_seconds to {sec}")
            return
        if pending_action == "minwd":
            val = float(txt)
            await db.set_setting("min_withdrawal", str(val), tg_user.id)
            await update.effective_message.reply_text(f"✅ Min withdrawal updated to ₹{val:.2f}")
            await send_audit(context, f"🏦 Admin {tg_user.id} changed min_withdrawal to ₹{val:.2f}")
            return
        if pending_action == "addadmin":
            res = await db.set_admin_by_target(txt, True, tg_user.id)
            await update.effective_message.reply_text(res)
            await send_audit(context, f"👑 Admin action by {tg_user.id}: {res}")
            return
        if pending_action == "remadmin":
            res = await db.set_admin_by_target(txt, False, tg_user.id)
            await update.effective_message.reply_text(res)
            await send_audit(context, f"🗑 Admin action by {tg_user.id}: {res}")
            return
        if pending_action in ("addbal", "subbal"):
            parts = txt.split()
            if len(parts) < 2:
                await update.effective_message.reply_text("Format: @username 25  ya  123456789 25")
                return
            target, amt = parts[0], abs(float(parts[1]))
            delta = amt if pending_action == "addbal" else -amt
            ok, msg = await db.adjust_balance(target, delta, "admin_manual", tg_user.id)
            await update.effective_message.reply_text(msg)
            if ok:
                await send_audit(context, f"💰 Balance by {tg_user.id}: {msg}")
            return
        if pending_action == "bcast":
            uids = await db.get_approved_user_ids()
            sent = 0
            for uid in uids:
                try:
                    await context.bot.send_message(chat_id=uid, text=f"📢 Announcement:\n\n{txt}")
                    sent += 1
                    await asyncio.sleep(0.05)
                except Exception:
                    pass
            await update.effective_message.reply_text(f"✅ Broadcast sent to {sent} users.")
            await send_audit(context, f"📢 Admin {tg_user.id} broadcasted to {sent} users.")
            return
        if pending_action == "upload_title":
            context.user_data["draft_title"] = txt
            context.user_data["admin_action"] = "upload_photo"
            await update.effective_message.reply_text("Ab QR image (photo) bhejein (channel aur bot board mein hide rahegi, sirf first claimer ko dikhegi):")
            return

    wd_step = context.user_data.get("wd_step")
    if wd_step == "amount":
        try:
            amt = float(txt)
        except ValueError:
            await update.effective_message.reply_text("Valid amount likhein (e.g. 50):")
            return
        min_w = float(await db.get_setting("min_withdrawal", "50.0"))
        if amt < min_w:
            await update.effective_message.reply_text(f"Minimum withdrawal ₹{min_w:.2f} hai. Dobara amount likhein:")
            return
        if amt > float(user["balance"]):
            await update.effective_message.reply_text(f"Balance sirf ₹{float(user['balance']):.2f} hai. Kam amount likhein:")
            return
        context.user_data["wd_amount"] = amt
        context.user_data["wd_step"] = "upi"
        await update.effective_message.reply_text("Ab apni UPI ID bhejein (e.g. name@okaxis ya number@ybl):")
        return

    if wd_step == "upi":
        upi_id = txt.lower()
        if not UPI_PATTERN.match(upi_id):
            await update.effective_message.reply_text("Sahi UPI ID likhein (e.g. name@upi, name@okicici, 9876543210@ybl):")
            return
        amt = float(context.user_data.pop("wd_amount", 0.0))
        context.user_data.pop("wd_step", None)
        ok, msg, wid = await db.request_withdrawal(tg_user.id, amt, upi_id)
        await update.effective_message.reply_text(msg)
        if ok and wid:
            await send_audit(context, f"🟠 Withdrawal #{wid} by {tg_user.id} (@{tg_user.username}) ₹{amt:.2f} | UPI: {upi_id}")
            await notify_admins(
                context,
                db,
                f"💸 Withdrawal Request #{wid}\nUser: {tg_user.id} (@{tg_user.username})\nAmount: ₹{amt:.2f}\nUPI ID: `{upi_id}`",
                reply_markup=wd_review_kb(wid),
            )
        return

    if txt in ("🔴 GO OFFLINE", "🟢 GO ONLINE"):
        await db.toggle_online(tg_user.id)
        user = await db.get_user(tg_user.id)
        await render_dashboard(update, context, db, user)
    elif txt == "🔄 REFRESH":
        await render_dashboard(update, context, db, user)
    elif txt == "Get QR":
        await update.effective_message.reply_text("📥 Get QR\n\nQR publicly nahi dikhta. Latest task board se Claim Task dabayein; first claimer ko DM mein QR milega.")
    elif txt == "Balance":
        reward = float(await db.get_setting("reward_per_task", "25.0"))
        min_w = float(await db.get_setting("min_withdrawal", "50.0"))
        await update.effective_message.reply_text(
            f"💰 Your Balance\n₹{float(user['balance']):.2f}\n\n🎟 Reward per approved work: ₹{reward:.2f}\n📌 Minimum withdrawal: ₹{min_w:.2f}"
        )
    elif txt in ("Withdrawal", "🟠 WITHDRAW"):
        min_w = float(await db.get_setting("min_withdrawal", "50.0"))
        if float(user["balance"]) < min_w:
            await update.effective_message.reply_text(f"Balance ₹{float(user['balance']):.2f} hai. Minimum withdrawal ₹{min_w:.2f} chahiye.")
        else:
            context.user_data["wd_step"] = "amount"
            await update.effective_message.reply_text(f"Enter withdrawal amount (min ₹{min_w:.2f}):")
    elif txt in ("History", "🟡 HISTORY"):
        h = await db.user_history(tg_user.id)
        recent = "\n".join(f"• {r[0]}: {float(r[1]):+.2f}" for r in h["recent"]) or "No activity found yet."
        await update.effective_message.reply_text(
            f"📊 MY HISTORY\n✅ Success: {h['approved']}\n❌ Failed: {h['rejected']}\n📈 Success Rate: {h['rate']}%\n"
            f"⏳ Expired: {h['expired']}\n⌛ Pending: {h['waiting']}\n\n📜 RECENT ACTIVITY\n{recent}"
        )
    elif txt in ("Support", "💬 ADMIN CONNECT"):
        await update.effective_message.reply_text("🚨 Support\n\nIf you need help, contact our support team:", reply_markup=support_inline_kb(SUPPORT_USERNAME))
    elif txt == "🟣 REFERRAL":
        bot_u = (await context.bot.get_me()).username
        await update.effective_message.reply_text(f"Your referral link:\nhttps://t.me/{bot_u}?start=ref_{tg_user.id}")
    elif txt == "📊 MY STATS":
        h = await db.user_history(tg_user.id)
        await update.effective_message.reply_text(f"Balance: ₹{float(user['balance']):.2f}\nApproved: {h['approved']}\nRejected: {h['rejected']}")
    elif txt == "📖 ABOUT TASK":
        reward = float(await db.get_setting("reward_per_task", "25.0"))
        exp = int(await db.get_setting("expiry_seconds", "270"))
        await update.effective_message.reply_text(f"First-come QR tasks. Reward: ₹{reward:.2f}, Expiry: {exp}s (~4-5 min).")
    elif txt == "🙋 REQUEST TASK":
        await notify_admins(context, db, f"🙋 User {tg_user.id} (@{tg_user.username}) requested a QR task.")
        await update.effective_message.reply_text("Admin ko task request bhej di gayi hai.")
    elif txt == "🔵 CLAIM TASK":
        counts = await db.task_board_counts()
        reward = float(await db.get_setting("reward_per_task", "25.0"))
        exp = int(await db.get_setting("expiry_seconds", "270"))
        await update.effective_message.reply_text(
            f"Pending: {counts['pending']} | In-Review: {counts['in_progress']} | Completed: {counts['completed']}\n"
            f"Reward: ₹{reward:.2f} | Timer: {exp}s\nChannel @{CHANNEL_ID.lstrip('@')} ya latest task card se Claim dabayein."
        )
    elif txt == "🛠 ADMIN PANEL" and is_admin:
        await update.effective_message.reply_text("🛠 Owner / Admin Panel", reply_markup=admin_panel_kb())


async def photo_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    tg_user = update.effective_user
    user = await db.get_user(tg_user.id)
    if not user or user["role"] not in ("admin", "owner"):
        return
    if context.user_data.get("admin_action") != "upload_photo":
        return

    context.user_data.pop("admin_action", None)
    title = context.user_data.pop("draft_title", "QR Task")
    photo_id = update.effective_message.photo[-1].file_id
    reward = float(await db.get_setting("reward_per_task", "25.0"))
    expiry = int(await db.get_setting("expiry_seconds", "270"))
    ch = await db.get_setting("channel_id", CHANNEL_ID)

    task = await db.create_task(title, photo_id, reward, expiry, tg_user.id)
    counts = await db.task_board_counts()
    bot_u = (await context.bot.get_me()).username
    channel_text = build_channel_alert(task["id"], title, reward, expiry, counts)
    bot_board_text = build_bot_task_board(task["id"], title, reward, expiry, counts)

    if ch:
        try:
            sent = await context.bot.send_message(
                chat_id=ch,
                text=channel_text,
                reply_markup=channel_claim_kb(bot_u, task["id"]),
            )
            await db.set_channel_message_id(task["id"], sent.message_id)
        except Exception as exc:
            logger.error("Channel post failed: %s", exc)
            await update.effective_message.reply_text(f"⚠️ Task #{task['id']} DB mein save hua, par channel post fail: {exc}")

    # Har approved user ke bot DM mein task card bhejo (QR image ke bina)
    uids = await db.get_approved_user_ids()
    delivered = 0
    for uid in uids:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=bot_board_text,
                reply_markup=task_claim_kb(task["id"]),
            )
            delivered += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass

    if tg_user.id not in uids:
        await update.effective_message.reply_text(
            f"✅ Task #{task['id']} upload ho gaya (QR hidden).\n\n{bot_board_text}",
            reply_markup=task_claim_kb(task["id"]),
        )
    await send_audit(context, f"📤 Task #{task['id']} uploaded by {tg_user.id} -> channel {ch}, bot DMs: {delivered}")


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    q = update.callback_query
    data = q.data or ""
    actor_id = q.from_user.id

    if data.startswith("claim:"):
        tid = int(data.split(":", 1)[1])
        user = await db.get_user(actor_id)
        if not user or user["status"] != "approved":
            await q.answer("Pehle admin se approve karwayein.", show_alert=True)
            return
        await handle_claim_logic(update, context, db, actor_id, tid)
        return

    if data.startswith("sub_task:"):
        tid = int(data.split(":", 1)[1])
        sid = await db.create_submission(tid, actor_id)
        if not sid:
            await q.answer("Submission possible nahi hai.", show_alert=True)
            return
        await q.answer("Submitted!")
        await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n⏳ Waiting for admin approval")
        await notify_admins(
            context,
            db,
            f"📥 Submission #{sid}\nTask: #{tid}\nUser: {actor_id} (@{q.from_user.username})",
            reply_markup=sub_review_kb(sid),
        )
        await send_audit(context, f"📥 Submission #{sid} for task #{tid} by {actor_id}")
        return

    user = await db.get_user(actor_id)
    if not user or user["role"] not in ("admin", "owner"):
        await q.answer("Admin only.", show_alert=True)
        return

    if data.startswith("u_app:") or data.startswith("u_rej:"):
        op, uid_s = data.split(":", 1)
        uid = int(uid_s)
        status = "approved" if op == "u_app" else "rejected"
        await db.set_user_status(uid, status, actor_id)
        await q.edit_message_text(f"User {uid} -> {status}")
        try:
            await context.bot.send_message(chat_id=uid, text=f"Account status: {status.upper()}. /start dabayein.")
        except Exception:
            pass
        await send_audit(context, f"👤 Admin {actor_id} marked user {uid} as {status}")
        return

    if data.startswith("s_app:") or data.startswith("s_rej:"):
        op, sid_s = data.split(":", 1)
        sid = int(sid_s)
        ok, msg, info = await db.review_submission(sid, op == "s_app", actor_id)
        await q.edit_message_text(msg)
        if ok and info:
            if op == "s_app":
                await context.bot.send_message(chat_id=info["user_id"], text=f"✅ Task #{info['task_id']} approved! +₹{info['credited']:.2f} credited.")
                await send_audit(context, f"✅ Sub #{sid} approved by {actor_id}: +₹{info['credited']:.2f} to {info['user_id']}")
            else:
                await context.bot.send_message(chat_id=info["user_id"], text=f"❌ Task #{info['task_id']} rejected.")
                await send_audit(context, f"❌ Sub #{sid} rejected by {actor_id}")
        return

    if data.startswith("w_paid:") or data.startswith("w_rej:"):
        op, wid_s = data.split(":", 1)
        wid = int(wid_s)
        ok, msg, info = await db.review_withdrawal(wid, op == "w_paid", actor_id)
        await q.edit_message_text(msg)
        if ok and info:
            upi_txt = info.get("upi_id") or "N/A"
            await context.bot.send_message(
                chat_id=info["user_id"],
                text=f"Withdrawal #{wid} (₹{float(info['amount']):.2f} -> {upi_txt}) status: {'PAID' if op == 'w_paid' else 'REJECTED & REFUNDED'}.",
            )
            await send_audit(context, f"💸 WD #{wid} processed by {actor_id}: {msg}")
        return

    if data.startswith("adm:"):
        action = data.split(":", 1)[1]
        await q.answer()
        if action == "pub":
            cur = await db.get_setting("publisher_online", "1")
            nxt = "0" if cur == "1" else "1"
            await db.set_setting("publisher_online", nxt, actor_id)
            await q.edit_message_text(f"Publisher status: {'ONLINE' if nxt == '1' else 'OFFLINE'}", reply_markup=admin_panel_kb())
            return
        prompts = {
            "upload": ("upload_title", "QR Task ka title likhein:"),
            "reward": ("reward", "Naya reward per QR likhein (e.g. 25 or 30):"),
            "expiry": ("expiry", "Naya expiry seconds mein likhein (e.g. 270):"),
            "minwd": ("minwd", "Naya minimum withdrawal likhein (e.g. 50):"),
            "addadmin": ("addadmin", "Admin banane ke liye @username ya numeric ID likhein:"),
            "remadmin": ("remadmin", "Admin hatane ke liye @username ya numeric ID likhein:"),
            "addbal": ("addbal", "Likhein: @username 25  (ya numeric ID + amount)"),
            "subbal": ("subbal", "Likhein: @username 25  (ya numeric ID + amount)"),
            "bcast": ("bcast", "Broadcast message likhein:"),
        }
        state, prompt = prompts[action]
        context.user_data["admin_action"] = state
        await q.message.reply_text(prompt)


async def expiry_watcher(context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.bot_data["db"]
    expired_tasks = await db.expire_due_tasks()
    ch = await db.get_setting("channel_id", CHANNEL_ID)
    counts = await db.task_board_counts()
    for t in expired_tasks:
        await send_audit(context, f"⏳ Task #{t['id']} expired.")
        if ch and t.get("channel_message_id"):
            try:
                await context.bot.edit_message_text(
                    chat_id=ch,
                    message_id=t["channel_message_id"],
                    text=(
                        f"⏳ Expired: Task #{t['id']} ({t['title']})\n"
                        f"Pending: {counts['pending']} | In-Review: {counts['in_progress']} | Completed: {counts['completed']}"
                    ),
                )
            except Exception:
                pass


async def post_init(app: Application) -> None:
    db: Database = app.bot_data["db"]
    await db.init()


def main() -> None:
    db = Database(DB_PATH, OWNER_ID, CHANNEL_ID or "@scangptwork", SUPPORT_USERNAME)
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.bot_data["db"] = db

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("admin", lambda u, c: u.effective_message.reply_text("🛠 Admin Panel", reply_markup=admin_panel_kb())))
    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_handler(MessageHandler(filters.PHOTO, photo_router))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))

    app.job_queue.run_repeating(expiry_watcher, interval=15, first=10)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
