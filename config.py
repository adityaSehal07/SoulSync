import os

BOT_TOKEN = os.getenv("BOT_TOKEN", "PASTE_YOUR_BOT_TOKEN_HERE")
BOT_NAME = os.getenv("BOT_NAME", "SoulSync")
SUPPORT_HANDLE = os.getenv("SUPPORT_HANDLE", "@YourSupport")
LICENSE_URL = os.getenv("LICENSE_URL", "https://telegra.ph/License-Agreement")

DB_PATH = "soulsync_bot.db"

# Age rules (configurable; license says 18+)
MIN_AGE = int(os.getenv("MIN_AGE", "18"))
MAX_AGE = int(os.getenv("MAX_AGE", "96"))
SAME_AGE_BAND = 3

# Coin economy
COST_DM = 1
COST_CHAT_REQUEST = 2
COST_GENDER_SEARCH = 2
COST_WATCH = 1
BONUS_COMPLETE_PROFILE = 5
BONUS_VALID_REPORT = 5
BONUS_INVITE_JOIN = 5
BONUS_INVITE_COMPLETE = 5

# Timers (seconds)
SEARCH_TIMEOUT_SEC = 120
REQUEST_EXPIRY_SEC = 120
REQUEST_ONLINE_WINDOW_SEC = 15 * 60
POST_CHAT_DELETE_WINDOW_SEC = 30 * 60
WATCH_EXPIRY_SEC = 10 * 24 * 3600
DELETE_ALL_LIMIT = 100
DM_MAX_LEN = 200

# Telegram Stars packs: (payload, label, coins, stars, is_vip)
STAR_PACKS = [
    ("coins_280", "280 Coins → ⭐️100", 280, 100, False),
    ("coins_500", "500 Coins → ⭐️151", 500, 151, False),
    ("coins_1300", "1300 Coins → ⭐️222", 1300, 222, False),
    ("coins_2500", "2500 Coins → ⭐️318", 2500, 318, False),
    ("vip_6200", "6200 Coins VIP👑 → ⭐️740", 6200, 740, True),
]
DELETE_ACCOUNT_STARS = 50
VIP_DURATION_DAYS = 180
VIP_PUBLIC_CAP = 10

# Add your numeric Telegram user ID here to unlock /admin, /stats, /ban, /unban, /addcoins, /broadcast
ADMIN_IDS = {8711852347}
