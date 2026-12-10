import os
import sqlite3
import logging
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
load_dotenv()

from telegram import Update, ReplyKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, filters
)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "bot.sqlite3")
MIN_WITHDRAW = int(os.getenv("MIN_WITHDRAW_VND", "20000"))
CHECKIN_REWARD = int(os.getenv("CHECKIN_REWARD_VND", "1000"))
REFERRAL_REWARD = int(os.getenv("REFERRAL_REWARD_VND", "5000"))
GAME_URL = os.getenv("GAME_URL", "").strip()

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO
)
log = logging.getLogger("code-reward-bot")

MENU = ReplyKeyboardMarkup(
    [
        ["💰 Số dư của tôi", "🎟 Đổi code"],
        ["💸 Rút tiền", "👥 Mời bạn bè"],
        ["🎁 Điểm danh", "📊 Thống kê bot"],
        ["🎮 Link game", "🏆 Top giới thiệu"],
    ],
    resize_keyboard=True
)

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            balance INTEGER NOT NULL DEFAULT 0,
            referred_by INTEGER,
            referral_paid INTEGER NOT NULL DEFAULT 0,
            last_checkin TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS codes (
            code TEXT PRIMARY KEY,
            reward INTEGER NOT NULL,
            max_uses INTEGER NOT NULL DEFAULT 1,
            used_count INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS redemptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            code TEXT NOT NULL,
            reward INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, code)
        );
        CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            payout_details TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            reviewed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """)
        con.commit()

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def money(n):
    return f"{int(n):,}".replace(",", ".") + " VND"

def is_admin(user_id):
    return user_id in ADMIN_IDS

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not u:
        return
    referrer = None
    if context.args:
        arg = context.args[0]
        if arg.startswith("ref_") and arg[4:].isdigit():
            candidate = int(arg[4:])
            if candidate != u.id:
                referrer = candidate

    with db() as con:
        row = con.execute("SELECT user_id FROM users WHERE user_id=?", (u.id,)).fetchone()
        if not row:
            con.execute(
                """INSERT INTO users(user_id, username, first_name, referred_by, created_at)
                   VALUES(?,?,?,?,?)""",
                (u.id, u.username or "", u.first_name or "", referrer, now_iso())
            )
            con.commit()
    await update.message.reply_text(
        "✨ Chào mừng bạn đến với ĐỔI CODE MAX789!\\n"
        "Chọn chức năng bên dưới để bắt đầu.\\n\\n"
        "Lưu ý: phần thưởng hiển thị là số dư trong bot; yêu cầu rút tiền sẽ được quản trị viên kiểm tra thủ công.",
        reply_markup=MENU
    )

async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        row = con.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
    bal = row["balance"] if row else 0
    await update.message.reply_text(f"💰 Số dư của bạn: {money(bal)}", reply_markup=MENU)

async def checkin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    now = datetime.now(timezone.utc)
    with db() as con:
        row = con.execute("SELECT last_checkin FROM users WHERE user_id=?", (uid,)).fetchone()
        if not row:
            await update.message.reply_text("Hãy bấm /start trước nhé.", reply_markup=MENU)
            return
        last = datetime.fromisoformat(row["last_checkin"]) if row["last_checkin"] else None
        if last and now - last < timedelta(hours=24):
            next_time = last + timedelta(hours=24)
            await update.message.reply_text(
                f"⏳ Bạn đã điểm danh rồi. Có thể điểm danh lại sau: {next_time.astimezone().strftime('%H:%M %d/%m/%Y')}.",
                reply_markup=MENU
            )
            return
        con.execute("UPDATE users SET balance=balance+?, last_checkin=? WHERE user_id=?",
                    (CHECKIN_REWARD, now.isoformat(), uid))
        con.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                    (uid, CHECKIN_REWARD, "Điểm danh", now_iso()))
        con.commit()
    await update.message.reply_text(
        f"🎉 Điểm danh thành công! Bạn nhận {money(CHECKIN_REWARD)}.",
        reply_markup=MENU
    )

async def invite(update: Update, context: ContextTypes.DEFAULT_TYPE):
    me = await context.bot.get_me()
    link = f"https://t.me/{me.username}?start=ref_{update.effective_user.id}"
    await update.message.reply_text(
        "👥 Link mời bạn bè của bạn:\\n"
        f"{link}\\n\\n"
        f"Thưởng giới thiệu: {money(REFERRAL_REWARD)} khi người được mời đổi code thành công lần đầu.",
        reply_markup=MENU,
        disable_web_page_preview=True
    )

async def redeem_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["state"] = "redeem"
    await update.message.reply_text("🎟 Gửi mã code bạn muốn đổi:", reply_markup=MENU)

async def withdraw_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        row = con.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
    bal = row["balance"] if row else 0
    if bal < MIN_WITHDRAW:
        await update.message.reply_text(
            f"❌ Chưa đủ điều kiện rút. Số dư: {money(bal)}. Tối thiểu: {money(MIN_WITHDRAW)}.",
            reply_markup=MENU
        )
        return
    context.user_data["state"] = "withdraw"
    await update.message.reply_text(
        f"💸 Bạn có {money(bal)}.\\n"
        "Nhập số tiền muốn rút và thông tin nhận tiền theo mẫu:\\n"
        "`20000 | Tên ngân hàng - Số tài khoản - Tên chủ tài khoản`\\n"
        "Quản trị viên sẽ kiểm tra và xử lý thủ công.",
        parse_mode="Markdown",
        reply_markup=MENU
    )

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as con:
        users = con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        balance_sum = con.execute("SELECT COALESCE(SUM(balance),0) n FROM users").fetchone()["n"]
        paid = con.execute("SELECT COALESCE(SUM(amount),0) n FROM withdrawals WHERE status='approved'").fetchone()["n"]
    await update.message.reply_text(
        "📊 Thống kê bot\\n"
        f"👥 Tổng người dùng: {users}\\n"
        f"💰 Tổng số dư: {money(balance_sum)}\\n"
        f"✅ Tổng tiền đã duyệt rút: {money(paid)}",
        reply_markup=MENU
    )

async def topref(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with db() as con:
        rows = con.execute("""
            SELECT u.user_id, u.username, COUNT(r.user_id) AS n
            FROM users u LEFT JOIN users r ON r.referred_by=u.user_id
            GROUP BY u.user_id ORDER BY n DESC LIMIT 10
        """).fetchall()
    lines = ["🏆 Top giới thiệu"]
    for i, row in enumerate(rows, 1):
        label = ("@" + row["username"]) if row["username"] else str(row["user_id"])
        lines.append(f"{i}. {label}: {row['n']} người")
    await update.message.reply_text("\\n".join(lines), reply_markup=MENU)

async def game_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if GAME_URL:
        await update.message.reply_text(f"🎮 Link game: {GAME_URL}", reply_markup=MENU, disable_web_page_preview=True)
    else:
        await update.message.reply_text("🎮 Admin chưa cấu hình link game. Vui lòng quay lại sau.", reply_markup=MENU)

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = (update.message.text or "").strip()
    uid = update.effective_user.id
    state = context.user_data.get("state")

    if msg == "💰 Số dư của tôi":
        return await balance(update, context)
    if msg == "🎟 Đổi code":
        return await redeem_prompt(update, context)
    if msg == "💸 Rút tiền":
        return await withdraw_prompt(update, context)
    if msg == "👥 Mời bạn bè":
        return await invite(update, context)
    if msg == "🎁 Điểm danh":
        return await checkin(update, context)
    if msg == "📊 Thống kê bot":
        return await stats(update, context)
    if msg == "🎮 Link game":
        return await game_link(update, context)
    if msg == "🏆 Top giới thiệu":
        return await topref(update, context)

    if state == "redeem":
        code = msg.upper()
        with db() as con:
            c = con.execute("SELECT * FROM codes WHERE code=? AND active=1", (code,)).fetchone()
            if not c:
                await update.message.reply_text("❌ Code không hợp lệ hoặc đã bị khóa.", reply_markup=MENU)
                return
            if c["used_count"] >= c["max_uses"]:
                await update.message.reply_text("❌ Code đã hết lượt sử dụng.", reply_markup=MENU)
                return
            try:
                con.execute("INSERT INTO redemptions(user_id,code,reward,created_at) VALUES(?,?,?,?)",
                            (uid, code, c["reward"], now_iso()))
            except sqlite3.IntegrityError:
                await update.message.reply_text("⚠️ Bạn đã sử dụng code này rồi.", reply_markup=MENU)
                return
            con.execute("UPDATE codes SET used_count=used_count+1 WHERE code=?", (code,))
            con.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (c["reward"], uid))
            con.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                        (uid, c["reward"], f"Đổi code {code}", now_iso()))
            # Referral bonus is paid once, only after the invitee's first successful redemption.
            user = con.execute("SELECT referred_by, referral_paid FROM users WHERE user_id=?", (uid,)).fetchone()
            if user and user["referred_by"] and not user["referral_paid"]:
                con.execute("UPDATE users SET balance=balance+? WHERE user_id=?",
                            (REFERRAL_REWARD, user["referred_by"]))
                con.execute("UPDATE users SET referral_paid=1 WHERE user_id=?", (uid,))
                con.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                            (user["referred_by"], REFERRAL_REWARD, f"Thưởng giới thiệu user {uid}", now_iso()))
            con.commit()
        context.user_data.pop("state", None)
        await update.message.reply_text(f"✅ Đổi code thành công! Bạn nhận {money(c['reward'])}.", reply_markup=MENU)
        return

    if state == "withdraw":
        try:
            amount_text, details = msg.split("|", 1)
            amount = int(amount_text.strip())
            details = details.strip()
            if amount < MIN_WITHDRAW or not details or len(details) < 8:
                raise ValueError()
        except ValueError:
            await update.message.reply_text(
                f"Định dạng chưa đúng. Ví dụ: `20000 | Vietcombank - 0123456789 - NGUYEN VAN A`",
                parse_mode="Markdown", reply_markup=MENU
            )
            return
        with db() as con:
            row = con.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row or row["balance"] < amount:
                await update.message.reply_text("❌ Số dư không đủ cho yêu cầu này.", reply_markup=MENU)
                return
            cur = con.execute(
                "INSERT INTO withdrawals(user_id,amount,payout_details,created_at) VALUES(?,?,?,?)",
                (uid, amount, details, now_iso())
            )
            wid = cur.lastrowid
            con.execute("UPDATE users SET balance=balance-? WHERE user_id=?", (amount, uid))
            con.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                        (uid, -amount, f"Giữ tiền chờ rút #{wid}", now_iso()))
            con.commit()
        context.user_data.pop("state", None)
        await update.message.reply_text(
            f"📨 Đã tạo yêu cầu rút #{wid} với số tiền {money(amount)}. Tiền đang được giữ chờ admin duyệt.",
            reply_markup=MENU
        )
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    admin_id,
                    f"🔔 Yêu cầu rút #{wid}\\nUser: {uid}\\nSố tiền: {money(amount)}\\nThông tin: {details}\\n"
                    f"Duyệt: /approve {wid}\\nTừ chối và hoàn số dư: /reject {wid}"
                )
            except Exception:
                log.exception("Could not notify admin %s", admin_id)
        return

    await update.message.reply_text("Chọn một chức năng trong menu nhé.", reply_markup=MENU)

async def addcode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) != 3:
        await update.message.reply_text("Dùng: /addcode CODE SO_TIEN SO_LUOT")
        return
    code, reward, uses = context.args[0].upper(), int(context.args[1]), int(context.args[2])
    if reward <= 0 or uses <= 0:
        await update.message.reply_text("Số tiền và số lượt phải lớn hơn 0.")
        return
    try:
        with db() as con:
            con.execute("INSERT INTO codes(code,reward,max_uses,created_at) VALUES(?,?,?,?)",
                        (code, reward, uses, now_iso()))
            con.commit()
        await update.message.reply_text(f"✅ Đã tạo code {code}: {money(reward)}, {uses} lượt.")
    except sqlite3.IntegrityError:
        await update.message.reply_text("Code đã tồn tại.")

async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    with db() as con:
        rows = con.execute("SELECT * FROM withdrawals WHERE status='pending' ORDER BY id").fetchall()
    if not rows:
        await update.message.reply_text("Không có yêu cầu rút đang chờ.")
        return
    for r in rows:
        await update.message.reply_text(
            f"Yêu cầu #{r['id']} | User {r['user_id']} | {money(r['amount'])}\\n"
            f"Thông tin: {r['payout_details']}\\n/approve {r['id']} hoặc /reject {r['id']}"
        )

async def review_withdrawal(update: Update, context: ContextTypes.DEFAULT_TYPE, approve: bool):
    if not is_admin(update.effective_user.id):
        return
    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.message.reply_text("Cú pháp: /approve ID hoặc /reject ID")
        return
    wid = int(context.args[0])
    with db() as con:
        r = con.execute("SELECT * FROM withdrawals WHERE id=?", (wid,)).fetchone()
        if not r or r["status"] != "pending":
            await update.message.reply_text("Không tìm thấy yêu cầu đang chờ.")
            return
        status = "approved" if approve else "rejected"
        con.execute("UPDATE withdrawals SET status=?, reviewed_at=? WHERE id=?",
                    (status, now_iso(), wid))
        if not approve:
            con.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (r["amount"], r["user_id"]))
            con.execute("INSERT INTO transactions(user_id,amount,reason,created_at) VALUES(?,?,?,?)",
                        (r["user_id"], r["amount"], f"Hoàn tiền yêu cầu rút #{wid}", now_iso()))
        con.commit()
    await update.message.reply_text(f"✅ Đã {'duyệt' if approve else 'từ chối và hoàn số dư'} yêu cầu #{wid}.")
    try:
        await context.bot.send_message(
            r["user_id"],
            f"Yêu cầu rút #{wid} đã {'được admin đánh dấu đã chuyển khoản.' if approve else 'bị từ chối; số dư đã được hoàn lại.'}"
        )
    except Exception:
        pass

async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await review_withdrawal(update, context, True)

async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await review_withdrawal(update, context, False)

async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    await stats(update, context)

def main():
    if not BOT_TOKEN:
        raise RuntimeError("Thiếu BOT_TOKEN trong file .env")
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("addcode", addcode))
    app.add_handler(CommandHandler("pending", pending))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("reject", reject))
    app.add_handler(CommandHandler("adminstats", admin_stats))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    log.info("Bot started")
    app.run_polling()

if __name__ == "__main__":
    main()
