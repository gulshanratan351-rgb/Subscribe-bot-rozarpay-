import os, telebot, urllib.parse, uuid, datetime, re, threading, random, time, json
from telebot import types
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from pymongo import MongoClient
from datetime import datetime, timedelta
from flask import Flask, request
import razorpay

BOT_TOKEN = os.getenv('BOT_TOKEN')
MONGO_URI = os.getenv('MONGO_URI')
ADMIN_ID = int(os.getenv('ADMIN_ID'))
WEBHOOK_URL = os.getenv('WEBHOOK_URL')
RAZORPAY_KEY_ID = os.getenv('RAZORPAY_KEY_ID')
RAZORPAY_KEY_SECRET = os.getenv('RAZORPAY_KEY_SECRET')

bot = telebot.TeleBot(BOT_TOKEN)

client = MongoClient(MONGO_URI)
db = client['sub_management']

users_col = db['users']
links_col = db['short_links']
orders_col = db['razorpay_orders']
settings_col = db['settings']

razorpay_client = razorpay.Client(
    auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET)
)

DEFAULT_PLANS = [
    {"id": "p1", "label": "⚡ 2 Days", "days": 2, "price": 50},
    {"id": "p2", "label": "🔥 7 Days", "days": 7, "price": 99},
    {"id": "p3", "label": "👑 1 Month", "days": 30, "price": 249},
    {"id": "p4", "label": "💎 3 Months", "days": 90, "price": 649}
]

DEFAULT_LOCK_MSG = (
    "🔒 Membership Required!\n\n"
    "✨ Upgrade to Prime and unlock premium content instantly.\n\n"
    "💳 Select your plan below:"
)

DEFAULT_WELCOME_MSG = "👋 Welcome to the Movie Bot!\n\n"

app = Flask(__name__)


# ---------------- SETTINGS HELPERS ---------------- #

def get_plans():
    doc = settings_col.find_one({"_id": "plans"})
    if not doc or not doc.get("list"):
        settings_col.update_one(
            {"_id": "plans"},
            {"$set": {"list": DEFAULT_PLANS}},
            upsert=True
        )
        return DEFAULT_PLANS
    return doc["list"]


def save_plans(plans_list):
    settings_col.update_one(
        {"_id": "plans"},
        {"$set": {"list": plans_list}},
        upsert=True
    )


def get_bot_messages():
    doc = settings_col.find_one({"_id": "messages"})
    if not doc:
        return {
            "welcome": DEFAULT_WELCOME_MSG,
            "lock": DEFAULT_LOCK_MSG
        }
    return {
        "welcome": doc.get("welcome", DEFAULT_WELCOME_MSG),
        "lock": doc.get("lock", DEFAULT_LOCK_MSG)
    }


def set_admin_state(state_data):
    if state_data is None:
        settings_col.delete_one({"_id": "admin_state"})
    else:
        settings_col.update_one(
            {"_id": "admin_state"},
            {"$set": {"state": state_data}},
            upsert=True
        )


def get_admin_state():
    doc = settings_col.find_one({"_id": "admin_state"})
    return doc.get("state") if doc else None


def format_days_from_mins(mins):
    mins = int(mins)
    if mins % 1440 == 0:
        return f"{mins // 1440} Days"
    return f"{round(mins / 1440, 2)} Days"


def notify_admin_purchase(order, expiry, source):
    days_text = format_days_from_mins(order['mins'])
    price = order.get('price', 'N/A')
    uid = order['user_id']
    name = order.get('user_name') or "User"
    username = order.get('username')
    user_display = f"{name} (@{username})" if username else name

    msg = (
        f"💰 New Prime Purchase!\n\n"
        f"👤 User: {user_display}\n"
        f"🆔 User ID: `{uid}`\n"
        f"💵 Amount: ₹{price}\n"
        f"📅 Plan: {days_text}\n"
        f"⏳ Expiry: {get_expiry_date(expiry)}\n"
        f"⚡ Method: {source}"
    )
    bot.send_message(ADMIN_ID, msg, parse_mode="Markdown")


# ---------------- FLASK ROUTES ---------------- #

@app.route('/')
def home():
    return "🚀 Master Bot is Online and Healthy!"


@app.route(f"/{BOT_TOKEN}", methods=['POST'])
def telegram_webhook():

    if request.headers.get('content-type') == 'application/json':

        json_string = request.get_data().decode('utf-8')

        update = telebot.types.Update.de_json(json_string)

        bot.process_new_updates([update])

        return "OK", 200

    return "Forbidden", 403


@app.route('/razorpay-webhook', methods=['POST'])
def razorpay_webhook():

    try:

        data = json.loads(request.get_data().decode())

        if data.get('event') == 'payment_link.paid':

            payment_link = data['payload']['payment_link']['entity']

            order_id = payment_link['id']

            order = orders_col.find_one_and_delete({
                "order_id": order_id
            })

            if order:

                expiry = int(
                    (
                        datetime.now() +
                        timedelta(minutes=int(order['mins']))
                    ).timestamp()
                )

                users_col.update_one(
                    {"user_id": order['user_id']},
                    {"$set": {"expiry": expiry}},
                    upsert=True
                )

                link_data = links_col.find_one({
                    "file_id": order['fid']
                })

                if link_data:

                    bot.send_message(
                        order['user_id'],
                        f"✅ Payment Successful!\n\n🍿 Your Content:\n{link_data['url']}",
                        disable_web_page_preview=True
                    )

                else:

                    bot.send_message(
                        order['user_id'],
                        "✅ Payment Successful! Access granted."
                    )

                notify_admin_purchase(order, expiry, "Auto Webhook")

    except Exception as e:

        print("Webhook Error:", e)

    return "OK", 200


# ---------------- USER HELPERS ---------------- #

def is_prime(uid):

    user = users_col.find_one({"user_id": uid})

    return user and user.get(
        'expiry',
        0
    ) > datetime.now().timestamp()


def get_expiry_date(timestamp):

    return datetime.fromtimestamp(timestamp).strftime(
        '%d %b %Y, %I:%M %p'
    )


# ---------------- ADMIN PANEL (/admin) ---------------- #

def admin_home_markup():
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("💳 Plans (Days & ₹)", callback_data="adm_plans"),
        InlineKeyboardButton("📊 Bot Stats", callback_data="adm_stats")
    )
    markup.add(
        InlineKeyboardButton("✅ Approve User", callback_data="adm_approve"),
        InlineKeyboardButton("❌ Unapprove User", callback_data="adm_unapprove")
    )
    markup.add(
        InlineKeyboardButton("🔗 Short Link", callback_data="adm_short"),
        InlineKeyboardButton("📢 Broadcast", callback_data="adm_broadcast")
    )
    markup.add(
        InlineKeyboardButton("⚙️ Bot Messages", callback_data="adm_msgs"),
        InlineKeyboardButton("❌ Close", callback_data="adm_close")
    )
    return markup


def admin_plans_markup():
    plans = get_plans()
    markup = InlineKeyboardMarkup(row_width=1)
    for p in plans:
        markup.add(
            InlineKeyboardButton(
                f"{p['label']} ({p['days']} Days) — ₹{p['price']}",
                callback_data=f"adm_plan_{p['id']}"
            )
        )
    markup.add(
        InlineKeyboardButton("➕ Add New Plan", callback_data="adm_add_plan"),
        InlineKeyboardButton("🔄 Reset Default Plans", callback_data="adm_reset_plans")
    )
    markup.add(
        InlineKeyboardButton("🔙 Back", callback_data="adm_home")
    )
    return markup


@bot.message_handler(
    commands=['admin'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def admin_panel_cmd(message):
    set_admin_state(None)
    bot.send_message(
        message.chat.id,
        "🛠️ *Admin Control Panel*\n\nYahan se aap Prime Plans (Days/₹) aur baaki sabhi settings control kar sakte ho:",
        parse_mode="Markdown",
        reply_markup=admin_home_markup()
    )


@bot.message_handler(
    commands=['cancel'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def cancel_admin_state(message):
    set_admin_state(None)
    bot.reply_to(message, "❌ Current action cancel kar diya gaya. /admin se dubara open karein.")


@bot.callback_query_handler(
    func=lambda call: call.data.startswith('adm_') and call.from_user.id == ADMIN_ID
)
def admin_callbacks(call):
    bot.answer_callback_query(call.id)
    data = call.data
    chat_id = call.message.chat.id
    msg_id = call.message.message_id

    def update_msg(text, markup=None, parse_mode="Markdown"):
        try:
            bot.edit_message_text(
                text,
                chat_id=chat_id,
                message_id=msg_id,
                reply_markup=markup,
                parse_mode=parse_mode
            )
        except Exception:
            bot.send_message(chat_id, text, reply_markup=markup, parse_mode=parse_mode)

    if data == "adm_close":
        set_admin_state(None)
        try:
            bot.delete_message(chat_id, msg_id)
        except Exception:
            pass
        return

    if data == "adm_home":
        set_admin_state(None)
        update_msg(
            "🛠️ *Admin Control Panel*\n\nYahan se aap Prime Plans (Days/₹) aur baaki sabhi settings control kar sakte ho:",
            admin_home_markup()
        )
        return

    if data == "adm_stats":
        total_users = users_col.count_documents({})
        active_prime = users_col.count_documents({
            "expiry": {"$gt": datetime.now().timestamp()}
        })
        total_links = links_col.count_documents({})
        text = (
            f"📊 *Bot Statistics*\n\n"
            f"👤 Total Users: `{total_users}`\n"
            f"👑 Active Prime: `{active_prime}`\n"
            f"🔗 Total Links: `{total_links}`"
        )
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_home"))
        update_msg(text, markup)
        return

    if data == "adm_plans":
        set_admin_state(None)
        update_msg(
            "💳 *Prime Plans Settings*\n\nEdit ya delete karne ke liye kisi plan par click karein, ya naya plan add karein:",
            admin_plans_markup()
        )
        return

    if data == "adm_reset_plans":
        save_plans(DEFAULT_PLANS)
        update_msg(
            "✅ *Default Plans Reset Ho Gaye!*",
            admin_plans_markup()
        )
        return

    if data == "adm_add_plan":
        set_admin_state({"action": "add_plan"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_plans"))
        update_msg(
            "➕ *Add New Plan*\n\n"
            "Format bhejo: `Days Price [Optional Name]`\n"
            "Example 1: `15 149`\n"
            "Example 2: `15 149 🔥 15 Days Offer`\n\n"
            "Cancel karne ke liye /cancel likhein.",
            markup
        )
        return

    if data.startswith("adm_plan_"):
        pid = data.replace("adm_plan_", "")
        plans = get_plans()
        plan = next((p for p in plans if p['id'] == pid), None)
        if not plan:
            update_msg("❌ Plan nahi mila.", admin_plans_markup())
            return

        markup = InlineKeyboardMarkup(row_width=2)
        markup.add(
            InlineKeyboardButton("✏️ Edit Days & ₹", callback_data=f"adm_edit_plan_{pid}"),
            InlineKeyboardButton("🗑️ Delete Plan", callback_data=f"adm_del_plan_{pid}")
        )
        markup.add(InlineKeyboardButton("🔙 Back to Plans", callback_data="adm_plans"))

        text = (
            f"📋 *Plan Details*\n\n"
            f"🏷️ Name: {plan['label']}\n"
            f"📅 Days: `{plan['days']}`\n"
            f"💵 Price: `₹{plan['price']}`"
        )
        update_msg(text, markup)
        return

    if data.startswith("adm_edit_plan_"):
        pid = data.replace("adm_edit_plan_", "")
        set_admin_state({"action": "edit_plan", "plan_id": pid})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_plans"))
        update_msg(
            "✏️ *Edit Plan (Days & ₹)*\n\n"
            "Naya format bhejo: `Days Price [Optional Name]`\n"
            "Example 1: `7 79`\n"
            "Example 2: `30 199 👑 1 Month Offer`\n\n"
            "Cancel karne ke liye /cancel likhein.",
            markup
        )
        return

    if data.startswith("adm_del_plan_"):
        pid = data.replace("adm_del_plan_", "")
        plans = get_plans()
        if len(plans) <= 1:
            bot.send_message(chat_id, "⚠️ Kam se kam 1 plan hona zaroori hai!")
            return
        new_plans = [p for p in plans if p['id'] != pid]
        save_plans(new_plans)
        update_msg("🗑️ *Plan Delete Ho Gaya!*", admin_plans_markup())
        return

    if data == "adm_approve":
        set_admin_state({"action": "approve"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg(
            "✅ *Manual Approve User*\n\n"
            "Bhejo: `User_ID Days`\n"
            "Example: `123456789 30`\n\n"
            "Cancel ke liye /cancel likhein.",
            markup
        )
        return

    if data == "adm_unapprove":
        set_admin_state({"action": "unapprove"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg(
            "❌ *Unapprove User*\n\n"
            "User ka `User_ID` bhejo:\n"
            "Example: `123456789`\n\n"
            "Cancel ke liye /cancel likhein.",
            markup
        )
        return

    if data == "adm_short":
        set_admin_state({"action": "short"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg(
            "🔗 *Shorten Link*\n\n"
            "Original link paste karein:\n\n"
            "Cancel ke liye /cancel likhein.",
            markup
        )
        return

    if data == "adm_broadcast":
        set_admin_state({"action": "broadcast"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg(
            "📢 *Broadcast Message*\n\n"
            "Ab wo message (Text/Photo/Video) bhejo jo sabhi users ko bhejna hai:\n\n"
            "Cancel ke liye /cancel likhein.",
            markup
        )
        return

    if data == "adm_msgs":
        msgs = get_bot_messages()
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton("✏️ Edit Welcome Message", callback_data="adm_edit_welcome"),
            InlineKeyboardButton("✏️ Edit Lock/Prime Prompt", callback_data="adm_edit_lock"),
            InlineKeyboardButton("🔄 Reset Default Messages", callback_data="adm_reset_msgs"),
            InlineKeyboardButton("🔙 Back", callback_data="adm_home")
        )
        update_msg(
            f"⚙️ *Bot Messages Settings*\n\n"
            f"*Welcome Msg:*\n{msgs['welcome']}\n"
            f"*Lock Msg:*\n{msgs['lock']}",
            markup,
            parse_mode="Markdown"
        )
        return

    if data == "adm_edit_welcome":
        set_admin_state({"action": "edit_welcome"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_msgs"))
        update_msg(
            "✏️ Naya *Welcome Message* bhejo (jo `/start` par dikhega):",
            markup
        )
        return

    if data == "adm_edit_lock":
        set_admin_state({"action": "edit_lock"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_msgs"))
        update_msg(
            "✏️ Naya *Lock/Membership Prompt Message* bhejo (jo plans ke upar dikhega):",
            markup
        )
        return

    if data == "adm_reset_msgs":
        settings_col.delete_one({"_id": "messages"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_msgs"))
        update_msg("✅ *Default Messages Reset Ho Gaye!*", markup)
        return


# ---------------- EXISTING ADMIN COMMANDS ---------------- #

@bot.message_handler(
    commands=['stats'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def stats_handler(message):

    total_users = users_col.count_documents({})

    active_prime = users_col.count_documents({
        "expiry": {
            "$gt": datetime.now().timestamp()
        }
    })

    total_links = links_col.count_documents({})

    text = (
        f"📊 Bot Statistics\n\n"
        f"👤 Total Users: {total_users}\n"
        f"👑 Active Prime: {active_prime}\n"
        f"🔗 Total Links: {total_links}"
    )

    bot.reply_to(message, text)


@bot.message_handler(
    commands=['approve'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def manual_approve(message):

    try:

        args = message.text.split()

        if len(args) < 3:

            return bot.reply_to(
                message,
                "❌ Format: /approve User_ID Days"
            )

        target_id = int(args[1])

        days = int(args[2])

        expiry = int(
            (
                datetime.now() +
                timedelta(days=days)
            ).timestamp()
        )

        users_col.update_one(
            {"user_id": target_id},
            {"$set": {"expiry": expiry}},
            upsert=True
        )

        bot.send_message(
            target_id,
            f"✅ Congratulations!\nAdmin has activated your Prime for {days} days."
        )

        bot.reply_to(
            message,
            f"✅ User {target_id} approved for {days} days."
        )

    except Exception as e:

        bot.reply_to(
            message,
            f"⚠️ Error: {str(e)}"
        )


@bot.message_handler(
    commands=['unapprove', 'deactivate'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def deapprove_user(message):

    try:

        target_id = None

        if message.reply_to_message:

            target_id = message.reply_to_message.from_user.id

        else:

            args = message.text.split()

            if len(args) > 1:

                target_id = int(args[1])

        if target_id:

            users_col.update_one(
                {"user_id": target_id},
                {"$set": {"expiry": 0}}
            )

            bot.send_message(
                target_id,
                "❌ Your Prime membership has been revoked by Admin."
            )

            bot.reply_to(
                message,
                f"✅ User {target_id} ko Deapprove kar diya gaya hai."
            )

        else:

            bot.reply_to(
                message,
                "❌ Use: /unapprove 12345"
            )

    except Exception as e:

        bot.reply_to(
            message,
            f"⚠️ Error: {str(e)}"
        )


@bot.message_handler(
    commands=['broadcast'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def broadcast_msg(message):

    msg = bot.send_message(
        ADMIN_ID,
        "📢 Send the message you want to broadcast to ALL users:"
    )

    bot.register_next_step_handler(
        msg,
        start_broadcasting
    )


def start_broadcasting(message):

    count = 0

    for user in users_col.find({}):

        try:

            bot.copy_message(
                user['user_id'],
                ADMIN_ID,
                message.message_id
            )

            count += 1

            time.sleep(0.1)

        except:

            pass

    bot.send_message(
        ADMIN_ID,
        f"✅ Broadcast sent to {count} users."
    )


@bot.message_handler(
    commands=['short'],
    func=lambda m: m.from_user.id == ADMIN_ID
)
def short_link(message):

    msg = bot.reply_to(
        message,
        "🔗 Paste the original link to shorten:"
    )

    bot.register_next_step_handler(
        msg,
        save_link
    )


def save_link(message):

    file_id = str(uuid.uuid4())[:8].lower()

    links_col.insert_one({
        "file_id": file_id,
        "url": message.text
    })

    bot.send_message(
        ADMIN_ID,
        f"✅ Link Created!\n\nURL: https://t.me/{bot.get
