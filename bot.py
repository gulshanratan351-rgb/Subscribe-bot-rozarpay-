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
pending_col = db['pending_payments']
user_states_col = db['user_states']

razorpay_client = razorpay.Client(auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET))

DEFAULT_PLANS = [
    {"id": "p1", "label": "⚡ 2 Days", "days": 2, "price": 50, "usdt": 1},
    {"id": "p2", "label": "🔥 7 Days", "days": 7, "price": 99, "usdt": 1.5},
    {"id": "p3", "label": "👑 1 Month", "days": 30, "price": 249, "usdt": 3},
    {"id": "p4", "label": "💎 3 Months", "days": 90, "price": 649, "usdt": 8}
]
DEFAULT_LOCK_MSG = "🔒 Membership Required!\n\n✨ Upgrade to Prime and unlock premium content instantly.\n\n💳 Select your plan below:"
DEFAULT_WELCOME_MSG = "👋 Welcome to the Movie Bot!\n\n"

app = Flask(__name__)

def get_plans():
    doc = settings_col.find_one({"_id": "plans"})
    if not doc or not doc.get("list"):
        settings_col.update_one({"_id": "plans"}, {"$set": {"list": DEFAULT_PLANS}}, upsert=True)
        return DEFAULT_PLANS
    return doc["list"]

def save_plans(plans_list):
    settings_col.update_one({"_id": "plans"}, {"$set": {"list": plans_list}}, upsert=True)

def get_bot_messages():
    doc = settings_col.find_one({"_id": "messages"})
    if not doc:
        return {"welcome": DEFAULT_WELCOME_MSG, "lock": DEFAULT_LOCK_MSG}
    return {"welcome": doc.get("welcome", DEFAULT_WELCOME_MSG), "lock": doc.get("lock", DEFAULT_LOCK_MSG)}

def get_manual_pay_settings():
    doc = settings_col.find_one({"_id": "manual_pay"})
    if not doc:
        return {"binance": None, "binance_qr": None, "paypal": None, "usd_rate": 85.0}
    return {
        "binance": doc.get("binance"),
        "binance_qr": doc.get("binance_qr"),
        "paypal": doc.get("paypal"),
        "usd_rate": float(doc.get("usd_rate", 85.0))
    }

def inr_to_usd(inr_amount):
    rate = get_manual_pay_settings()["usd_rate"]
    return max(round(float(inr_amount) / rate, 2), 0.10)

def format_usdt(val):
    return f"{round(float(val), 2):g}"

def get_plan_usdt(plan):
    if plan.get("usdt") is not None:
        return format_usdt(plan["usdt"])
    return format_usdt(inr_to_usd(plan["price"]))

def set_admin_state(state_data):
    if state_data is None:
        settings_col.delete_one({"_id": "admin_state"})
    else:
        settings_col.update_one({"_id": "admin_state"}, {"$set": {"state": state_data}}, upsert=True)

def get_admin_state():
    doc = settings_col.find_one({"_id": "admin_state"})
    return doc.get("state") if doc else None

def set_user_state(uid, state_data):
    if state_data is None:
        user_states_col.delete_one({"user_id": uid})
    else:
        user_states_col.update_one({"user_id": uid}, {"$set": {"state": state_data}}, upsert=True)

def get_user_state(uid):
    doc = user_states_col.find_one({"user_id": uid})
    return doc.get("state") if doc else None

def format_days_from_mins(mins):
    mins = int(mins)
    return f"{mins // 1440} Days" if mins % 1440 == 0 else f"{round(mins / 1440, 2)} Days"

def is_prime(uid):
    user = users_col.find_one({"user_id": uid})
    return user and user.get('expiry', 0) > datetime.now().timestamp()

def get_expiry_date(timestamp):
    return datetime.fromtimestamp(timestamp).strftime('%d %b %Y, %I:%M %p')

def notify_admin_purchase(order, expiry, source):
    try:
        days_text = format_days_from_mins(order['mins'])
        price = order.get('price', 'N/A')
        uid = order['user_id']
        name = order.get('user_name') or "User"
        username = order.get('username')
        user_display = f"{name} (@{username})" if username else name
        msg = (
            f"💰 New Prime Purchase!\n\n"
            f"👤 User: {user_display}\n"
            f"🆔 User ID: {uid}\n"
            f"💵 Amount: ₹{price}\n"
            f"📅 Plan: {days_text}\n"
            f"⏳ Expiry: {get_expiry_date(expiry)}\n"
            f"⚡ Method: {source}"
        )
        bot.send_message(ADMIN_ID, msg)
    except Exception as e:
        print("Admin Notify Error:", e)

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
            order = orders_col.find_one_and_delete({"order_id": order_id})
            if order:
                expiry = int((datetime.now() + timedelta(minutes=int(order['mins']))).timestamp())
                users_col.update_one({"user_id": order['user_id']}, {"$set": {"expiry": expiry}}, upsert=True)
                link_data = links_col.find_one({"file_id": order['fid']})
                if link_data:
                    bot.send_message(order['user_id'], f"✅ Payment Successful!\n\n🍿 Your Content:\n{link_data['url']}", disable_web_page_preview=True)
                else:
                    bot.send_message(order['user_id'], "✅ Payment Successful! Access granted.")
                notify_admin_purchase(order, expiry, "Auto Webhook")
    except Exception as e:
        print("Webhook Error:", e)
    return "OK", 200

def admin_home_markup():
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("💳 Plans (Days, ₹ & USDT)", callback_data="adm_plans"),
        InlineKeyboardButton("🪙 Binance & PayPal", callback_data="adm_mpay")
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
        InlineKeyboardButton("📊 Bot Stats", callback_data="adm_stats"),
        InlineKeyboardButton("⚙️ Bot Messages", callback_data="adm_msgs")
    )
    markup.add(InlineKeyboardButton("❌ Close", callback_data="adm_close"))
    return markup

def admin_plans_markup():
    plans = get_plans()
    markup = InlineKeyboardMarkup(row_width=1)
    for p in plans:
        markup.add(InlineKeyboardButton(f"{p['label']} ({p['days']}d) — ₹{p['price']} | ${get_plan_usdt(p)}", callback_data=f"adm_plan_{p['id']}"))
    markup.add(
        InlineKeyboardButton("➕ Add New Plan", callback_data="adm_add_plan"),
        InlineKeyboardButton("🔄 Reset Default Plans", callback_data="adm_reset_plans")
    )
    markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_home"))
    return markup

@bot.message_handler(commands=['admin'], func=lambda m: m.from_user.id == ADMIN_ID)
def admin_panel_cmd(message):
    set_admin_state(None)
    set_user_state(ADMIN_ID, None)
    bot.send_message(message.chat.id, "🛠️ Admin Control Panel\n\nYahan se aap Plans (Days, ₹, USDT), Binance/PayPal aur baaki sabhi settings control kar sakte ho:", reply_markup=admin_home_markup())

@bot.message_handler(commands=['cancel'])
def cancel_cmd(message):
    uid = message.from_user.id
    if uid == ADMIN_ID:
        set_admin_state(None)
    set_user_state(uid, None)
    bot.reply_to(message, "❌ Action cancel kar diya gaya.")

@bot.callback_query_handler(func=lambda call: call.data.startswith('adm_') and call.from_user.id == ADMIN_ID)
def admin_callbacks(call):
    bot.answer_callback_query(call.id)
    data = call.data
    chat_id = call.message.chat.id
    msg_id = call.message.message_id

    def update_msg(text, markup=None):
        try:
            bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id, reply_markup=markup)
        except Exception as e:
            if "message is not modified" not in str(e).lower():
                bot.send_message(chat_id, text, reply_markup=markup)

    if data == "adm_close":
        set_admin_state(None)
        try:
            bot.delete_message(chat_id, msg_id)
        except Exception:
            pass
        return
    if data == "adm_home":
        set_admin_state(None)
        update_msg("🛠️ Admin Control Panel\n\nYahan se aap Plans (Days, ₹, USDT), Binance/PayPal aur baaki sabhi settings control kar sakte ho:", admin_home_markup())
        return
    if data == "adm_mpay":
        set_admin_state(None)
        mp = get_manual_pay_settings()
        b_status = mp['binance'] if mp['binance'] else "❌ Not Set"
        qr_status = "✅ Set" if mp.get('binance_qr') else "❌ Not Set"
        p_status = mp['paypal'] if mp['paypal'] else "❌ Not Set"
        markup = InlineKeyboardMarkup(row_width=2)
        markup.add(
            InlineKeyboardButton("🟡 Set Binance", callback_data="adm_set_binance"),
            InlineKeyboardButton("🅿️ Set PayPal", callback_data="adm_set_paypal")
        )
        markup.add(
            InlineKeyboardButton("🖼️ Set Binance QR", callback_data="adm_set_binance_qr"),
            InlineKeyboardButton("🗑️ Remove Binance QR", callback_data="adm_del_binance_qr")
        )
        markup.add(
            InlineKeyboardButton("🗑️ Remove Binance", callback_data="adm_del_binance"),
            InlineKeyboardButton("🗑️ Remove PayPal", callback_data="adm_del_paypal")
        )
        markup.add(InlineKeyboardButton("💱 Set Auto USD Rate (₹ per $1)", callback_data="adm_set_crate"))
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_home"))
        update_msg(f"🪙 Binance & PayPal Settings\n\n💱 Default USD Rate: ₹{mp['usd_rate']} = $1\n\n🟡 Binance Details:\n{b_status}\n🖼️ Binance QR: {qr_status}\n\n🅿️ PayPal Details:\n{p_status}", markup)
        return
    if data == "adm_set_binance":
        set_admin_state({"action": "set_binance"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg("🟡 Apni Binance payment details bhejo (Binance Pay ID ya USDT TRC20/BEP20 Address):\n\nExample:\nBinance Pay ID: 123456789\nUSDT (TRC20): TAbc...\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_set_binance_qr":
        set_admin_state({"action": "set_binance_qr"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg("🖼️ Apni Binance QR code image bhejo.\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_del_binance_qr":
        settings_col.update_one({"_id": "manual_pay"}, {"$unset": {"binance_qr": ""}}, upsert=True)
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_mpay"))
        update_msg("🗑️ Binance QR hata diya gaya!", markup)
        return
    if data == "adm_set_paypal":
        set_admin_state({"action": "set_paypal"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg("🅿️ Apni PayPal payment details bhejo (PayPal.me link ya PayPal Email):\n\nExample:\nhttps://paypal.me/yourname\nEmail: name@gmail.com\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_del_binance":
        settings_col.update_one({"_id": "manual_pay"}, {"$unset": {"binance": ""}}, upsert=True)
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_mpay"))
        update_msg("🗑️ Binance details hata di gayi!", markup)
        return
    if data == "adm_del_paypal":
        settings_col.update_one({"_id": "manual_pay"}, {"$unset": {"paypal": ""}}, upsert=True)
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_mpay"))
        update_msg("🗑️ PayPal details hata di gayi!", markup)
        return
    if data == "adm_set_crate":
        set_admin_state({"action": "set_crate"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg(f"💱 Naya USD Rate bhejo (abhi ₹{get_manual_pay_settings()['usd_rate']} = $1 hai):\nExample: 85 ya 88\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_stats":
        total_users = users_col.count_documents({})
        active_prime = users_col.count_documents({"expiry": {"$gt": datetime.now().timestamp()}})
        total_links = links_col.count_documents({})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_home"))
        update_msg(f"📊 Bot Statistics\n\n👤 Total Users: {total_users}\n👑 Active Prime: {active_prime}\n🔗 Total Links: {total_links}", markup)
        return
    if data == "adm_plans":
        set_admin_state(None)
        update_msg("💳 Prime Plans Settings (Days, ₹ & USDT)\n\nEdit ya delete karne ke liye kisi plan par click karein, ya naya plan add karein:", admin_plans_markup())
        return
    if data == "adm_reset_plans":
        save_plans(DEFAULT_PLANS)
        update_msg("✅ Default Plans Reset Ho Gaye!", admin_plans_markup())
        return
    if data == "adm_add_plan":
        set_admin_state({"action": "add_plan"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_plans"))
        update_msg("➕ Add New Plan\n\nFormat bhejo: Days ₹Price USDT [Optional Name]\nExample 1: 15 149 2\nExample 2: 30 249 3.5 👑 1 Month VIP\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data.startswith("adm_plan_"):
        pid = data.replace("adm_plan_", "")
        plan = next((p for p in get_plans() if p['id'] == pid), None)
        if not plan:
            update_msg("❌ Plan nahi mila.", admin_plans_markup())
            return
        markup = InlineKeyboardMarkup(row_width=2)
        markup.add(
            InlineKeyboardButton("✏️ Edit Days, ₹ & USDT", callback_data=f"adm_edit_plan_{pid}"),
            InlineKeyboardButton("🪙 Change Only USDT", callback_data=f"adm_edit_usdt_{pid}")
        )
        markup.add(
            InlineKeyboardButton("🗑️ Delete Plan", callback_data=f"adm_del_plan_{pid}"),
            InlineKeyboardButton("🔙 Back to Plans", callback_data="adm_plans")
        )
        update_msg(f"📋 Plan Details\n\n🏷️ Name: {plan['label']}\n📅 Days: {plan['days']}\n💵 Price (INR): ₹{plan['price']}\n🪙 Price (USDT): ${get_plan_usdt(plan)}", markup)
        return
    if data.startswith("adm_edit_plan_"):
        pid = data.replace("adm_edit_plan_", "")
        plan = next((p for p in get_plans() if p['id'] == pid), None)
        if not plan:
            update_msg("❌ Plan nahi mila.", admin_plans_markup())
            return
        set_admin_state({"action": "edit_plan", "plan_id": pid})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_plans"))
        update_msg(f"✏️ Edit Plan ({plan['label']})\n\nNaya format bhejo: Days ₹Price USDT [Optional Name]\nExample 1: 7 99 1.5\nExample 2: 30 199 2.5 👑 1 Month Offer\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data.startswith("adm_edit_usdt_"):
        pid = data.replace("adm_edit_usdt_", "")
        plan = next((p for p in get_plans() if p['id'] == pid), None)
        if not plan:
            update_msg("❌ Plan nahi mila.", admin_plans_markup())
            return
        set_admin_state({"action": "edit_usdt", "plan_id": pid})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data=f"adm_plan_{pid}"))
        update_msg(f"🪙 Change USDT Price ({plan['label']} — {plan['days']} Days)\n\nAbhi: ${get_plan_usdt(plan)}\nNaya USDT ($) amount bhejo (Example: 2 ya 1.5):\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data.startswith("adm_del_plan_"):
        pid = data.replace("adm_del_plan_", "")
        plans = get_plans()
        if len(plans) <= 1:
            bot.send_message(chat_id, "⚠️ Kam se kam 1 plan hona zaroori hai!")
            return
        save_plans([p for p in plans if p['id'] != pid])
        update_msg("🗑️ Plan Delete Ho Gaya!", admin_plans_markup())
        return
    if data == "adm_approve":
        set_admin_state({"action": "approve"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg("✅ Manual Approve User\n\nBhejo: User_ID Days\nExample: 123456789 30\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_unapprove":
        set_admin_state({"action": "unapprove"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg("❌ Unapprove User\n\nUser ka User_ID bhejo:\nExample: 123456789\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_short":
        set_admin_state({"action": "short"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg("🔗 Shorten Link\n\nOriginal link paste karein:\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_broadcast":
        set_admin_state({"action": "broadcast"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_home"))
        update_msg("📢 Broadcast Message\n\nAb wo message (Text/Photo/Video) bhejo jo sabhi users ko bhejna hai:\n\nCancel ke liye /cancel likhein.", markup)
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
        update_msg(f"⚙️ Bot Messages Settings\n\nWelcome Msg:\n{msgs['welcome']}\nLock Msg:\n{msgs['lock']}", markup)
        return
    if data == "adm_edit_welcome":
        set_admin_state({"action": "edit_welcome"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_msgs"))
        update_msg("✏️ Naya Welcome Message bhejo (jo /start par dikhega):", markup)
        return
    if data == "adm_edit_lock":
        set_admin_state({"action": "edit_lock"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_msgs"))
        update_msg("✏️ Naya Lock/Membership Prompt Message bhejo (jo plans ke upar dikhega):", markup)
        return
    if data == "adm_reset_msgs":
        settings_col.delete_one({"_id": "messages"})
        markup = InlineKeyboardMarkup()
        markup.add(Inline
