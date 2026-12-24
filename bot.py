bot.answer_callback_query(call.id)

order_id = call.data.replace('check_', '')

order = orders_col.find_one({
    "order_id": order_id
})

if not order:

    bot.send_message(
        call.message.chat.id,
        "❌ Order not found."
    )

    return

try:

    payment_link = razorpay_client.payment_link.fetch(order_id)

    if payment_link.get('status') == 'paid':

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
                call.message.chat.id,
                f"✅ Payment Successful!\n\n🍿 Your Content:\n{link_data['url']}",
                disable_web_page_preview=True
            )

        else:

            bot.send_message(
                call.message.chat.id,
                "✅ Payment Successful! Access granted."
            )

        orders_col.delete_one({
            "order_id": order_id
        })

        bot.send_message(
            ADMIN_ID,
            f"✅ Auto-Approved: User {order['user_id']}"
        )

        return

    bot.send_message(
        call.message.chat.id,
        "⏳ Payment pending.\nComplete payment first."
    )

except Exception as e:

    bot.send_message(
        call.message.chat.id,
        f"⚠️ Error: {str(e)}"
    )
