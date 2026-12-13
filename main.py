import os
import sqlite3
import logging
from datetime import datetime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, filters
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8991047966"))
DB_PATH = os.getenv("DB_PATH", "max789.sqlite3")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
log = logging.getLogger(__name__)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
            created_at TEXT, balance INTEGER DEFAULT 0)""")
        c.execute("""CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
            description TEXT, status TEXT DEFAULT 'Mới',
            created_at TEXT)""")

def register_user(user):
    with db() as c:
        c.execute("""INSERT OR IGNORE INTO users
            (user_id, username, first_name, created_at)
            VALUES (?, ?, ?, ?)""",
            (user.id, user.username or "", user.first_name or "",
             datetime.now().isoformat(timespec="seconds")))
        c.execute("""UPDATE users SET username=?, first_name=? WHERE user_id=?""",
            (user.username or "", user.first_name or "", user.id))

def home_keyboard(is_admin=False):
    rows = [
        [InlineKeyboardButton("🛍 Dịch vụ", callback_data="services"),
         InlineKeyboardButton("👤 Tài khoản", callback_data="account")],
        [InlineKeyboardButton("💳 Nạp tiền", callback_data="deposit"),
         InlineKeyboardButton("📜 Lịch sử", callback_data="history")],
        [InlineKeyboardButton("🎁 Giới thiệu", callback_data="referral"),
         InlineKeyboardButton("🎧 Chăm sóc khách hàng", callback_data="support")],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton("👑 Quản trị Admin", callback_data="admin")])
    return InlineKeyboardMarkup(rows)

def main_reply_keyboard(is_admin=False):
    rows = [
        [KeyboardButton("🛒 Dịch Vụ"), KeyboardButton("💳 Nạp tiền")],
        [KeyboardButton("👤 Cá nhân"), KeyboardButton("👥 Giới thiệu")],
        [KeyboardButton("⚙️ Dịch Vụ Khác"), KeyboardButton("🎧 CSKH")],
        [KeyboardButton("🕒 Lịch sử")],
    ]
    if is_admin:
        rows.append([KeyboardButton("👑 Admin")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Menu chính", callback_data="home")]])


# Danh mục chọn nhiều mục: giao diện 3 cột theo mẫu người dùng gửi.
# Đây là luồng chọn danh mục/gửi yêu cầu hỗ trợ, không tự động tạo tài khoản
# hoặc thực hiện nhận khuyến mãi trên các nền tảng bên ngoài.
CATALOG_SITES = [
    "KE789", "AK168", "KS168", "JIN88", "QQ88", "V79",
    "E39", "ON68", "RR88", "XX88", "MM88", "G099",
    "NOHU", "MMOO", "789P", "TT88", "S8", "HI88",
    "SHBET", "F8BET", "789BET", "NEW88", "MB66", "8KBET",
    "U888", "ABC88", "88CLB", "J88", "SV66", "KK8"
]

def catalog_keyboard(selected):
    rows = []
    row = []
    for site in CATALOG_SITES:
        mark = "✅ " if site in selected else "🟩 "
        row.append(InlineKeyboardButton(mark + site, callback_data="site:" + site))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("✅ Xác nhận", callback_data="catalog_confirm")])
    rows.append([
        InlineKeyboardButton("⬅️ Quay lại", callback_data="services"),
        InlineKeyboardButton("🏠 Menu chính", callback_data="home")
    ])
    return InlineKeyboardMarkup(rows)

async def show_catalog(q, context):
    selected = context.user_data.setdefault("catalog_selected", [])
    selected_text = ", ".join(selected) if selected else "Chưa chọn mục nào"
    await q.edit_message_text(
        "⭐ Đã chọn: " + selected_text + "\\n\\n"
        "✨ Bấm chọn mục muốn thao tác, sau đó nhấn ✅ Xác nhận:",
        reply_markup=catalog_keyboard(selected)
    )

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    admin = user.id == ADMIN_ID
    text = (
        "👑 *HỆ THỐNG DỊCH VỤ TỰ ĐỘNG*\\n\\n"
        f"Xin chào {user.first_name or 'bạn'}!\\n"
        "Vui lòng chọn chức năng bên dưới."
    )
    await update.message.reply_text(
        text, reply_markup=main_reply_keyboard(admin), parse_mode="Markdown"
    )

async def show_home(q, user_id):
    await q.edit_message_text(
        "👑 *HỆ THỐNG DỊCH VỤ TỰ ĐỘNG*\\n\\nChọn chức năng bạn muốn sử dụng:",
        reply_markup=main_reply_keyboard(user_id == ADMIN_ID),
        parse_mode="Markdown"
    )

async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    register_user(q.from_user)
    data = q.data

    if data == "home":
        return await show_home(q, uid)

    if data == "services":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📝 Danh mục A", callback_data="catalog"),
             InlineKeyboardButton("🎁 Danh mục B", callback_data="catalog")],
            [InlineKeyboardButton("📦 Tạo yêu cầu hỗ trợ", callback_data="new_order")],
            [InlineKeyboardButton("⬅️ Menu chính", callback_data="home")]
        ])
        return await q.edit_message_text(
            "🛒 *HỆ THỐNG DỊCH VỤ*\\n\\nChọn danh mục bạn muốn xem:",
            reply_markup=kb, parse_mode="Markdown"
        )

    if data == "catalog":
        context.user_data["catalog_selected"] = []
        return await show_catalog(q, context)

    if data.startswith("site:"):
        site = data.split(":", 1)[1]
        selected = context.user_data.setdefault("catalog_selected", [])
        if site in selected:
            selected.remove(site)
        else:
            selected.append(site)
        return await show_catalog(q, context)

    if data == "catalog_confirm":
        selected = context.user_data.get("catalog_selected", [])
        if not selected:
            return await q.answer("Bạn chưa chọn mục nào.", show_alert=True)
        # Chỉ ghi nhận yêu cầu danh mục để Admin hỗ trợ thủ công.
        description = "Yêu cầu tư vấn danh mục: " + ", ".join(selected)
        with db() as c:
            cur = c.execute(
                "INSERT INTO orders(user_id, description, created_at) VALUES(?,?,?)",
                (uid, description, datetime.now().isoformat(timespec="seconds"))
            )
            order_id = cur.lastrowid
        try:
            await context.bot.send_message(
                ADMIN_ID,
                f"📥 YÊU CẦU DANH MỤC #{order_id}\\nUID: {uid}\\n{description}"
            )
        except Exception:
            log.exception("Không gửi được thông báo cho Admin")
        context.user_data["catalog_selected"] = []
        return await q.edit_message_text(
            f"✅ Đã ghi nhận yêu cầu tư vấn #{order_id}. Admin sẽ hỗ trợ bạn.",
            reply_markup=back_keyboard()
        )

    if data == "new_order":
        context.user_data["awaiting_order"] = True
        return await q.edit_message_text(
            "📦 Hãy gửi nội dung yêu cầu dịch vụ trong một tin nhắn.\\n"
            "Không gửi mật khẩu, mã OTP hoặc thông tin đăng nhập.",
            reply_markup=back_keyboard()
        )

    if data == "account":
        with db() as c:
            row = c.execute("SELECT balance, created_at FROM users WHERE user_id=?", (uid,)).fetchone()
        balance = row["balance"] if row else 0
        created = row["created_at"] if row else "—"
        return await q.edit_message_text(
            f"👤 *TÀI KHOẢN CỦA BẠN*\\n\\n🆔 ID: `{uid}`\\n💰 Số dư: {balance:,}đ\\n🗓 Ngày tham gia: {created}",
            reply_markup=back_keyboard(), parse_mode="Markdown"
        )

    if data == "deposit":
        return await q.edit_message_text(
            "💳 *NẠP TIỀN*\\n\\nChức năng thanh toán tự động chưa được cấu hình. "
            "Vui lòng liên hệ Admin để được hướng dẫn. Không chuyển khoản khi chưa nhận được thông tin xác nhận chính thức.",
            reply_markup=back_keyboard(), parse_mode="Markdown"
        )

    if data == "history":
        with db() as c:
            rows = c.execute(
                "SELECT id, description, status, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
                (uid,)
            ).fetchall()
        if not rows:
            body = "Bạn chưa có yêu cầu nào."
        else:
            body = "\\n\\n".join(
                f"#{r['id']} — {r['status']}\\n{r['description'][:180]}\\n{r['created_at']}"
                for r in rows
            )
        return await q.edit_message_text(
            "📜 *LỊCH SỬ YÊU CẦU*\\n\\n" + body,
            reply_markup=back_keyboard(), parse_mode="Markdown"
        )

    if data == "referral":
        me = await context.bot.get_me()
        link = f"https://t.me/{me.username}?start={uid}"
        return await q.edit_message_text(
            f"🎁 *GIỚI THIỆU BẠN BÈ*\\n\\nLink giới thiệu của bạn:\\n{link}\\n\\n"
            "Lưu ý: chương trình thưởng cần được Admin cấu hình trước khi áp dụng.",
            reply_markup=back_keyboard(), parse_mode="Markdown"
        )

    if data == "support":
        return await q.edit_message_text(
            "🎧 *CHĂM SÓC KHÁCH HÀNG*\\n\\nVui lòng nhắn nội dung cần hỗ trợ tại đây. Admin sẽ tiếp nhận.",
            reply_markup=back_keyboard(), parse_mode="Markdown"
        )

    if data == "admin":
        if uid != ADMIN_ID:
            return await q.edit_message_text("⛔ Bạn không có quyền truy cập.", reply_markup=back_keyboard())
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("👥 Tổng thành viên", callback_data="admin_users"),
             InlineKeyboardButton("📦 Yêu cầu mới", callback_data="admin_orders")],
            [InlineKeyboardButton("⬅️ Menu chính", callback_data="home")]
        ])
        return await q.edit_message_text("👑 *BẢNG QUẢN TRỊ ADMIN*", reply_markup=kb, parse_mode="Markdown")

    if data == "admin_users":
        if uid != ADMIN_ID:
            return await q.edit_message_text("⛔ Không có quyền.")
        with db() as c:
            count = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        return await q.edit_message_text(
            f"👥 Tổng số thành viên: {count}", reply_markup=back_keyboard()
        )

    if data == "admin_orders":
        if uid != ADMIN_ID:
            return await q.edit_message_text("⛔ Không có quyền.")
        with db() as c:
            rows = c.execute("SELECT id,user_id,description,status FROM orders ORDER BY id DESC LIMIT 10").fetchall()
        body = "\\n\\n".join(
            f"#{r['id']} | UID {r['user_id']} | {r['status']}\\n{r['description'][:160]}"
            for r in rows
        ) or "Chưa có yêu cầu."
        return await q.edit_message_text(body, reply_markup=back_keyboard())

async def text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    message = update.message.text or ""

    if message == "🛒 Dịch Vụ":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📦 Tạo yêu cầu dịch vụ", callback_data="new_order")],
            [InlineKeyboardButton("⬅️ Menu chính", callback_data="home")]
        ])
        await update.message.reply_text(
            "🛒 HỆ THỐNG DỊCH VỤ\\n\\nChọn tạo yêu cầu để gửi nội dung cần hỗ trợ.",
            reply_markup=kb
        )
        return
    if message == "💳 Nạp tiền":
        await update.message.reply_text(
            "💳 NẠP TIỀN\\n\\nThanh toán tự động chưa được cấu hình. Vui lòng liên hệ Admin."
        )
        return
    if message == "👤 Cá nhân":
        with db() as c:
            row = c.execute("SELECT balance, created_at FROM users WHERE user_id=?", (user.id,)).fetchone()
        await update.message.reply_text(
            f"👤 TÀI KHOẢN\\nID: {user.id}\\nSố dư: {row['balance'] if row else 0:,}đ\\nNgày tham gia: {row['created_at'] if row else '—'}"
        )
        return
    if message == "👥 Giới thiệu":
        me = await context.bot.get_me()
        await update.message.reply_text(f"🎁 Link giới thiệu của bạn:\\nhttps://t.me/{me.username}?start={user.id}")
        return
    if message == "⚙️ Dịch Vụ Khác":
        await update.message.reply_text("⚙️ DỊCH VỤ KHÁC\\n\\nChưa có dịch vụ bổ sung được cấu hình.")
        return
    if message == "🎧 CSKH":
        context.user_data["awaiting_order"] = True
        await update.message.reply_text("🎧 Gửi nội dung cần hỗ trợ. Không gửi mật khẩu hoặc mã OTP.")
        return
    if message == "🕒 Lịch sử":
        with db() as c:
            rows = c.execute(
                "SELECT id, description, status, created_at FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
                (user.id,)
            ).fetchall()
        body = "\\n\\n".join(
            f"#{r['id']} — {r['status']}\\n{r['description'][:160]}\\n{r['created_at']}" for r in rows
        ) or "Bạn chưa có yêu cầu nào."
        await update.message.reply_text("📜 LỊCH SỬ\\n\\n" + body)
        return
    if message == "👑 Admin" and user.id == ADMIN_ID:
        with db() as c:
            count = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            total_orders = c.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        await update.message.reply_text(f"👑 ADMIN\\nThành viên: {count}\\nYêu cầu: {total_orders}")
        return
    if context.user_data.get("awaiting_order"):
        context.user_data["awaiting_order"] = False
        with db() as c:
            cur = c.execute(
                "INSERT INTO orders(user_id, description, created_at) VALUES(?,?,?)",
                (user.id, message[:2000], datetime.now().isoformat(timespec="seconds"))
            )
            order_id = cur.lastrowid
        await update.message.reply_text(
            f"✅ Đã nhận yêu cầu #{order_id}. Admin sẽ xem xét và phản hồi.",
            reply_markup=home_keyboard(user.id == ADMIN_ID)
        )
        try:
            await context.bot.send_message(
                ADMIN_ID,
                f"📥 YÊU CẦU MỚI #{order_id}\\nTừ: {user.id} (@{user.username or 'không có'})\\n\\n{message[:3000]}"
            )
        except Exception:
            log.exception("Không gửi được thông báo cho Admin")
        return

    if user.id != ADMIN_ID:
        await update.message.reply_text(
            "Mình đã nhận tin nhắn. Chọn Chăm sóc khách hàng trong menu để gửi yêu cầu hỗ trợ.",
            reply_markup=home_keyboard(False)
        )
    else:
        await update.message.reply_text("Dùng /start để mở menu quản trị.")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Dùng /start để mở menu bot.")

def main():
    if not BOT_TOKEN:
        raise RuntimeError("Thiếu BOT_TOKEN. Hãy thêm biến BOT_TOKEN trong Railway Variables.")
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_message))
    log.info("HỆ THỐNG DỊCH VỤ TỰ ĐỘNG đang chạy...")
    app.run_polling()

if __name__ == "__main__":
    main()
