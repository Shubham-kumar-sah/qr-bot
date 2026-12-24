from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup


def pending_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [["Get QR", "Balance", "Withdrawal"], ["History", "Support"]],
        resize_keyboard=True,
    )


def user_main_kb(is_online: bool, is_admin: bool) -> ReplyKeyboardMarkup:
    toggle = "🔴 GO OFFLINE" if is_online else "🟢 GO ONLINE"
    rows = [
        [toggle, "🔄 REFRESH"],
        ["🔵 CLAIM TASK"],
        ["🙋 REQUEST TASK"],
        ["🟣 REFERRAL", "🟠 WITHDRAW"],
        ["🟡 HISTORY", "💬 ADMIN CONNECT"],
        ["📊 MY STATS"],
        ["📖 ABOUT TASK"],
        ["Get QR", "Balance", "Support"],
    ]
    if is_admin:
        rows.append(["🛠 ADMIN PANEL"])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def support_inline_kb(support_username: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🚨 Contact Support", url=f"https://t.me/{support_username}")]]
    )


def user_approval_kb(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("✅ Approve", callback_data=f"u_app:{user_id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"u_rej:{user_id}"),
        ]]
    )


def task_claim_kb(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔵 CLAIM", callback_data=f"claim:{task_id}")]]
    )


def channel_claim_kb(bot_username: str, task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Claim Task", url=f"https://t.me/{bot_username}?start=claim_{task_id}")]]
    )


def submit_task_kb(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ Submit for Approval", callback_data=f"sub_task:{task_id}")]]
    )


def sub_review_kb(sub_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("✅ Approve", callback_data=f"s_app:{sub_id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"s_rej:{sub_id}"),
        ]]
    )


def wd_review_kb(wd_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("💸 Mark Paid", callback_data=f"w_paid:{wd_id}"),
            InlineKeyboardButton("❌ Reject & Refund", callback_data=f"w_rej:{wd_id}"),
        ]]
    )


def admin_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📤 Upload QR", callback_data="adm:upload"), InlineKeyboardButton("💲 Edit Reward", callback_data="adm:reward")],
            [InlineKeyboardButton("⏱ Edit Expiry", callback_data="adm:expiry"), InlineKeyboardButton("🏦 Edit Min WD", callback_data="adm:minwd")],
            [InlineKeyboardButton("👑 Add Admin", callback_data="adm:addadmin"), InlineKeyboardButton("🗑 Remove Admin", callback_data="adm:remadmin")],
            [InlineKeyboardButton("➕ Add Balance", callback_data="adm:addbal"), InlineKeyboardButton("➖ Deduct Balance", callback_data="adm:subbal")],
            [InlineKeyboardButton("📢 Broadcast", callback_data="adm:bcast"), InlineKeyboardButton("🟢/🔴 Publisher", callback_data="adm:pub")],
        ]
    )
