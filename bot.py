import logging
import os
import tempfile
from nudenet import NudeDetector
from datetime import datetime, timedelta
from telegram import (
    Update,
    BotCommand,
    LabeledPrice,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    PreCheckoutQueryHandler,
    ContextTypes,
    filters,
)
import config
import database as db

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# In-memory FSM state per user: user_id -> {"state": str, ...}
STATE: dict[int, dict] = {}
nude_detector = NudeDetector()
NSFW_LABELS = {
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "ANUS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "BUTTOCKS_EXPOSED",
}
NSFW_THRESHOLD = 0.60


def check_nsfw_file(path: str) -> bool:
    detections = nude_detector.detect(path)
    return any(
        d.get("class") in NSFW_LABELS and d.get("score", 0.0) >= NSFW_THRESHOLD
        for d in detections
    )



def default_avatar_path(gender: str | None) -> str:
    return "default_female.png" if gender == "F" else "default_male.png"


def gender_emoji(g: str | None) -> str:
    if g == "M":
        return "👨 Male"
    if g == "F":
        return "👩 Female"
    return "❓ Not set"


def grant_vip_minutes(tg_id: int, minutes: int = 45):
    u = db.get_user(tg_id)
    now = datetime.utcnow()
    base = now
    if u and u["vip_until"]:
        try:
            existing = datetime.fromisoformat(u["vip_until"])
            if existing > now:
                base = existing
        except Exception:
            pass
    new_until = (base + timedelta(minutes=minutes)).isoformat()
    db.update_field(tg_id, "vip_until", new_until)


MAIN_KB = ReplyKeyboardMarkup(
    [
        ["💬 New Anonymous Chat!"],
        ["🔍 Browse People", "📍 Nearby People"],
    ],
    resize_keyboard=True,
)

BACK_KB = ReplyKeyboardMarkup([["🔙 Back"]], resize_keyboard=True)


def in_chat_kb(secure_on: bool = False) -> ReplyKeyboardMarkup:
    sec = "🔒 Secure Chat 🔒" if secure_on else "🔐 Secure Chat 🔐"
    return ReplyKeyboardMarkup(
        [
            [sec, "◻👤 Contact Profile"],
            ["End Chat", "🗑 Delete Messages"],
        ],
        resize_keyboard=True,
    )


def age_kb() -> ReplyKeyboardMarkup:
    ages = [str(a) for a in range(13, 97)]
    rows = [ages[i:i + 6] for i in range(0, len(ages), 6)]
    rows.append(["🔙 Back"])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def gender_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("I'm 🙎‍♀️ Girl", callback_data="gender_F"),
            InlineKeyboardButton("I'm 🙎‍♂️ Guy", callback_data="gender_M"),
        ]
    ])


def match_menu_inline() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎲 Random (Free)", callback_data="match_ANY")],
        [
            InlineKeyboardButton("Chat With Guy (2💰)", callback_data="match_M"),
            InlineKeyboardButton("Chat With Girl (2💰)", callback_data="match_F"),
        ],
    ])


def status_text(user_row) -> str:
    if user_row["in_chat_with"]:
        return "Online (In chat🗣)"
    return "Online (🗣)" if user_row["is_online"] else "Right now"


def format_location_line(u, viewer=None) -> str:
    loc = "Not set by you"
    if u["country"] and u["city"]:
        loc = f"{u['country']}, ({u['city']})"
    elif u["city"]:
        loc = u["city"]
    if viewer and u["lat"] is not None and u["lon"] is not None and viewer["lat"] is not None and viewer["lon"] is not None:
        dist = db.haversine_km(viewer["lat"], viewer["lon"], u["lat"], u["lon"])
        return f"{loc} · ~{dist:.1f} km"
    return loc


def check_and_award_profile_complete(tg_id: int) -> bool:
    u = db.get_user(tg_id)
    if not u:
        return False
    if u["photo_file_id"] and (u["city"] or u["lat"] is not None):
        if not u["profile_complete"]:
            db.update_field(tg_id, "profile_complete", 1)
        if not u["profile_bonus_paid"]:
            db.update_field(tg_id, "profile_bonus_paid", 1)
            db.adjust_coins(tg_id, config.BONUS_COMPLETE_PROFILE, "profile_complete")
            # Pay inviter's second +5 bonus if applicable
            if u["invited_by"] and not u["invite_bonus_complete_paid"]:
                db.update_field(tg_id, "invite_bonus_complete_paid", 1)
                db.adjust_coins(u["invited_by"], config.BONUS_INVITE_COMPLETE, "referral_complete", str(tg_id))
            return True
    return False


async def post_init(app: Application):
    commands = [
        BotCommand("start", "🏠 Open main menu"),
        BotCommand("profile", "👤 View your profile"),
        BotCommand("newchat", "💬 Start new chat"),
        BotCommand("help", "❓ How it works"),
        BotCommand("link", "🔗 Invite & earn coins"),
        BotCommand("credit", "💰 Check your coins or buy more"),
        BotCommand("link_anon", "👀 Get your anonymous Chat link"),
        BotCommand("vip", "🔥 Upgrade to VIP"),
    ]
    await app.bot.set_my_commands(commands)
    try:
        desc = (
            f"{config.BOT_NAME} — One-to-one anonymous chat bot with instant matching, "
            f"no phone number shared, report & skip system.\n"
            f"By clicking /start, you confirm your acceptance of the License Agreement: {config.LICENSE_URL}"
        )
        await app.bot.set_my_description(desc)
    except Exception:
        pass



def is_admin(tg_id: int) -> bool:
    return tg_id in getattr(config, "ADMIN_IDS", set())


def update_like_button_markup(reply_markup, target_id: int, new_count: int):
    if not reply_markup or not getattr(reply_markup, "inline_keyboard", None):
        return InlineKeyboardMarkup([[InlineKeyboardButton(f"❤️ {new_count}", callback_data=f"ulike_{target_id}")]])
    new_rows = []
    for row in reply_markup.inline_keyboard:
        new_row = []
        for btn in row:
            if btn.callback_data == f"ulike_{target_id}":
                new_row.append(InlineKeyboardButton(f"❤️ {new_count}", callback_data=btn.callback_data))
            else:
                new_row.append(btn)
        new_rows.append(new_row)
    return InlineKeyboardMarkup(new_rows)


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("🚫 You are not authorized to use admin commands.")
        return
    with db.get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM users WHERE deleted = 0").fetchone()["c"]
        online = conn.execute("SELECT COUNT(*) c FROM users WHERE is_online = 1 AND deleted = 0").fetchone()["c"]
        in_chat = conn.execute("SELECT COUNT(*) c FROM users WHERE in_chat_with IS NOT NULL AND deleted = 0").fetchone()["c"]
        banned = conn.execute("SELECT COUNT(*) c FROM users WHERE banned = 1 AND deleted = 0").fetchone()["c"]
        reports = conn.execute("SELECT COUNT(*) c FROM reports WHERE status = 'open'").fetchone()["c"]
    await update.message.reply_text(
        f"🛠️ *Admin Panel*\n"
        f"• Total users: *{total}*\n"
        f"• Online: *{online}* | In chat: *{in_chat}*\n"
        f"• Banned: *{banned}* | Open reports: *{reports}*\n\n"
        f"*Commands:*\n"
        f"• `/stats` — Live stats\n"
        f"• `/ban <tg_id>` — Ban a user\n"
        f"• `/unban <tg_id>` — Unban a user\n"
        f"• `/addcoins <tg_id> <amount>` — Credit coins\n"
        f"• `/broadcast <message>` — Message all users",
        parse_mode="Markdown",
    )


async def cmd_ban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /ban <tg_id>")
        return
    tid = int(context.args[0])
    db.update_field(tid, "banned", 1)
    db.update_field(tid, "in_chat_with", None)
    await update.message.reply_text(f"🚫 User `{tid}` has been banned.", parse_mode="Markdown")


async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /unban <tg_id>")
        return
    tid = int(context.args[0])
    db.update_field(tid, "banned", 0)
    await update.message.reply_text(f"✅ User `{tid}` has been unbanned.", parse_mode="Markdown")


async def cmd_addcoins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) < 2 or not context.args[0].isdigit() or not context.args[1].lstrip("-").isdigit():
        await update.message.reply_text("Usage: /addcoins <tg_id> <amount>")
        return
    tid, amt = int(context.args[0]), int(context.args[1])
    ok, bal = db.adjust_coins(tid, amt, "admin_adjust", str(update.effective_user.id))
    if ok:
        await update.message.reply_text(f"💰 Updated user `{tid}` by `{amt}` coins. New balance: *{bal}*", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ Could not update balance (user not found or negative balance).")


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("Usage: /broadcast <message>")
        return
    msg_text = " ".join(context.args)
    with db.get_conn() as conn:
        ids = [r["tg_id"] for r in conn.execute("SELECT tg_id FROM users WHERE deleted = 0 AND banned = 0").fetchall()]
    sent = 0
    for uid in ids:
        try:
            await context.bot.send_message(uid, f"📢 *Announcement:*\n{msg_text}", parse_mode="Markdown")
            sent += 1
        except Exception:
            pass
    await update.message.reply_text(f"✅ Broadcast sent to *{sent}* user(s).", parse_mode="Markdown")


# ---------- /start & ONBOARDING ----------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg_id = update.effective_user.id
    username = update.effective_user.username
    arg = context.args[0] if context.args else ""

    # Anonymous secret link inbound (?start=sc-<code>)
    if arg.startswith("sc-"):
        code = arg[3:]
        owner = db.get_user_by_secret(code)
        if owner:
            STATE[tg_id] = {"state": "anon_send", "target_id": owner["tg_id"]}
            await update.message.reply_text(
                f"👀 Send your anonymous message to *{owner['name'] or 'this user'}*.\n"
                "Your identity will stay completely hidden!",
                parse_mode="Markdown",
                reply_markup=BACK_KB,
            )
            return

    invited_by = None
    if arg.startswith("inv_"):
        inv_code = arg[4:]
        inviter = db.get_user_by_code(inv_code)
        if inviter and inviter["tg_id"] != tg_id:
            invited_by = inviter["tg_id"]

    existing = db.get_user(tg_id)
    if not existing:
        db.create_user(tg_id, username, invited_by=invited_by)
        if invited_by:
            inv = db.get_user(invited_by)
            db.update_field(invited_by, "invite_count", (inv["invite_count"] or 0) + 1)
            db.adjust_coins(invited_by, config.BONUS_INVITE_JOIN, "referral_join", str(tg_id))
            grant_vip_minutes(invited_by, 45)
            try:
                await context.bot.send_message(
                    invited_by,
                    "🎉 *A friend joined via your invite link!*\n"
                    f"You earned *+{config.BONUS_INVITE_JOIN} Coins* and *45 minutes of FREE VIP*! 👑",
                    parse_mode="Markdown",
                )
            except Exception:
                pass
        STATE[tg_id] = {"state": "reg_gender"}
        await update.message.reply_text(
            "Step 1 of 3 — ❓ Please select your gender 👇",
            reply_markup=gender_inline(),
        )
        return

    db.touch_active(tg_id, username)
    STATE.pop(tg_id, None)
    await update.message.reply_text(
        f"Welcome to SoulSync! 💖\nChoose from the menu below /newchat",
        reply_markup=MAIN_KB,
    )


async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = db.get_user(update.effective_user.id)
    if u:
        await update.message.reply_text(f"🆔 Your ID in the bot: /user_{u['user_code']}")


# ---------- OWN PROFILE ----------
def own_profile_kb(u) -> InlineKeyboardMarkup:
    like_label = "Like (Active✅)" if u["like_active"] else "Like (Inactive❌)"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("View Likers♥️", callback_data="own_likers"),
         InlineKeyboardButton(like_label, callback_data="own_toggle_like")],
        [InlineKeyboardButton("🙎‍♂️🙍‍♀️ Contact List", callback_data="own_contacts"),
         InlineKeyboardButton("🚫 Blocked Users", callback_data="own_blocks")],
        [InlineKeyboardButton("⚙️ Advanced Settings⚙️", callback_data="own_adv")],
        [InlineKeyboardButton("📝 Edit Profile Information", callback_data="own_edit")],
    ])


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = db.get_user(update.effective_user.id)
    if not u:
        await cmd_start(update, context)
        return
    badge = " 👑VIP" if db.is_vip(u) else ""
    text = (
        f"Name: {u['name'] or '—'}{badge}\n"
        f"Gender: {gender_emoji(u['gender'])}\n"
        f"Age: {u['age'] or '—'}\n"
        f"City: {format_location_line(u)}\n"
        f"Number of likes: {u['likes_count']}\n"
        f"Currently 👀 {status_text(u)}\n"
        f"🆔 /user_{u['user_code']}"
    )
    if u["photo_file_id"]:
        await update.message.reply_photo(u["photo_file_id"], caption=text, reply_markup=own_profile_kb(u))
    else:
        with open(default_avatar_path(u["gender"]), "rb") as ph:
            await update.message.reply_photo(ph, caption=text, reply_markup=own_profile_kb(u))


# ---------- OTHER USER PROFILE (/user_<code>) ----------
async def open_user_profile(update_or_q, context: ContextTypes.DEFAULT_TYPE, viewer_id: int, target):
    viewer = db.get_user(viewer_id)
    badge = " 👑VIP" if db.is_vip(target) else ""
    text = (
        f"Name: {target['name'] or '—'}{badge}\n"
        f"Gender: {gender_emoji(target['gender'])}\n"
        f"Age: {target['age'] or '—'}\n"
        f"City: {format_location_line(target, viewer)}\n"
        f"Status: {status_text(target)}\n"
        f"🆔 /user_{target['user_code']}"
    )
    btns = [
        [InlineKeyboardButton(f"❤️ {target['likes_count']}", callback_data=f"ulike_{target['tg_id']}")],
        [InlineKeyboardButton("✉️ Direct Message", callback_data=f"udm_{target['tg_id']}"),
         InlineKeyboardButton("📨 Chat Request", callback_data=f"ureq_{target['tg_id']}")],
        [InlineKeyboardButton("🔒 Block User", callback_data=f"ublock_{target['tg_id']}"),
         InlineKeyboardButton("🚫 Report User", callback_data=f"urep_{target['tg_id']}")],
        [InlineKeyboardButton("➕ Add to Contacts", callback_data=f"uadd_{target['tg_id']}")],
    ]
    if target["in_chat_with"]:
        btns.append([InlineKeyboardButton("🔔Notify me when chat ends", callback_data=f"uwch_{target['tg_id']}")])
    else:
        btns.append([InlineKeyboardButton("🔔Notify me when online", callback_data=f"uwon_{target['tg_id']}")])

    chat_id = viewer_id
    if target["photo_file_id"]:
        await context.bot.send_photo(chat_id, target["photo_file_id"], caption=text, reply_markup=InlineKeyboardMarkup(btns))
    else:
        with open(default_avatar_path(target["gender"]), "rb") as ph:
            await context.bot.send_photo(chat_id, ph, caption=text, reply_markup=InlineKeyboardMarkup(btns))

    # Profile View Alarm
    if target["tg_id"] != viewer_id and target["view_alarm"]:
        g_word = "🙋‍♀️ A Girl" if viewer and viewer["gender"] == "F" else "🙋‍♂️ A Guy"
        try:
            await context.bot.send_message(
                target["tg_id"],
                f"{g_word} just viewed your {config.BOT_NAME} profile 👀🔥",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔥 View Profile", callback_data=f"open_{viewer['user_code']}")]]),
            )
        except Exception:
            pass


# ---------- NEW CHAT / MATCHMAKING ----------
async def cmd_newchat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Choose who you want to chat with 👇", reply_markup=match_menu_inline())


async def cmd_toggle_same_age(update: Update, context: ContextTypes.DEFAULT_TYPE, enable: bool):
    tg_id = update.effective_user.id
    db.update_field(tg_id, "same_age_search", 1 if enable else 0)
    if enable:
        await update.message.reply_text(
            "✅ Same-age search has been enabled for you. - To disable, press /off.\n"
            "With same-age search capability, only people close to your age will be searched."
        )
    else:
        await update.message.reply_text("📴 Same-age search has been disabled. - To enable, press /on.")


# ---------- COINS, VIP, LINK, LINK_ANON, DELETE ACCOUNT ----------
async def cmd_credit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = db.get_user(update.effective_user.id)
    if not u:
        return
    btns = [[InlineKeyboardButton("🚸 Refer Friends (Free Coin)", callback_data="go_link")]]
    for payload, label, coins, stars, _ in config.STAR_PACKS:
        btns.append([InlineKeyboardButton(label, callback_data=f"buy_{payload}")])
    await update.message.reply_text(
        f"💰Your current Coins: {u['coins']}\n━━━━━━\n"
        "❓ How can I get Coin?\n"
        f"1️⃣ Invite friends (Free) — share your link (/link) and earn {config.BONUS_INVITE_JOIN}+{config.BONUS_INVITE_COMPLETE} Coins.\n"
        "2️⃣ Buy Coin — choose one of the plans below 👇",
        reply_markup=InlineKeyboardMarkup(btns),
    )


async def cmd_vip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔥 Upgrade to the VIP plan and instantly get 6,200 Coins!\n"
        "Unlock premium features for the next 6 months:\n"
        "🚀 Priority Matching · 🏅 VIP Badge · 💬 Public DMs (10) · 📢 Public Chat Requests (10)\n\n"
        "🎁 *Free Option:* Refer *1 friend* using `/link` and get *45 minutes of VIP FREE*! 👑",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("👑 6200 Coins VIP → ⭐️740", callback_data="buy_vip_6200")],
            [InlineKeyboardButton("🔗 Refer 1 Friend (45 min FREE VIP)", callback_data="go_link")],
        ]),
    )


async def cmd_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = db.get_user(update.effective_user.id)
    if not u:
        return
    bot_user = (await context.bot.get_me()).username
    link = f"https://t.me/{bot_user}?start=inv_{u['user_code']}"
    await update.message.reply_text(
        f"⚡️ Your invite link has been created successfully 👆\n"
        f"Link: {link}\n"
        f"🎁 Earn {config.BONUS_INVITE_JOIN}+{config.BONUS_INVITE_COMPLETE} Coins per referral!\n"
        f"👈 You've invited {u['invite_count'] or 0} people so far."
    )


async def cmd_link_anon(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = db.get_user(update.effective_user.id)
    if not u:
        return
    bot_user = (await context.bot.get_me()).username
    link = f"https://t.me/{bot_user}?start=sc-{u['secret_code']}"
    await update.message.reply_text(
        f"Hello, I'm {u['name'] or 'SoulSync user'} ✋\n"
        "Tap the link below and feel free to write anything anonymously!\n"
        f"👇👇\n{link}\n\n"
        "Do you have Instagram? Click 👈🏻 /Instagram!"
    )


async def cmd_instagram(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = db.get_user(update.effective_user.id)
    if not u:
        return
    bot_user = (await context.bot.get_me()).username
    link = f"https://t.me/{bot_user}?start=sc-{u['secret_code']}"
    await update.message.reply_text(
        f"Paste this anonymous link into your Instagram bio/profile link field:\n{link}"
    )


async def cmd_deleted_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"If you want to completely leave {config.BOT_NAME} and delete all saved info:\n"
        f"By paying {config.DELETE_ACCOUNT_STARS} Stars🌟, your account will be permanently wiped.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"Pay ⭐{config.DELETE_ACCOUNT_STARS}", callback_data="buy_delete_acct")]]),
    )


# ---------- HELP SYSTEM ----------
HELP_TOPICS = {
    "help_chat": "Random Match (free), Nearby Match (free), Find a Guy (2 coins), Find a Girl (2 coins). Your Telegram name, phone, and exact GPS are never shared.",
    "help_coin": "Spend: DM (1), Chat Request (2 on accept), Guy/Girl search (2), Watch (1). Earn: +5 complete profile, +5+5 referral, +5 valid report.",
    "help_gps": "Use Nearby People → Share GPS to find users sorted by distance. Only approximate distance is shown, never exact coordinates.",
    "help_profile": "View your profile via /profile, your partner via Contact Profile, or anyone via /user_<code>.",
    "help_pchat": "Open a user's profile and tap Chat Request. Recipient has 2 minutes to accept. 2 coins deducted only on accept.",
    "help_direct": "Open a user's profile and tap Direct Message (1 coin, max 200 chars). Delivered even if they are in a chat.",
    "help_onw": "On an offline user's profile, tap Notify me when online (1 coin, one-time, 10-day expiry).",
    "help_chw": "On a chatting user's profile, tap Notify me when chat ends (1 coin, one-time, 10-day expiry).",
    "help_contacts": "Save users via Add to Contacts on their profile. View them anytime in /profile → Contact List.",
    "help_deleteMessage": "Delete your last 100 sent messages with 'deleteall' (or 'حذف همه') in chat, or /delet_messages_<code> within 30 minutes after chat ends.",
    "help_search": "Use Browse People or Nearby People to filter by age, activity, new members, or popular users.",
    "help_shortcuts": "/start ♻️ Restart · /link 💯 Invite · /profile 👤 Profile · /credit /coin 💰 Coins · /help 🤔 Help · /id My ID",
    "help_terms": "🚫 Usage Rules: No ads/links, no explicit/illegal content, no harassment, no sharing personal info, no false gender, no impersonation. Valid report = +5 coins.",
}


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🔹 Bot Usage Guide:\n"
        "• Anonymous chat: /help_chat\n"
        "• Coins: /help_coin\n"
        "• Nearby GPS: /help_gps\n"
        "• Profile: /help_profile\n"
        "• Chat request: /help_pchat\n"
        "• Direct message: /help_direct\n"
        "• Notify online: /help_onw\n"
        "• Notify chat ends: /help_chw\n"
        "• Contacts: /help_contacts\n"
        "• Delete messages: /help_deleteMessage\n"
        "• Advanced search: /help_search\n"
        "• Shortcuts: /help_shortcuts\n"
        "• Terms & Rules: /help_terms\n"
        "• Delete account: /deleted_account\n\n"
        f"👨‍💻 Contact Bot Support: {config.SUPPORT_HANDLE}"
    )


async def cmd_help_topic(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cmd = update.message.text.lstrip("/").split()[0].split("@")[0].lower()
    text = HELP_TOPICS.get(cmd, "See /help for all topics.")
    await update.message.reply_text(f"{text}\n\n🔸 Guide: /help")


# ---------- STARS PAYMENTS ----------
async def precheckout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.pre_checkout_query.answer(ok=True)


async def successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg_id = update.effective_user.id
    payload = update.message.successful_payment.invoice_payload
    if payload == "delete_acct":
        db.wipe_user(tg_id)
        await update.message.reply_text("Your account and all data have been permanently deleted.")
        return
    for p, _, coins, stars, is_vip_pack in config.STAR_PACKS:
        if p == payload:
            db.adjust_coins(tg_id, coins, f"stars_{payload}", str(stars))
            if is_vip_pack:
                until = (datetime.utcnow() + timedelta(days=config.VIP_DURATION_DAYS)).isoformat()
                db.update_field(tg_id, "vip_until", until)
            await update.message.reply_text(f"✅ Payment received! +{coins} Coins credited." + (" 👑 VIP activated for 6 months!" if is_vip_pack else ""))
            return


# ---------- CALLBACK ROUTER ----------
async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    tg_id = q.from_user.id
    data = q.data
    u = db.get_user(tg_id)

    if data.startswith("browse_"):
        mode = data.split("_")[1]
        await q.answer()
        if mode == "popular":
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("👨 Guys", callback_data="pop_M"),
                 InlineKeyboardButton("👩 Girls", callback_data="pop_F")],
                [InlineKeyboardButton("🌍 Show Everyone", callback_data="pop_ALL")],
            ])
            await q.message.reply_text("❤️ Which popular users would you like to see?", reply_markup=kb)
            return
        with db.get_conn() as conn:
            if mode == "age":
                age = u["age"] or 20
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 AND ABS(COALESCE(age, 20) - ?) <= 3 LIMIT 10", (tg_id, age)).fetchall()
                title = "👥 People My Age"
            elif mode == "ready":
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 AND is_online = 1 AND in_chat_with IS NULL LIMIT 10", (tg_id,)).fetchall()
                title = "🟢 Ready to Chat"
            elif mode == "new":
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 ORDER BY join_date DESC LIMIT 10", (tg_id,)).fetchall()
                title = "🙋 New Members"
            else:
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 ORDER BY last_active_at DESC LIMIT 10", (tg_id,)).fetchall()
                title = "👀 Recent Chats"
        if not rows:
            await q.message.reply_text(f"{title}: No users found yet.")
            return
        lines = [f"{r['name'] or 'User'} {r['age'] or ''} ({gender_emoji(r['gender'])}) /user_{r['user_code']}\n📍 {format_location_line(r, u)}\n👀 {status_text(r)}" for r in rows]
        await q.message.reply_text(f"*{title}:*\n" + "\n〰️\n".join(lines), parse_mode="Markdown")
        return

    if data.startswith("pop_"):
        g = data.split("_")[1]
        await q.answer()
        with db.get_conn() as conn:
            if g in ("M", "F"):
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 AND gender = ? ORDER BY likes_count DESC LIMIT 10", (tg_id, g)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 ORDER BY likes_count DESC LIMIT 10", (tg_id,)).fetchall()
        if not rows:
            await q.message.reply_text("No popular users found yet.")
            return
        lines = [f"{r['name'] or 'User'} {r['age'] or ''} ({gender_emoji(r['gender'])}) ❤️{r['likes_count']} /user_{r['user_code']}\n📍 {format_location_line(r, u)}" for r in rows]
        await q.message.reply_text("*❤️ Popular People:*\n" + "\n〰️\n".join(lines), parse_mode="Markdown")
        return

    if data.startswith("nearby_"):
        g = data.split("_")[1]
        await q.answer()
        if u["lat"] is None or u["lon"] is None:
            STATE[tg_id] = {"state": "edit_loc"}
            kb = ReplyKeyboardMarkup([[KeyboardButton("📍Click here to send location", request_location=True)], ["🔙 Back"]], resize_keyboard=True)
            await q.message.reply_text("📍 Please share your GPS location first using the button below:", reply_markup=kb)
            return
        with db.get_conn() as conn:
            if g in ("M", "F"):
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 AND gender = ? AND lat IS NOT NULL AND lon IS NOT NULL", (tg_id, g)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM users WHERE tg_id != ? AND deleted = 0 AND banned = 0 AND lat IS NOT NULL AND lon IS NOT NULL", (tg_id,)).fetchall()
        if not rows:
            await q.message.reply_text("📍 No nearby users found yet.")
            return
        sorted_rows = sorted(rows, key=lambda r: db.haversine_km(u["lat"], u["lon"], r["lat"], r["lon"]))[:10]
        lines = [f"{r['name'] or 'User'} {r['age'] or ''} ({gender_emoji(r['gender'])}) /user_{r['user_code']}\n📍 ~{db.haversine_km(u['lat'], u['lon'], r['lat'], r['lon']):.1f} km away" for r in sorted_rows]
        await q.message.reply_text("*📍 Nearby People:*\n" + "\n〰️\n".join(lines), parse_mode="Markdown")
        return

    if data.startswith("gender_"):
        g = data.split("_")[1]
        db.update_field(tg_id, "gender", g)
        label = "👩 Female" if g == "F" else "👨 Male"
        try:
            await q.edit_message_text(f"Gender selected: {label} ✅")
        except Exception:
            try:
                await q.edit_message_reply_markup(reply_markup=None)
            except Exception:
                pass
        st = STATE.get(tg_id, {})
        if st.get("state") == "reg_gender":
            STATE[tg_id] = {"state": "reg_age"}
            await q.answer()
            await q.message.reply_text(
                "Step 2 of 3 — Select your age from the list below 👇 or type it yourself",
                reply_markup=age_kb(),
            )
        else:
            STATE.pop(tg_id, None)
            await q.answer("Gender updated!")
            await q.message.reply_text("Gender updated ☑️", reply_markup=MAIN_KB)
        return

    if data == "own_likers":
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT u.name, u.age, u.user_code FROM likes l JOIN users u ON l.from_id = u.tg_id WHERE l.to_id = ? LIMIT 20",
                (tg_id,),
            ).fetchall()
        if not rows:
            await q.answer("⚠️ No one has liked you at the moment!", show_alert=True)
            return
        await q.answer()
        txt = "♥️ People who liked you:\n" + "\n".join([f"• {r['name']} {r['age']} /user_{r['user_code']}" for r in rows])
        await q.message.reply_text(txt)
        return

    if data == "own_toggle_like":
        new_val = 0 if u["like_active"] else 1
        db.update_field(tg_id, "like_active", new_val)
        await q.answer("Updated!")
        await q.edit_message_reply_markup(own_profile_kb(db.get_user(tg_id)))
        return

    if data == "own_contacts":
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT u.name, u.age, u.user_code FROM contacts c JOIN users u ON c.target = u.tg_id WHERE c.owner = ?",
                (tg_id,),
            ).fetchall()
        if not rows:
            await q.answer("⚠️You have not added anyone to your contacts list yet!", show_alert=True)
            return
        await q.answer()
        await q.message.reply_text("Contacts:\n" + "\n".join([f"• {r['name']} {r['age']} /user_{r['user_code']}" for r in rows]))
        return

    if data == "own_blocks":
        with db.get_conn() as conn:
            rows = conn.execute(
                "SELECT u.name, u.user_code FROM blocks b JOIN users u ON b.target = u.tg_id WHERE b.owner = ?",
                (tg_id,),
            ).fetchall()
        if not rows:
            await q.answer("⚠️ Your block list is empty!", show_alert=True)
            return
        await q.answer()
        await q.message.reply_text("Blocked:\n" + "\n".join([f"• {r['name']} /user_{r['user_code']}" for r in rows]))
        return

    if data == "own_edit":
        await q.answer()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ Change Name", callback_data="ed_name"),
             InlineKeyboardButton("✏️ Change Gender", callback_data="ed_gender")],
            [InlineKeyboardButton("✏️ Change Age", callback_data="ed_age"),
             InlineKeyboardButton("✏️ Change Location", callback_data="ed_loc")],
            [InlineKeyboardButton("✏️ Change Photo", callback_data="ed_photo")],
        ])
        await q.edit_message_reply_markup(kb)
        return

    if data == "own_adv":
        await q.answer()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔕 Silent Mode", callback_data="adv_silent"),
             InlineKeyboardButton("⚖️ Chat Request Filter", callback_data="adv_filter")],
            [InlineKeyboardButton("❌ Delete Account ❌", callback_data="buy_delete_acct"),
             InlineKeyboardButton("⚙️Set Alarms🔔", callback_data="adv_alarms")],
        ])
        await q.edit_message_reply_markup(kb)
        return

    if data == "adv_filter":
        if not u["profile_complete"]:
            await q.answer("⚠️System Message — ‼️To use chat request filter, first complete your profile✅", show_alert=True)
            return
        await q.answer("Filter unlocked! (All requests accepted by default.)")
        return

    if data == "adv_silent":
        await q.answer()
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔕Silent for 1 hour", callback_data="sil_60"),
             InlineKeyboardButton("🔕Silent for 30 minutes", callback_data="sil_30")],
            [InlineKeyboardButton("🔕Always Silent", callback_data="sil_ALWAYS"),
             InlineKeyboardButton("🔔 Disable Silent", callback_data="sil_OFF")],
        ])
        await q.message.reply_text("🔻 Silent Mode — choose duration:", reply_markup=kb)
        return

    if data.startswith("sil_"):
        v = data.split("_")[1]
        if v == "OFF":
            db.update_field(tg_id, "silent_until", None)
        elif v == "ALWAYS":
            db.update_field(tg_id, "silent_until", "ALWAYS")
        else:
            db.update_field(tg_id, "silent_until", (datetime.utcnow() + timedelta(minutes=int(v))).isoformat())
        await q.answer("Silent mode updated!")
        return

    if data == "adv_alarms":
        await q.answer()
        va = "Active✅" if u["view_alarm"] else "Inactive❌"
        la = "Active✅" if u["like_alarm"] else "Inactive❌"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"Profile View Alarm(🔔 {va})", callback_data="alm_view")],
            [InlineKeyboardButton(f"Profile Like Alarm(🔔 {la})", callback_data="alm_like")],
        ])
        await q.message.reply_text("⚙️ Alarm Settings List:", reply_markup=kb)
        return

    if data in ("alm_view", "alm_like"):
        field = "view_alarm" if data == "alm_view" else "like_alarm"
        db.update_field(tg_id, field, 0 if u[field] else 1)
        await q.answer("Alarm toggled!")
        return

    if data.startswith("ed_"):
        await q.answer()
        kind = data.split("_")[1]
        if kind == "name":
            STATE[tg_id] = {"state": "edit_name"}
            await q.message.reply_text("Type your new name:", reply_markup=BACK_KB)
        elif kind == "gender":
            STATE[tg_id] = {"state": "edit_gender"}
            await q.message.reply_text("❓ Please select your gender 👇", reply_markup=gender_inline())
        elif kind == "age":
            STATE[tg_id] = {"state": "edit_age"}
            await q.message.reply_text("❓Please send your age number or select from the list below.", reply_markup=age_kb())
        elif kind == "loc":
            STATE[tg_id] = {"state": "edit_loc"}
            kb = ReplyKeyboardMarkup([[KeyboardButton("📍Click here to send location", request_location=True)], ["🔙 Back"]], resize_keyboard=True)
            await q.message.reply_text("📍 Tap the button below to share your location:", reply_markup=kb)
        elif kind == "photo":
            STATE[tg_id] = {"state": "edit_photo"}
            await q.message.reply_text("📸 Send a photo to use as your profile picture", reply_markup=BACK_KB)
        return

    if data.startswith("match_"):
        wanted = data.split("_")[1]
        if wanted in ("M", "F"):
            ok, _ = db.adjust_coins(tg_id, -config.COST_GENDER_SEARCH, f"match_{wanted}")
            if not ok:
                await q.answer("Not enough coins! Open /credit", show_alert=True)
                return
        await q.answer()
        db.enqueue_match(tg_id, wanted, bool(u["same_age_search"]), db.is_vip(u))
        # Try immediate pair
        with db.get_conn() as conn:
            cand = conn.execute(
                "SELECT * FROM match_queue WHERE tg_id != ? ORDER BY vip_priority DESC, enqueued_at ASC LIMIT 1",
                (tg_id,),
            ).fetchone()
        if cand and not db.is_blocked(tg_id, cand["tg_id"]):
            partner_id = cand["tg_id"]
            db.create_chat(tg_id, partner_id)
            for a, b in ((tg_id, partner_id), (partner_id, tg_id)):
                await context.bot.send_message(a, "found partner for you! Say hi 👋🗣", reply_markup=in_chat_kb(False))
        else:
            sa = "Enabled" if u["same_age_search"] else "Disabled - To Enable: /on"
            await q.message.reply_text(
                f"🔎 Searching for your anonymous contact — ⏳ Please wait up to 2 minutes.\n"
                f"⚙️ Same Age Search: {sa}\n"
                "To connect very quickly, purchase VIP mode 👈 /credit"
            )
        return

    if data == "end_confirm_yes":
        await q.answer()
        pid = u["in_chat_with"]
        cid = u["last_chat_id"]
        if pid and cid:
            db.end_chat(cid, tg_id, pid)
            for a, b in ((tg_id, pid), (pid, tg_id)):
                other = db.get_user(b)
                await context.bot.send_message(
                    a,
                    f"User /user_{other['user_code']} has left the chat.\n"
                    f"💬 /newchat\n"
                    f"🗑 You can delete messages you sent within 30 minutes after the chat ends. /delet_messages_{other['user_code']}",
                    reply_markup=MAIN_KB,
                )
        return

    if data == "end_confirm_no":
        await q.answer("Continuing chat")
        await q.edit_message_text("🔙 Continuing chat...")
        return

    if data.startswith("ulike_"):
        target_id = int(data.split("_")[1])
        liked, cnt = db.toggle_like(tg_id, target_id)
        await q.answer("Liked ❤️" if liked else "Unliked")
        try:
            new_kb = update_like_button_markup(q.message.reply_markup, target_id, cnt)
            await q.edit_message_reply_markup(reply_markup=new_kb)
        except Exception:
            pass
        t = db.get_user(target_id)
        if liked and t and t["like_alarm"]:
            try:
                await context.bot.send_message(target_id, "❤️")
                await context.bot.send_message(target_id, f"❤️ {u['name']} liked your profile! Total likes: {cnt}")
            except Exception:
                pass
        return

    if data.startswith("uadd_"):
        target_id = int(data.split("_")[1])
        with db.get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO contacts (owner, target, created_at) VALUES (?, ?, ?)", (tg_id, target_id, db.now_iso()))
            conn.commit()
        await q.answer("➕ Added to Contacts!", show_alert=True)
        return

    if data.startswith("ublock_"):
        target_id = int(data.split("_")[1])
        with db.get_conn() as conn:
            conn.execute("INSERT OR IGNORE INTO blocks (owner, target, created_at) VALUES (?, ?, ?)", (tg_id, target_id, db.now_iso()))
            conn.commit()
        await q.answer("🔒 User blocked.", show_alert=True)
        return

    if data.startswith("udm_"):
        target_id = int(data.split("_")[1])
        STATE[tg_id] = {"state": "dm_send", "target_id": target_id}
        await q.answer()
        await q.message.reply_text(
            "✉️ Enter your direct message (max 200 characters).",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Never Mind", callback_data="cancel_state")]]),
        )
        return

    if data == "cancel_state":
        STATE.pop(tg_id, None)
        await q.answer("Cancelled")
        await q.edit_message_text("Cancelled.")
        return

    if data == "go_link":
        await q.answer()
        bot_user = (await context.bot.get_me()).username
        await q.message.reply_text(f"Your invite link: https://t.me/{bot_user}?start=inv_{u['user_code']}")
        return

    if data.startswith("buy_"):
        await q.answer()
        payload = data[4:]
        if payload == "delete_acct":
            await context.bot.send_invoice(
                chat_id=tg_id, title="Delete Account", description="Permanently wipe your account data",
                payload="delete_acct", currency="XTR", prices=[LabeledPrice("Delete Account", config.DELETE_ACCOUNT_STARS)],
            )
            return
        for p, label, coins, stars, _ in config.STAR_PACKS:
            if p == payload:
                await context.bot.send_invoice(
                    chat_id=tg_id, title=label, description=f"{coins} coins in {config.BOT_NAME}",
                    payload=p, currency="XTR", prices=[LabeledPrice(label, stars)],
                )
                return


# ---------- TEXT / MEDIA / LOCATION ROUTER ----------
async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg_id = update.effective_user.id
    msg = update.message
    u = db.get_user(tg_id)
    if not u:
        return
    db.touch_active(tg_id, update.effective_user.username)
    text = msg.text or ""

    if text == "🔙 Back":
        STATE.pop(tg_id, None)
        await msg.reply_text("Main menu:", reply_markup=MAIN_KB)
        return

    # Open /user_<code>
    if text.startswith("/user_"):
        code = text[6:].strip()
        target = db.get_user_by_code(code)
        if not target:
            await msg.reply_text("User not found.")
            return
        await open_user_profile(update, context, tg_id, target)
        return

    # Check active FSM state
    st = STATE.get(tg_id, {})
    s_name = st.get("state")

    if s_name in ("reg_age", "edit_age"):
        if not text.isdigit() or not (config.MIN_AGE <= int(text) <= config.MAX_AGE):
            await msg.reply_text(f"Please enter an age between {config.MIN_AGE} and {config.MAX_AGE}.")
            return
        db.update_field(tg_id, "age", int(text))
        if s_name == "reg_age":
            STATE[tg_id] = {"state": "reg_name"}
            await msg.reply_text("Step 3 of 3 — What's your name? Please type it below:")
        else:
            STATE.pop(tg_id, None)
            await msg.reply_text("Age updated ☑️", reply_markup=MAIN_KB)
        return

    if s_name in ("reg_name", "edit_name") and text:
        db.update_field(tg_id, "name", text[:40])
        STATE.pop(tg_id, None)
        await msg.reply_text("✏️ Name changed successfully ☑️", reply_markup=MAIN_KB)
        return

    if s_name == "edit_loc":
        if not msg.location:
            await msg.reply_text(
                "⚠️ Please use the *📍Click here to send location* button only (typed city names are disabled).",
                parse_mode="Markdown",
            )
            return
        db.update_field(tg_id, "lat", msg.location.latitude)
        db.update_field(tg_id, "lon", msg.location.longitude)
        STATE.pop(tg_id, None)
        bonus = check_and_award_profile_complete(tg_id)
        extra = f"\n🎁 +{config.BONUS_COMPLETE_PROFILE} FREE Coins for completing your profile!" if bonus else ""
        await msg.reply_text(f"📍 Location saved via GPS ☑️{extra}", reply_markup=MAIN_KB)
        return

    if s_name == "edit_photo" and msg.photo:
        photo_id = msg.photo[-1].file_id
        await msg.reply_text("🔎 Checking photo safety (SFW check)...")
        tmp_path = None
        try:
            tg_file = await context.bot.get_file(photo_id)
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
                tmp_path = tmp.name
            await tg_file.download_to_drive(custom_path=tmp_path)
            is_nsfw = check_nsfw_file(tmp_path)
        except Exception as e:
            logger.error(f"NSFW check failed: {e}")
            await msg.reply_text("⚠️ Could not verify photo right now. Please try again.")
            return
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)

        if is_nsfw:
            await msg.reply_text("🚫 *NSFW photo detected!* Only SFW profile photos are allowed. Please upload a different photo.", parse_mode="Markdown")
            return

        db.update_field(tg_id, "photo_file_id", photo_id)
        STATE.pop(tg_id, None)
        bonus = check_and_award_profile_complete(tg_id)
        extra = f"\n🎁 +{config.BONUS_COMPLETE_PROFILE} FREE Coins for completing your profile!" if bonus else ""
        await msg.reply_text(f"📸 SFW Photo saved ☑️{extra}", reply_markup=MAIN_KB)
        return

    if s_name == "dm_send" and text:
        target_id = st["target_id"]
        STATE.pop(tg_id, None)
        ok, _ = db.adjust_coins(tg_id, -config.COST_DM, "dm", str(target_id))
        if not ok:
            await msg.reply_text("Not enough coins! Open /credit")
            return
        dm_text = text[:config.DM_MAX_LEN]
        try:
            await context.bot.send_message(target_id, f"✉️ Direct Message from /user_{u['user_code']}:\n{dm_text}")
            await msg.reply_text("✅ Direct message sent!")
        except Exception:
            with db.get_conn() as conn:
                conn.execute("INSERT INTO queued_dms (from_id, to_id, text, created_at) VALUES (?, ?, ?, ?)", (tg_id, target_id, dm_text, db.now_iso()))
                conn.commit()
            await msg.reply_text("⏳ Recipient is unavailable; DM queued.")
        return

    if s_name == "anon_send" and text:
        target_id = st["target_id"]
        STATE.pop(tg_id, None)
        try:
            await context.bot.send_message(target_id, f"👀 Anonymous message:\n{text}")
            await msg.reply_text("✅ Your anonymous message was delivered!")
        except Exception:
            await msg.reply_text("Could not deliver message.")
        return

    # Main reply buttons
    if text in ("New Anonymous Chat!", "💬 New Anonymous Chat!"):
        await cmd_newchat(update, context)
        return
    if text in ("Browse People", "🔍 Browse People"):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("👥 People My Age", callback_data="browse_age"),
             InlineKeyboardButton("🟢 Ready to Chat", callback_data="browse_ready")],
            [InlineKeyboardButton("🙋 New Members", callback_data="browse_new"),
             InlineKeyboardButton("👀 Recent Chats", callback_data="browse_recent")],
            [InlineKeyboardButton("❤️ Popular People", callback_data="browse_popular")],
        ])
        await msg.reply_text("🔍 *Who do you want to see?*", parse_mode="Markdown", reply_markup=kb)
        return
    if text in ("Nearby People", "📍 Nearby People"):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("👨 Guys", callback_data="nearby_M"),
             InlineKeyboardButton("👩 Girls", callback_data="nearby_F")],
            [InlineKeyboardButton("🌍 Show Everyone", callback_data="nearby_ALL")],
        ])
        await msg.reply_text("📍 *Who do you want to meet nearby?*", parse_mode="Markdown", reply_markup=kb)
        return

    # In-chat buttons & relay
    if u["in_chat_with"]:
        pid = u["in_chat_with"]
        if text == "End Chat":
            await msg.reply_text(
                "🤖 Chat Notice👇 Are you sure you want to close this chat?",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌End Chat", callback_data="end_confirm_yes"),
                    InlineKeyboardButton("🔙Continue Chat", callback_data="end_confirm_no"),
                ]]),
            )
            return
        if text == "◻👤 Contact Profile":
            await open_user_profile(update, context, tg_id, db.get_user(pid))
            return
        if text in ("🔐 Secure Chat 🔐", "🔒 Secure Chat 🔒"):
            secure_now = text.startswith("🔐")
            await msg.reply_text(
                "🤖 Chat Notice👇 ✅ Private chat activated! Media can no longer be forwarded or saved." if secure_now else "🔓 Private chat disabled.",
                reply_markup=in_chat_kb(secure_now),
            )
            return
        # Relay message
        try:
            if msg.text:
                await context.bot.send_message(pid, msg.text)
            elif msg.photo:
                await context.bot.send_photo(pid, msg.photo[-1].file_id, caption=msg.caption)
            elif msg.voice:
                await context.bot.send_voice(pid, msg.voice.file_id)
            elif msg.sticker:
                await context.bot.send_sticker(pid, msg.sticker.file_id)
        except Exception as e:
            logger.warning(f"Relay failed: {e}")


def main():
    if not config.BOT_TOKEN or config.BOT_TOKEN == "9239243132:AAE5ZAsAfPBIvJHtwk3ph1O9Ua9XCECe9qA":
        raise RuntimeError("Set BOT_TOKEN first: export BOT_TOKEN='your_token'")
    db.init_db()
    app = Application.builder().token(config.BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler("newchat", cmd_newchat))
    app.add_handler(CommandHandler("on", lambda u, c: cmd_toggle_same_age(u, c, True)))
    app.add_handler(CommandHandler("off", lambda u, c: cmd_toggle_same_age(u, c, False)))
    app.add_handler(CommandHandler(["credit", "coin"], cmd_credit))
    app.add_handler(CommandHandler("vip", cmd_vip))
    app.add_handler(CommandHandler("link", cmd_link))
    app.add_handler(CommandHandler("link_anon", cmd_link_anon))
    app.add_handler(CommandHandler("Instagram", cmd_instagram))
    app.add_handler(CommandHandler("deleted_account", cmd_deleted_account))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler(["admin", "stats"], cmd_admin))
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("unban", cmd_unban))
    app.add_handler(CommandHandler("addcoins", cmd_addcoins))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    for topic in list(HELP_TOPICS.keys()) + ["help_Coin"]:
        app.add_handler(CommandHandler(topic, cmd_help_topic))

    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, on_message))
    app.add_handler(MessageHandler(filters.Regex("^/user_"), on_message))

    print(f"{config.BOT_NAME} is running... Press Ctrl+C to stop.")
    app.run_polling()


if __name__ == "__main__":
    main()
