from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
    ChatMemberHandler,
)

TRX_ADDRESS = "TVguXEUPVsi7TWUM1f7Pj9UyTe9NinesPw"
QR_URL = "https://api.qrserver.com/v1/create-qr-code/?size=300x300&data=" + TRX_ADDRESS

# ---------- GLOBALS ----------
WELCOME_MESSAGES = {}   # chat_id -> welcome message ID
ONGOING_ESCROW = {}     # chat_id -> user_id (escrow işlemi başlatan)
ESCROW_STATE = {}
PENDING_ESCROWS = {}
TOKEN_AWAITING = {}


def make_escrow_id(chat_id: int, user_id: int) -> str:
    return f"escrow_{chat_id}_{user_id}"


# ---------- KOMİSYON FONKSİYONU ----------
def apply_commission(amount: float) -> float:
    """
    Girilen miktara 0.1, 0.2, 0.3 veya 0.4 ekler.
    Aynı miktar girildiğinde HER ZAMAN aynı ek uygulanır (deterministik).
    Örnek: 100 -> her zaman 100.3 | 50.5 -> her zaman 50.7
    """
    options = [0.1, 0.2, 0.3, 0.4]
    index = abs(hash(round(amount, 2))) % len(options)
    return round(amount + options[index], 2)


# ---------- ONAY YARDIMCI FONKSİYONLARI ----------

async def send_both_confirmed(context, chat_id, message_id, state, escrow_id):
    """Her iki taraf onayladığında çağrılır."""
    await context.bot.edit_message_text(
        chat_id=chat_id,
        message_id=message_id,
        text=(
            f"✅ Taraf Onayları Tamamlandı\n\n"
            f"👤 Alıcı: {state['buyer']} ✅\n"
            f"👤 Satıcı: {state['seller']} ✅"
        ),
        parse_mode="Markdown",
    )
    sent_token = await context.bot.send_message(
        chat_id=chat_id,
        text=(
            "✅ Taraf Onayları Tamamlandı\n\n"
            "📋 Token Seçimi\n\n"
            "💰 Lütfen işlem yapılacak kripto para birimini seçin:"
        ),
        reply_to_message_id=message_id,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("💰 TRX", callback_data=f"token_trx:{escrow_id}")],
            [InlineKeyboardButton("💵 USDT (TRC20)", callback_data=f"token_usdt:{escrow_id}")],
            [InlineKeyboardButton("💳 Tappin EscroWallet Bakiyemden Öde", callback_data=f"token_wallet:{escrow_id}")],
        ])
    )
    TOKEN_AWAITING[chat_id] = {
        "buyer_username": state["buyer"].lstrip("@").lower(),
        "coin": None,
        "token_message_id": sent_token.message_id,
    }
    PENDING_ESCROWS.pop(escrow_id, None)
    ESCROW_STATE.pop(chat_id, None)
    ONGOING_ESCROW.pop(chat_id, None)


async def send_partial_confirmed(context, chat_id, message_id, state, escrow_id, confirmer_is_seller):
    """Bir taraf onayladığında mesajı günceller."""
    status_line = (
        "✅ Satıcı onayı alındı. Alıcı onaylamalı."
        if confirmer_is_seller
        else "✅ Alıcı onayı alındı. Satıcı onaylamalı."
    )
    buyer_check  = " ✅" if state["buyer_confirmed"]  else ""
    seller_check = " ✅" if state["seller_confirmed"] else ""
    updated_text = (
        f"📋 Escrow Bilgileri:\n\n"
        f"👤 Alıcı: {state['buyer']}{buyer_check}\n"
        f"👤 Satıcı: {state['seller']}{seller_check}\n\n"
        f"{status_line}"
    )
    await context.bot.edit_message_text(
        chat_id=chat_id,
        message_id=message_id,
        text=updated_text,
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Onayla", callback_data=f"confirm_escrow:{escrow_id}")
        ]])
    )


async def process_confirmation(context, chat_id, username, state, escrow_id, reply_fn):
    buyer_name  = state["buyer"].lstrip("@").lower()
    seller_name = state["seller"].lstrip("@").lower()
    presser     = username.lower()
    is_seller = (presser == seller_name)
    is_buyer  = (presser == buyer_name)
    if not is_seller and not is_buyer:
        await reply_fn("❌ Sadece alıcı ve satıcı onaylayabilir!")
        return
    if is_seller and state["seller_confirmed"]:
        await reply_fn("✅ Satıcı onayınız zaten alındı.")
        return
    if is_buyer and state["buyer_confirmed"]:
        await reply_fn("✅ Alıcı onayınız zaten alındı.")
        return
    if is_seller:
        state["seller_confirmed"] = True
    if is_buyer:
        state["buyer_confirmed"] = True
    confirm_message_id = state.get("confirm_message_id")
    both_confirmed = state["seller_confirmed"] and state["buyer_confirmed"]
    if both_confirmed:
        await reply_fn("🎉 Her iki taraf da onayladı! Escrow başlatılıyor.")
        await send_both_confirmed(context, chat_id, confirm_message_id, state, escrow_id)
    else:
        await reply_fn("✅ Onayınız alındı! Diğer tarafın onayı bekleniyor.")
        await send_partial_confirmed(context, chat_id, confirm_message_id, state, escrow_id, is_seller)


# ---------- ANA MENÜ ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "👋 Hoş geldiniz!\n\n"
        "🔐 Tappin EscrowWallet\n\n"
        "Hem cüzdan hem escrow işlemleriniz için tek adres.\n\n"
        "💰 Cüzdan: TRX ve USDT yatırma, çekme, gönderme\n"
        "🤝 Escrow: Güvenli alım–satım, grup içi güvence\n\n"
        "Güvenli • Şeffaf • Kayıtlı\n\n"
        "Aşağıdakilerden birini seçin:"
    )
    keyboard = [
        [InlineKeyboardButton("💰 Wallete Git", callback_data="wallet")],
        [InlineKeyboardButton("📖 Escrow Nasıl Kullanılır", callback_data="escrow_info")],
    ]
    if update.message:
        await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))
    else:
        await update.callback_query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


# ---------- WALLET ----------
async def wallet_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    text = (
        f"Merhaba @{user.username or user.first_name}, Tappin EscrowWallet'e hoşgeldiniz.\n\n"
        "Bakiye Bilgileriniz\n"
        "💵 TRX: 0.000000 (0.00 TL)\n"
        "💵 USDT: 0.000000 (0.00 TL)\n\n\n"
        "Aşağıdaki işlemlerden birini seçebilirsiniz.\n\n"
        "💸 Bakiyeniz varsa paranızı istediğiniz adrese çekebilirsiniz: "
        "\"TRX Çek\" veya \"USDT Çek\" butonuna tıklayın."
    )
    keyboard = [
        [
            InlineKeyboardButton("📥 TRX Yatır", callback_data="deposit_trx"),
            InlineKeyboardButton("📥 USDT Yatır", callback_data="deposit_usdt"),
        ],
        [
            InlineKeyboardButton("💸 TRX Çek", callback_data="withdraw_trx"),
            InlineKeyboardButton("💸 USDT Çek", callback_data="withdraw_usdt"),
        ],
        [InlineKeyboardButton("◀️ Geri Dön", callback_data="back_to_start")],
    ]
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


# ---------- CALLBACKS ----------
async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    chat_id = query.message.chat.id
    user_id = query.from_user.id
    username = query.from_user.username or ""

    await query.answer()

    if data == "wallet":
        await wallet_menu(update, context)

    elif data == "deposit_trx":
        context.user_data["deposit"] = "TRX"
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "📥 TRX YATIR\n\n"
                "💰 Ne kadar TRX yatırmak istiyorsunuz?\n\n"
                "Rakam yazın (örn: 100 veya 50.5):"
            ),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Geri", callback_data="wallet")]])
        )

    elif data == "deposit_usdt":
        context.user_data["deposit"] = "USDT"
        await context.bot.send_message(
            chat_id=chat_id,
            text=(
                "📥 USDT YATIR\n\n"
                "💰 Ne kadar USDT yatırmak istiyorsunuz?\n\n"
                "Rakam yazın (örn: 100 veya 50.5):"
            ),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Geri", callback_data="wallet")]])
        )

    elif data == "withdraw_trx":
        await query.edit_message_text("❌ TRX bakiyeniz yetersiz! /bakiye ile kontrol edin.")

    elif data == "withdraw_usdt":
        await query.edit_message_text("❌ USDT bakiyeniz yetersiz! /bakiye ile kontrol edin.")

    elif data == "escrow_info":
        await query.edit_message_text(
            "📖 ESCROW NASIL KULLANILIR\n\n"
            "🔒 TAPPİN ESCROW – Güvenli • Şeffaf • Kayıtlı\n\n"
            "ℹ️ Bu bot yalnızca Telegram gruplarında çalışır.\n"
            "Özel mesajlar üzerinden escrow işlemi yapılmaz.\n\n"
            "────────────────────\n\n"
            "📋 Adımlar:\n\n"
            "➊ Alıcı ve satıcının bulunduğu bir Telegram grubu oluşturun\n\n"
            "➋ @tappin_escrowbot'u gruba ekleyin\n\n"
            "➌ Grup içinde /escrow komutunu girin\n\n"
            "➍ Tüm süreç grup içinde açık şekilde ilerler\n\n"
            "────────────────────\n\n"
            "🛡 Neden grup zorunlu?\n"
            "▪️ İşlemin her adımı herkese açıktır\n"
            "▪️ Tek taraflı müdahale mümkün değildir\n"
            "▪️ Tüm mesajlar kayıt altına alınır\n"
            "▪️ Anlaşmazlıklarda delil olarak kullanılır",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("◀️ Geri Dön", callback_data="back_to_start")]])
        )

    elif data == "back_to_start":
        context.user_data.clear()
        await start(update, context)

    # ---------- ESCROW START ----------
    elif data == "escrow_start":
        ongoing_user = ONGOING_ESCROW.get(chat_id)
        if ongoing_user:
            if ongoing_user == user_id:
                await query.answer("❌ Zaten başlatılmış bir escrow işleminiz var.", show_alert=True)
            else:
                await query.answer("❌ Başka bir kullanıcı escrow işlemi başlatıyor. Lütfen bekleyin veya /iptal ile iptal edin.", show_alert=True)
            return

        ONGOING_ESCROW[chat_id] = user_id
        reply_id = WELCOME_MESSAGES.get(chat_id)
        image_url = "https://ibb.co/FbKk93S9"

        sent = await context.bot.send_photo(
            chat_id=chat_id,
            photo=image_url,
            caption=(
                "🔐 ESCROW İŞLEMİ BAŞLATILIYOR\n\n"
                "📋 ALICI (parayı gönderecek olan kişi) Belirleme\n\n"
                "⚠️ Lütfen alıcı (parayı gönderecek olan kişi) olacak kişiyi @ ile yazın:\n\n"
                "📌 Örnek: @kullaniciadi\n\n"
                "🔴 ÖNEMLİ: Bu mesaja yanıt vermeniz gerekmektedir!"
            ),
            reply_to_message_id=reply_id
        )

        ESCROW_STATE[chat_id] = {
            "step": "awaiting_buyer",
            "initiator": user_id,
            "buyer": None,
            "seller": None,
            "escrow_id": None,
            "bot_message_id": sent.message_id,
            "confirm_message_id": None,
            "seller_confirmed": False,
            "buyer_confirmed": False,
        }

    # ---------- ESCROW ONAY BUTONU ----------
    elif data.startswith("confirm_escrow:"):
        escrow_id = data.split(":", 1)[1]
        target_chat_id = PENDING_ESCROWS.get(escrow_id)

        if not target_chat_id:
            await query.answer("❌ Bu escrow artık aktif değil.", show_alert=True)
            return

        state = ESCROW_STATE.get(target_chat_id)
        if not state or state.get("step") != "awaiting_confirmations":
            await query.answer("❌ Escrow bulunamadı.", show_alert=True)
            return

        if not username:
            await query.answer("❌ Kullanıcı adınız olmadan onay veremezsiniz.", show_alert=True)
            return

        buyer_name  = state["buyer"].lstrip("@").lower()
        seller_name = state["seller"].lstrip("@").lower()
        if username.lower() not in (buyer_name, seller_name):
            await query.answer("❌ Sadece alıcı ve satıcı bu butonu kullanabilir!", show_alert=True)
            return

        async def reply_fn(msg):
            await query.answer(msg, show_alert=True)

        await process_confirmation(context, target_chat_id, username, state, escrow_id, reply_fn)

    # ---------- TOKEN SEÇİMİ ----------
    elif data.startswith("token_trx:") or data.startswith("token_usdt:") or data.startswith("token_wallet:"):
        token_state = TOKEN_AWAITING.get(chat_id)

        if not token_state:
            await query.answer("❌ Bu işlem artık aktif değil.", show_alert=True)
            return

        if not username or username.lower() != token_state["buyer_username"]:
            return

        if data.startswith("token_trx:"):
            token_state["coin"] = "TRX"
            await query.edit_message_text(
                "✅ TRX seçildi.\n\n"
                "💰 Kaç TRX göndereceksiniz? Rakam yazın (örn: 100 veya 50.5):"
            )

        elif data.startswith("token_usdt:"):
            token_state["coin"] = "USDT"
            await query.edit_message_text(
                "✅ USDT seçildi.\n\n"
                "💰 Kaç USDT göndereceksiniz? Rakam yazın (örn: 100 veya 50.5):"
            )

        elif data.startswith("token_wallet:"):
            TOKEN_AWAITING.pop(chat_id, None)
            await query.edit_message_text(
                "❌ Bakiyeniz yetersiz. Önce yatırım yapın."
            )


# ---------- MİKTAR / ESCROW REPLY GİRİŞİ ----------
async def handle_amount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat.id
    user_id = update.message.from_user.id
    text = update.message.text.strip()

    # -------- TOKEN MİKTAR GİRİŞİ --------
    token_state = TOKEN_AWAITING.get(chat_id)
    if token_state and token_state.get("coin"):
        if not update.message.from_user.username or \
                update.message.from_user.username.lower() != token_state["buyer_username"]:
            return

        raw = text.replace(",", ".")
        try:
            amount = float(raw)
            if amount <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("❌ Geçersiz miktar. Rakam girin (örn: 100 veya 50.5):")
            return

        coin = token_state["coin"]
        TOKEN_AWAITING.pop(chat_id, None)

        # Komisyon uygula
        final_amount = apply_commission(amount)

        await update.message.reply_text(
            f"✅ Escrow Oluşturuldu\n\n"
            f"💰 Token: {coin}\n"
            f"💰 Tam olarak {final_amount} {coin} gönderin\n\n"
            f"⚠️ ÖNEMLİ: {final_amount} şeklinde göndermezseniz, 1 miktar bile az olursa ödemeniz onaylanmaz!\n\n"
            f"💵 Komisyon dahil toplam tutar: {final_amount} {coin}\n\n"
            f"📍 Escrow Adresi:\n`{TRX_ADDRESS}`\n\n"
            f"1️⃣ Bu adrese tam {final_amount} {coin} gönderin.\n"
            f"2️⃣ Ödeme gönderildi, onay birkaç dakika içinde gelecek.\n\n"
            f"⏰ Zaman Aşımı: 120 dakika",
            parse_mode="Markdown",
        )
        return

    # -------- ESCROW ADIM KONTROLÜ --------
    state = ESCROW_STATE.get(chat_id)
    if state and state["step"] in ("awaiting_buyer", "awaiting_seller"):
        reply = update.message.reply_to_message

        if user_id != state["initiator"]:
            return

        if not (reply and reply.message_id == state["bot_message_id"]):
            return

        if not text.startswith("@") or len(text) < 2:
            await update.message.reply_text(
                "❌ Geçersiz kullanıcı adı. Lütfen @ ile başlayan bir kullanıcı adı girin.\n"
                "📌 Örnek: @kullaniciadi"
            )
            return

        if state["step"] == "awaiting_buyer":
            state["buyer"] = text
            sent = await update.message.reply_text(
                f"✅ ALICI Belirlendi: {text}\n\n"
                "📋 SATICI Belirleme\n\n"
                "⚠️ Lütfen satıcı olacak kişiyi @ ile yazın:\n\n"
                "📌 Örnek: @kullaniciadi\n\n"
                "🔴 ÖNEMLİ: Bu mesaja yanıt vermeniz gerekmektedir!"
            )
            state["step"] = "awaiting_seller"
            state["bot_message_id"] = sent.message_id

        elif state["step"] == "awaiting_seller":
            state["seller"] = text
            escrow_id = make_escrow_id(chat_id, user_id)
            state["escrow_id"] = escrow_id
            state["step"] = "awaiting_confirmations"
            state["seller_confirmed"] = False
            state["buyer_confirmed"] = False
            PENDING_ESCROWS[escrow_id] = chat_id

            confirm_text = (
                f"✅ Taraflar Belirlendi\n\n"
                f"🔐 Escrow ID: `{escrow_id}`\n"
                f"👤 Alıcı: {state['buyer']}\n"
                f"👤 Satıcı: {state['seller']}\n\n"
                f"ℹ️ Bu buton, escrow işlemine katılımınızı onaylamanız içindir."
            )
            sent_confirm = await update.message.reply_text(
                confirm_text,
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅ Onayla", callback_data=f"confirm_escrow:{escrow_id}")
                ]])
            )
            state["confirm_message_id"] = sent_confirm.message_id

        return

    # -------- DEPOSIT MİKTAR GİRİŞİ --------
    if "deposit" not in context.user_data:
        return

    raw = text.replace(",", ".")
    try:
        amount = float(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text("❌ Geçersiz miktar. Rakam girin (örn: 100 veya 50.5):")
        return

    coin = context.user_data["deposit"]
    context.user_data.clear()

    # Komisyon uygula
    final_amount = apply_commission(amount)

    await update.message.reply_text(
        f"📥 {coin} YATIR\n\n"
        f"📍 Yatırım adresi:\n"
        f"{TRX_ADDRESS}\n\n"
        f"💰 BENZERSİZ MİKTAR – Tam olarak {final_amount} {coin} gönderin\n\n"
        f"⚠️ KRİTİK: Sadece {final_amount} miktarını gönderin. 0.1 bile fark olursa otomatik onay YAPILMAZ!\n\n"
        f"1️⃣ Bu adrese tam {final_amount} {coin} gönderin (başka miktar kabul edilmez).\n"
        "2️⃣ Ödeme gönderildi, onay birkaç dakika içinde otomatik gelecek.\n\n"
        "💡 QR kod ile göndermek için aşağıdaki butona tıklayın.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📱 QR kod", url=QR_URL),
                InlineKeyboardButton("◀️ Geri", callback_data="wallet")
            ]
        ])
    )


# ---------- /ONAY KOMUTU ----------
async def onay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Alıcı veya satıcı /onay yazarak escrow'u onaylayabilir."""
    await update.message.reply_text("❌ Ödeme henüz yapılmadı. Lütfen önce ödeme yapın.")

    # Yetkisiz kullanıcı erken engel
    buyer_name  = state["buyer"].lstrip("@").lower()
    seller_name = state["seller"].lstrip("@").lower()
    if username.lower() not in (buyer_name, seller_name):
        await update.message.reply_text("❌ Sadece alıcı ve satıcı onaylayabilir!")
        return

    escrow_id = state.get("escrow_id")

    async def reply_fn(msg):
        await update.message.reply_text(msg)

    await process_confirmation(context, chat_id, username, state, escrow_id, reply_fn)


# ---------- /BAKİYE KOMUTU ----------
async def bakiye(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.chat.type != "private":
        await update.message.reply_text("⚠️ /bakiye komutu yalnızca özel mesajlarda çalışır.")
        return

    user = update.message.from_user
    text = (
        f"Merhaba @{user.username or user.first_name}, Tappin EscrowWallet'e hoşgeldiniz.\n\n"
        "Bakiye Bilgileriniz\n"
        "💵 TRX: 0.000000 (0.00 TL)\n"
        "💵 USDT: 0.000000 (0.00 TL)\n\n\n"
        "Aşağıdaki işlemlerden birini seçebilirsiniz.\n\n"
        "💸 Bakiyeniz varsa paranızı istediğiniz adrese çekebilirsiniz: "
        "\"TRX Çek\" veya \"USDT Çek\" butonuna tıklayın."
    )
    keyboard = [
        [InlineKeyboardButton("📥 TRX Yatır", callback_data="deposit_trx"),
         InlineKeyboardButton("📥 USDT Yatır", callback_data="deposit_usdt")],
        [InlineKeyboardButton("💸 TRX Çek", callback_data="withdraw_trx"),
         InlineKeyboardButton("💸 USDT Çek", callback_data="withdraw_usdt")]
    ]
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


# ---------- /ESCROW KOMUTU ----------
async def escrow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat.id
    user_id = update.message.from_user.id

    if update.message.chat.type == "private":
        await update.message.reply_text(
            "❌ Bu komut sadece grup içinde kullanılabilir.\n\n"
            "📋 Escrow işlemi için:\n"
            "1️⃣ Bir Telegram grubu oluşturun\n"
            "2️⃣ @@tappin_escrowbot'u gruba ekleyin\n"
            "3️⃣ Grup içinde /escrow komutunu kullanın"
        )
        return

    if chat_id in ONGOING_ESCROW:
        await update.message.reply_text(
            "❌ Başka bir kullanıcı escrow işlemi başlatıyor. Lütfen bekleyin veya /iptal komutu ile iptal edin."
        )
        return

    ONGOING_ESCROW[chat_id] = user_id
    image_url = "https://ibb.co/FbKk93S9"

    sent = await context.bot.send_photo(
        chat_id=chat_id,
        photo=image_url,
        caption=(
            "🔐 ESCROW İŞLEMİ BAŞLATILIYOR\n\n"
            "📋 ALICI (parayı gönderecek olan kişi) Belirleme\n\n"
            "⚠️ Lütfen alıcı (parayı gönderecek olan kişi) olacak kişiyi @ ile yazın:\n\n"
            "📌 Örnek: @kullaniciadi\n\n"
            "🔴 ÖNEMLİ: Bu mesaja yanıt vermeniz gerekmektedir!"
        ),
        reply_to_message_id=update.message.message_id
    )

    ESCROW_STATE[chat_id] = {
        "step": "awaiting_buyer",
        "initiator": user_id,
        "buyer": None,
        "seller": None,
        "escrow_id": None,
        "bot_message_id": sent.message_id,
        "confirm_message_id": None,
        "seller_confirmed": False,
        "buyer_confirmed": False,
    }


# ---------- /IPTAL KOMUTU ----------
async def iptal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat.id
    user_id = update.message.from_user.id

    if ONGOING_ESCROW.get(chat_id) == user_id:
        state = ESCROW_STATE.get(chat_id)
        escrow_id = state.get("escrow_id") if state else None

        if escrow_id:
            PENDING_ESCROWS.pop(escrow_id, None)
            await update.message.reply_text(
                f"✅ Escrow iptal edildi!\n\n"
                f"📋 Escrow ID: `{escrow_id}`\n\n"
                f"Yeni bir escrow işlemi başlatabilirsiniz.",
                parse_mode="Markdown"
            )
        else:
            PENDING_ESCROWS.pop(escrow_id, None) if escrow_id else None
            await update.message.reply_text(
                "✅ Devam eden escrow başlatma işlemi iptal edildi.\n\n"
                "Yeni bir escrow işlemi başlatabilirsiniz."
            )

        ONGOING_ESCROW.pop(chat_id, None)
        ESCROW_STATE.pop(chat_id, None)
    else:
        await update.message.reply_text("❌ Bu grupta aktif escrow işlemi bulunamadı.")


# ---------- BOT GRUBA EKLENDİĞİNDE MESAJ ----------
async def welcome_bot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.my_chat_member.new_chat_member.status == "member":
        chat_id = update.my_chat_member.chat.id
        text = (
            "🔐 TAPPİN ESCROW BOT\n\n"
            "✅ Güvenli escrow işlemleri için hazırım!\n\n"
            "📋 ESCROW işlemini başlatmak için butona tıklayın veya /escrow komutunu kullanın.\n\n"
            "🛡️ Güvenli • Şeffaf • Kayıtlı\n\n"
            "📞 Destek: @ruinesbenn"
        )
        keyboard = [[InlineKeyboardButton("🔐 Escrow İşlemi Başlat", callback_data="escrow_start")]]
        message = await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        WELCOME_MESSAGES[chat_id] = message.message_id


# ---------- BOT ----------
app = ApplicationBuilder().token("8006754656:AAFND-IG1I_54qiPe4ZpQ3U4ZSmZtCZWx70").build()

app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("bakiye", bakiye))
app.add_handler(CommandHandler("escrow", escrow_cmd))
app.add_handler(CommandHandler("iptal", iptal))
app.add_handler(CommandHandler("onay", onay_cmd))

app.add_handler(CallbackQueryHandler(callbacks))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_amount))
app.add_handler(ChatMemberHandler(welcome_bot, chat_member_types=["my_chat_member"]))

print("Bot çalışıyor...")
app.run_polling()
