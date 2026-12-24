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
    # === PART 2 START ===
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
    bot.reply_to(message, "❌ Action cancelled.")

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
        qr_status = "✅ Uploaded" if mp['binance_qr'] else "❌ Not Set"
        p_status = mp['paypal'] if mp['paypal'] else "❌ Not Set"
        markup = InlineKeyboardMarkup(row_width=2)
        markup.add(
            InlineKeyboardButton("🟡 Set Binance ID", callback_data="adm_set_binance"),
            InlineKeyboardButton("🖼️ Set Binance QR", callback_data="adm_set_bqr")
        )
        markup.add(
            InlineKeyboardButton("🅿️ Set PayPal", callback_data="adm_set_paypal"),
            InlineKeyboardButton("💱 Set USD Rate", callback_data="adm_set_crate")
        )
        markup.add(
            InlineKeyboardButton("🗑️ Clear Binance", callback_data="adm_del_binance"),
            InlineKeyboardButton("🗑️ Clear PayPal", callback_data="adm_del_paypal")
        )
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_home"))
        update_msg(
            f"🪙 Binance & PayPal Settings\n\n"
            f"💱 Default USD Rate: ₹{mp['usd_rate']} = $1\n\n"
            f"🟡 Binance ID/Text:\n{b_status}\n"
            f"🖼️ Binance QR: {qr_status}\n\n"
            f"🅿️ PayPal Details:\n{p_status}",
            markup
        )
        return
    if data == "adm_set_binance":
        set_admin_state({"action": "set_binance"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg("🟡 Apni Binance ID / USDT Address bhejo (Text ya QR Photo caption ke saath):\n\nExample:\nBinance Pay ID: 123456789\nUSDT (TRC20): TAbc...\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_set_bqr":
        set_admin_state({"action": "set_bqr"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg("🖼️ Apna Binance QR Code Photo yahan bhejo:\n\n(Chaaho to caption me Binance ID bhi likh sakte ho)\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_set_paypal":
        set_admin_state({"action": "set_paypal"})
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Cancel", callback_data="adm_mpay"))
        update_msg("🅿️ Apni PayPal payment details bhejo (PayPal.me link ya PayPal Email):\n\nExample:\nhttps://paypal.me/yourname\nEmail: name@gmail.com\n\nCancel ke liye /cancel likhein.", markup)
        return
    if data == "adm_del_binance":
        settings_col.update_one({"_id": "manual_pay"}, {"$unset": {"binance": "", "binance_qr": ""}}, upsert=True)
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_mpay"))
        update_msg("🗑️ Binance ID aur QR dono hata diye gaye!", markup)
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
        markup.add(InlineKeyboardButton("🔙 Back", callback_data="adm_msgs"))
        update_msg("✅ Default Messages Reset Ho Gaye!", markup)
        return

@bot.message_handler(commands=['stats'], func=lambda m: m.from_user.id == ADMIN_ID)
def stats_handler(message):
    set_admin_state(None)
    total_users = users_col.count_documents({})
    active_prime = users_col.count_documents({"expiry": {"$gt": datetime.now().timestamp()}})
    total_links = links_col.count_documents({})
    bot.reply_to(message, f"📊 Bot Statistics\n\n👤 Total Users: {total_users}\n👑 Active Prime: {active_prime}\n🔗 Total Links: {total_links}")

@bot.message_handler(commands=['approve'], func=lambda m: m.from_user.id == ADMIN_ID)
def manual_approve(message):
    set_admin_state(None)
    try:
        args = message.text.split()
        if len(args) < 3:
            return bot.reply_to(message, "❌ Format: /approve User_ID Days")
        target_id, days = int(args[1]), int(args[2])
        expiry = int((datetime.now() + timedelta(days=days)).timestamp())
        users_col.update_one({"user_id": target_id}, {"$set": {"expiry": expiry}}, upsert=True)
        bot.send_message(target_id, f"✅ Congratulations!\nAdmin has activated your Prime for {days} days.")
        bot.reply_to(message, f"✅ User {target_id} approved for {days} days.")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Error: {str(e)}")

@bot.message_handler(commands=['unapprove', 'deactivate'], func=lambda m: m.from_user.id == ADMIN_ID)
def deapprove_user(message):
    set_admin_state(None)
    try:
        target_id = message.reply_to_message.from_user.id if message.reply_to_message else (int(message.text.split()[1]) if len(message.text.split()) > 1 else None)
        if target_id:
            users_col.update_one({"user_id": target_id}, {"$set": {"expiry": 0}})
            bot.send_message(target_id, "❌ Your Prime membership has been revoked by Admin.")
            bot.reply_to(message, f"✅ User {target_id} ko Deapprove kar diya gaya hai.")
        else:
            bot.reply_to(message, "❌ Use: /unapprove 12345")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Error: {str(e)}")

@bot.message_handler(commands=['broadcast'], func=lambda m: m.from_user.id == ADMIN_ID)
def broadcast_msg(message):
    set_admin_state(None)
    msg = bot.send_message(ADMIN_ID, "📢 Send the message you want to broadcast to ALL users:")
    bot.register_next_step_handler(msg, start_broadcasting)

def start_broadcasting(message):
    count = 0
    for user in users_col.find({}):
        try:
            bot.copy_message(user['user_id'], ADMIN_ID, message.message_id)
            count += 1
            time.sleep(0.1)
        except:
            pass
    bot.send_message(ADMIN_ID, f"✅ Broadcast sent to {count} users.")

@bot.message_handler(commands=['short'], func=lambda m: m.from_user.id == ADMIN_ID)
def short_link(message):
    set_admin_state(None)
    msg = bot.reply_to(message, "🔗 Paste the original link to shorten:")
    bot.register_next_step_handler(msg, save_link)

def save_link(message):
    file_id = str(uuid.uuid4())[:8].lower()
    links_col.insert_one({"file_id": file_id, "url": message.text})
    bot.send_message(ADMIN_ID, f"✅ Link Created!\n\nURL: https://t.me/{bot.get_me().username}?start=vid_{file_id}")
# === PART 2 END ===
    # === PART 3 START ===
@bot.message_handler(commands=['start'])
def handle_start(message):
    uid = message.from_user.id
    if uid == ADMIN_ID:
        set_admin_state(None)
    set_user_state(uid, None)
    users_col.update_one({"user_id": uid}, {"$setOnInsert": {"joined": datetime.now()}}, upsert=True)
    match = re.search(r'(?:vid_)?([a-zA-Z0-9]{8})', message.text)
    msgs = get_bot_messages()

    if match:
        fid = match.group(1)
        if is_prime(uid):
            link_data = links_col.find_one({"file_id": fid})
            if link_data:
                bot.send_message(uid, f"🍿 Your Content is Ready:\n\n{link_data['url']}", disable_web_page_preview=True)
            else:
                bot.send_message(uid, "❌ Link expired or removed.")
        else:
            plans = get_plans()
            markup = InlineKeyboardMarkup(row_width=2)
            buttons = [
                InlineKeyboardButton(
                    f"{p['label']} ₹{p['price']} | ${get_plan_usdt(p)}",
                    callback_data=f"plan_{fid}_{int(p['days']) * 1440}_{p['price']}_{get_plan_usdt(p)}"
                ) for p in plans
            ]
            markup.add(*buttons)
            bot.send_message(uid, msgs["lock"], reply_markup=markup)
    else:
        text = msgs["welcome"]
        if not text.endswith("\n"):
            text += "\n\n"
        if is_prime(uid):
            u = users_col.find_one({"user_id": uid})
            text += f"👑 Status: Prime User\n📅 Expiry: {get_expiry_date(u['expiry'])}"
        else:
            text += "👑 Status: Free User\nJoin Prime to access premium links."
        bot.send_message(uid, text)

@bot.message_handler(content_types=['text', 'photo', 'video', 'document', 'audio', 'voice', 'sticker', 'animation'], func=lambda m: m.from_user.id == ADMIN_ID and get_admin_state() is not None)
def handle_admin_input(message):
    state = get_admin_state()
    if not state:
        return
    action = state.get("action")

    if action == "broadcast":
        set_admin_state(None)
        start_broadcasting(message)
        return

    if action == "set_bqr":
        if message.content_type == 'photo':
            update_data = {"binance_qr": message.photo[-1].file_id}
            if message.caption:
                update_data["binance"] = message.caption
            settings_col.update_one({"_id": "manual_pay"}, {"$set": update_data}, upsert=True)
            set_admin_state(None)
            bot.send_message(ADMIN_ID, "✅ Binance QR Code save ho gaya!", reply_markup=admin_home_markup())
        else:
            bot.reply_to(message, "🖼️ Please Binance QR Code ki Photo bhejein (ya /cancel karein).")
        return

    if action == "set_binance":
        if message.content_type == 'photo':
            update_data = {"binance_qr": message.photo[-1].file_id}
            if message.caption:
                update_data["binance"] = message.caption
            settings_col.update_one({"_id": "manual_pay"}, {"$set": update_data}, upsert=True)
            set_admin_state(None)
            bot.send_message(ADMIN_ID, "✅ Binance QR aur details save ho gayi!", reply_markup=admin_home_markup())
            return

    if not message.text:
        bot.reply_to(message, "❌ Please text bhejein ya /cancel karein.")
        return
    if message.text.startswith('/'):
        bot.reply_to(message, "⚠️ Pehle current action complete karein ya /cancel bhejein.")
        return

    text = message.text.strip()

    if action == "set_binance":
        settings_col.update_one({"_id": "manual_pay"}, {"$set": {"binance": message.text}}, upsert=True)
        set_admin_state(None)
        bot.send_message(ADMIN_ID, "✅ Binance details save ho gayi!", reply_markup=admin_home_markup())
        return

    if action == "set_paypal":
        settings_col.update_one({"_id": "manual_pay"}, {"$set": {"paypal": message.text}}, upsert=True)
        set_admin_state(None)
        bot.send_message(ADMIN_ID, "✅ PayPal details save ho gayi!", reply_markup=admin_home_markup())
        return

    if action == "set_crate":
        try:
            rate = float(text)
            if rate <= 0:
                raise ValueError()
            settings_col.update_one({"_id": "manual_pay"}, {"$set": {"usd_rate": rate}}, upsert=True)
            set_admin_state(None)
            bot.send_message(ADMIN_ID, f"✅ USD Rate Update Ho Gaya: ₹{rate} = $1", reply_markup=admin_home_markup())
        except Exception:
            bot.reply_to(message, "❌ Valid number bhejo (e.g. 85).")
        return

    if action == "edit_usdt":
        try:
            usdt_val = round(float(text), 2)
            if usdt_val <= 0:
                raise ValueError()
            pid = state.get("plan_id")
            plans = get_plans()
            for p in plans:
                if p['id'] == pid:
                    p['usdt'] = usdt_val
                    break
            save_plans(plans)
            set_admin_state(None)
            bot.send_message(ADMIN_ID, f"✅ Plan ka USDT Price update hokar ${format_usdt(usdt_val)} ho gaya!", reply_markup=admin_plans_markup())
        except Exception:
            bot.reply_to(message, "❌ Valid USDT number bhejo (e.g. 2 ya 1.5).")
        return

    if action in ("add_plan", "edit_plan"):
        parts = text.split(maxsplit=3)
        if len(parts) < 2:
            bot.reply_to(message, "❌ Galat format! Aise bhejo: Days ₹Price USDT (e.g. 7 99 1.5)")
            return
        try:
            days, price = int(parts[0]), int(parts[1])
            if days <= 0 or price <= 0:
                raise ValueError()
        except Exception:
            bot.reply_to(message, "❌ Days aur Price valid number hone chahiye (e.g. 7 99 1.5).")
            return

        usdt_val = inr_to_usd(price)
        label = f"⭐ {days} Days"
        if len(parts) >= 3:
            try:
                parsed_usdt = round(float(parts[2]), 2)
                if parsed_usdt <= 0:
                    raise ValueError()
                usdt_val = parsed_usdt
                if len(parts) > 3:
                    label = parts[3].strip()
            except Exception:
                label = " ".join(parts[2:]).strip()

        plans = get_plans()
        if action == "add_plan":
            plans.append({"id": str(uuid.uuid4())[:6], "label": label, "days": days, "price": price, "usdt": usdt_val})
            save_plans(plans)
            set_admin_state(None)
            bot.send_message(ADMIN_ID, f"✅ Naya Plan Add Ho Gaya!\n\n🏷️ {label}\n📅 {days} Days\n💵 ₹{price} | ${format_usdt(usdt_val)} USDT", reply_markup=admin_plans_markup())
        else:
            pid = state.get("plan_id")
            for p in plans:
                if p['id'] == pid:
                    p['days'], p['price'], p['usdt'], p['label'] = days, price, usdt_val, label
                    break
            save_plans(plans)
            set_admin_state(None)
            bot.send_message(ADMIN_ID, f"✅ Plan Update Ho Gaya!\n\n🏷️ {label}\n📅 {days} Days\n💵 ₹{price} | ${format_usdt(usdt_val)} USDT", reply_markup=admin_plans_markup())
        return

    if action == "approve":
        parts = text.split()
        if len(parts) < 2:
            bot.reply_to(message, "❌ Format: User_ID Days (e.g. 123456789 30)")
            return
        try:
            target_id, days = int(parts[0]), int(parts[1])
            expiry = int((datetime.now() + timedelta(days=days)).timestamp())
            users_col.update_one({"user_id": target_id}, {"$set": {"expiry": expiry}}, upsert=True)
            set_admin_state(None)
            try:
                bot.send_message(target_id, f"✅ Congratulations!\nAdmin has activated your Prime for {days} days.")
            except Exception:
                pass
            bot.send_message(ADMIN_ID, f"✅ User {target_id} approved for {days} days.", reply_markup=admin_home_markup())
        except Exception as e:
            bot.reply_to(message, f"⚠️ Error: {str(e)}")
        return

    if action == "unapprove":
        try:
            target_id = int(text)
            users_col.update_one({"user_id": target_id}, {"$set": {"expiry": 0}})
            set_admin_state(None)
            try:
                bot.send_message(target_id, "❌ Your Prime membership has been revoked by Admin.")
            except Exception:
                pass
            bot.send_message(ADMIN_ID, f"✅ User {target_id} ko Deapprove kar diya gaya hai.", reply_markup=admin_home_markup())
        except Exception as e:
            bot.reply_to(message, f"⚠️ Error: {str(e)}")
        return

    if action == "short":
        set_admin_state(None)
        save_link(message)
        return

    if action == "edit_welcome":
        settings_col.update_one({"_id": "messages"}, {"$set": {"welcome": message.text}}, upsert=True)
        set_admin_state(None)
        bot.send_message(ADMIN_ID, "✅ Welcome message update ho gaya!", reply_markup=admin_home_markup())
        return

    if action == "edit_lock":
        settings_col.update_one({"_id": "messages"}, {"$set": {"lock": message.text}}, upsert=True)
        set_admin_state(None)
        bot.send_message(ADMIN_ID, "✅ Lock message update ho gaya!", reply_markup=admin_home_markup())
        return

@bot.message_handler(content_types=['photo', 'document', 'text'], func=lambda m: get_user_state(m.from_user.id) is not None)
def handle_user_screenshot(message):
    uid = message.from_user.id
    state = get_user_state(uid)
    if not state or state.get("action") != "awaiting_ss":
        return

    is_photo = message.content_type == 'photo'
    is_img_doc = message.content_type == 'document' and message.document.mime_type and message.document.mime_type.startswith('image/')

    if not is_photo and not is_img_doc:
        bot.reply_to(message, "📸 Please send a valid Screenshot (Photo) of your payment, or send /cancel to cancel.")
        return

    set_user_state(uid, None)
    req_id = str(uuid.uuid4())[:8]
    method = state['method']
    fid = state['fid']
    mins = state['mins']
    price = state['price']
    usd_price = state['usd_price']
    name = message.from_user.first_name or "User"
    username = message.from_user.username
    user_display = f"{name} (@{username})" if username else name

    pending_col.insert_one({
        "req_id": req_id,
        "user_id": uid,
        "user_name": name,
        "username": username,
        "method": method,
        "fid": fid,
        "mins": mins,
        "price": price,
        "usd_price": usd_price,
        "status": "pending",
        "created_at": datetime.now()
    })

    days_text = format_days_from_mins(mins)
    caption = (
        f"📩 New {method} Payment Screenshot!\n\n"
        f"👤 User: {user_display}\n"
        f"🆔 User ID: {uid}\n"
        f"💳 Method: {method}\n"
        f"💵 Amount: ${usd_price} USDT (₹{price})\n"
        f"📅 Plan: {days_text}"
    )
    if message.caption:
        caption += f"\n📝 Note: {message.caption}"

    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("✅ Approve", callback_data=f"mapp_{req_id}"),
        InlineKeyboardButton("❌ Unapprove", callback_data=f"mrej_{req_id}")
    )

    if is_photo:
        bot.send_photo(ADMIN_ID, message.photo[-1].file_id, caption=caption, reply_markup=markup)
    else:
        bot.send_document(ADMIN_ID, message.document.file_id, caption=caption, reply_markup=markup)

    bot.reply_to(message, "✅ Your payment screenshot has been sent to the Admin!\n⏳ Please wait while your payment is verified. You will receive access shortly.")

@bot.callback_query_handler(func=lambda call: (call.data.startswith('mapp_') or call.data.startswith('mrej_')) and call.from_user.id == ADMIN_ID)
def handle_manual_decision(call):
    bot.answer_callback_query(call.id)
    action, req_id = call.data.split('_', 1)
    req = pending_col.find_one({"req_id": req_id})
    if not req:
        return bot.send_message(ADMIN_ID, "❌ Request record not found.")

    days_text = format_days_from_mins(req['mins'])
    base_caption = call.message.caption or f"User: {req['user_id']} | {req['method']} | ${req['usd_price']}"
    base_caption = base_caption.split("\n\n📌 Status:")[0]

    if action == "mapp":
        if req.get("status") == "approved":
            return
        expiry = int((datetime.now() + timedelta(minutes=int(req['mins']))).timestamp())
        users_col.update_one({"user_id": req['user_id']}, {"$set": {"expiry": expiry}}, upsert=True)
        pending_col.update_one({"req_id": req_id}, {"$set": {"status": "approved"}})

        link_data = links_col.find_one({"file_id": req['fid']})
        if link_data:
            bot.send_message(req['user_id'], f"✅ {req['method']} Payment Approved!\n👑 Your Prime membership is now active for {days_text}.\n\n🍿 Your Content:\n{link_data['url']}", disable_web_page_preview=True)
        else:
            bot.send_message(req['user_id'], f"✅ {req['method']} Payment Approved!\n👑 Your Prime membership is now active for {days_text}.")

        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("❌ Unapprove (Revoke Prime)", callback_data=f"mrej_{req_id}"))
        new_cap = f"{base_caption}\n\n📌 Status: ✅ APPROVED ({get_expiry_date(expiry)})"
        try:
            bot.edit_message_caption(caption=new_cap, chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=markup)
        except Exception:
            bot.send_message(ADMIN_ID, f"✅ User {req['user_id']} Approved!")

    elif action == "mrej":
        if req.get("status") == "rejected":
            return
        was_approved = req.get("status") == "approved"
        pending_col.update_one({"req_id": req_id}, {"$set": {"status": "rejected"}})
        if was_approved:
            users_col.update_one({"user_id": req['user_id']}, {"$set": {"expiry": 0}})
            bot.send_message(req['user_id'], "❌ Your Prime membership has been revoked by the Admin.")
        else:
            bot.send_message(req['user_id'], f"❌ Your {req['method']} payment screenshot was not approved by the Admin. Please try again or contact support.")

        new_cap = f"{base_caption}\n\n📌 Status: ❌ UNAPPROVED / REJECTED"
        try:
            bot.edit_message_caption(caption=new_cap, chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=None)
        except Exception:
            bot.send_message(ADMIN_ID, f"❌ User {req['user_id']} Unapproved!")

@bot.callback_query_handler(func=lambda call: call.data.startswith('plan_'))
def choose_payment_method(call):
    bot.answer_callback_query(call.id)
    parts = call.data.split('_')
    fid, mins, price = parts[1], parts[2], parts[3]
    usd_price = parts[4] if len(parts) > 4 else str(inr_to_usd(price))

    mp = get_manual_pay_settings()
    has_binance = bool(mp['binance'] or mp['binance_qr'])
    has_paypal = bool(mp['paypal'])

    if not has_binance and not has_paypal:
        call.data = f"pay_{fid}_{mins}_{price}"
        create_razorpay_link(call)
        return

    days_text = format_days_from_mins(mins)
    markup = InlineKeyboardMarkup(row_width=1)
    markup.add(InlineKeyboardButton(f"💳 Pay ₹{price} (UPI / Card - Instant)", callback_data=f"pay_{fid}_{mins}_{price}"))
    if has_binance:
        markup.add(InlineKeyboardButton(f"🟡 Pay ${usd_price} USDT (Binance)", callback_data=f"mpay_binance_{fid}_{mins}_{price}_{usd_price}"))
    if has_paypal:
        markup.add(InlineKeyboardButton(f"🅿️ Pay ${usd_price} USD (PayPal)", callback_data=f"mpay_paypal_{fid}_{mins}_{price}_{usd_price}"))
    bot.send_message(
        call.message.chat.id,
        f"💳 Select Payment Method\n\n📅 Plan: {days_text}\n💵 Indian Price: ₹{price}\n🌐 International Price: ${usd_price} USDT",
        reply_markup=markup
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith('mpay_'))
def start_manual_payment(call):
    bot.answer_callback_query(call.id)
    parts = call.data.split('_')
    method_key, fid, mins, price = parts[1], parts[2], parts[3], parts[4]
    usd_price = parts[5] if len(parts) > 5 else str(inr_to_usd(price))

    mp = get_manual_pay_settings()
    details = mp.get(method_key)
    qr_file_id = mp.get("binance_qr") if method_key == "binance" else None

    if not details and not qr_file_id:
        return bot.send_message(call.message.chat.id, "❌ This payment method is currently unavailable.")

    method_name = "Binance" if method_key == "binance" else "PayPal"
    days_text = format_days_from_mins(mins)

    set_user_state(call.from_user.id, {
        "action": "awaiting_ss",
        "method": method_name,
        "fid": fid,
        "mins": mins,
        "price": price,
        "usd_price": usd_price
    })

    icon = "🟡" if method_key == "binance" else "🅿️"
    unit = "USDT" if method_key == "binance" else "USD"
    info_block = f"\n\n📋 Payment Info:\n{details}" if details else ""

    msg_text = (
        f"{icon} {method_name} Payment Details\n\n"
        f"📅 Plan: {days_text}\n"
        f"💵 Amount to Pay: ${usd_price} {unit}"
        f"{info_block}\n\n"
        f"📸 After completing your payment, please send a Screenshot here for verification.\n"
        f"(Send /cancel to cancel)"
    )

    if qr_file_id:
        bot.send_photo(call.message.chat.id, qr_file_id, caption=msg_text[:1024])
    else:
        bot.send_message(call.message.chat.id, msg_text, disable_web_page_preview=True)

@bot.callback_query_handler(func=lambda call: call.data.startswith('pay_'))
def create_razorpay_link(call):
    bot.answer_callback_query(call.id)
    try:
        _, fid, mins, price = call.data.split('_')
        uid = call.from_user.id
        payment_link = razorpay_client.payment_link.create({
            "amount": int(price) * 100,
            "currency": "INR",
            "accept_partial": False,
            "description": f"Prime Membership ₹{price}",
            "customer": {"name": call.from_user.first_name or "Telegram User"},
            "notify": {"sms": False, "email": False},
            "reminder_enable": True,
            "notes": {"user_id": str(uid), "fid": fid, "mins": mins, "price": price}
        })
        orders_col.insert_one({
            "order_id": payment_link['id'],
            "user_id": uid,
            "user_name": call.from_user.first_name or "User",
            "username": call.from_user.username,
            "fid": fid,
            "mins": mins,
            "price": price,
            "created_at": datetime.now()
        })
        pay_url = payment_link['short_url']
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("💳 Pay Now", url=pay_url))
        markup.add(InlineKeyboardButton("✅ Check Payment", callback_data=f"check_{payment_link['id']}"))
        bot.send_message(call.message.chat.id, f"💰 Plan Amount: ₹{price}\n\nClick below to pay:\n{pay_url}\n\nPayment ke baad ✅ Check Payment dabao.", reply_markup=markup, disable_web_page_preview=True)
    except Exception as e:
        bot.send_message(call.message.chat.id, f"⚠️ Error: {str(e)}")
        bot.send_message(ADMIN_ID, f"Payment Error: {str(e)}")

@bot.callback_query_handler(func=lambda call: call.data.startswith('check_'))
def check_payment(call):
    bot.answer_callback_query(call.id)
    order_id = call.data.replace('check_', '')
    order = orders_col.find_one({"order_id": order_id})
    if not order:
        bot.send_message(call.message.chat.id, "❌ Order not found.")
        return
    try:
        payment_link = razorpay_client.payment_link.fetch(order_id)
        if payment_link.get('status') == 'paid':
            order = orders_col.find_one_and_delete({"order_id": order_id})
            if not order:
                return
            expiry = int((datetime.now() + timedelta(minutes=int(order['mins']))).timestamp())
            users_col.update_one({"user_id": order['user_id']}, {"$set": {"expiry": expiry}}, upsert=True)
            link_data = links_col.find_one({"file_id": order['fid']})
            if link_data:
                bot.send_message(call.message.chat.id, f"✅ Payment Successful!\n\n🍿 Your Content:\n{link_data['url']}", disable_web_page_preview=True)
            else:
                bot.send_message(call.message.chat.id, "✅ Payment Successful! Access granted.")
            notify_admin_purchase(order, expiry, "Check Payment Button")
            return
        bot.send_message(call.message.chat.id, "⏳ Payment pending.\nComplete payment first.")
    except Exception as e:
        bot.send_message(call.message.chat.id, f"⚠️ Error: {str(e)}")

if __name__ == '__main__':
    bot.remove_webhook()
    time.sleep(1)
    bot.set_webhook(url=f"{WEBHOOK_URL}/{BOT_TOKEN}")
    app.run(host='0.0.0.0', port=int(os.environ.get("PORT", 5000)))
