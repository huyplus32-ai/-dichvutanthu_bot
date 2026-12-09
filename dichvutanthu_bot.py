# -*- coding: utf-8 -*-
import os
import sqlite3
import time
import requests
import html
import io
import json
import re
import secrets
import hmac
import threading
from contextlib import contextmanager
from pathlib import Path
from flask import Flask, request, jsonify
from datetime import datetime, timezone, timedelta
try:
    import cairosvg
except ImportError:
    cairosvg = None
from urllib.parse import urlencode
WEBHOOK_APP = Flask(__name__)
TOKEN = os.getenv('BOT_TOKEN', '').strip()
API = f'https://api.telegram.org/bot{TOKEN}/' if TOKEN else ''
try:
    ADMIN_ID = int(os.getenv('ADMIN_ID', '0'))
except (TypeError, ValueError):
    ADMIN_ID = 0
if not TOKEN or ADMIN_ID <= 0:
    raise RuntimeError('Thiếu cấu hình bắt buộc: BOT_TOKEN và ADMIN_ID. Hãy đặt biến môi trường trước khi chạy bot.')
SUPPORT_GROUP_URL = 'https://t.me/khuyenmai100knha'
BANK_ACCOUNT = os.getenv('BANK_ACCOUNT', '')
BANK_OWNER = os.getenv('BANK_OWNER', '')
DB = os.getenv('DB_PATH', str(Path(__file__).resolve().with_name('shop.db')))
SEPAY_WEBHOOK_KEY = os.getenv('SEPAY_WEBHOOK_KEY', '')



def api(method, data):
    """Call Telegram Bot API and preserve its useful error description.

    Telegram commonly returns HTTP 400 with a JSON body containing `description`.
    Parse that body BEFORE raising for HTTP status so send() can safely retry a
    compatible inline keyboard when newer button fields are rejected.
    """
    response = requests.post(API + method, json=data, timeout=40)
    try:
        result = response.json()
    except ValueError:
        response.raise_for_status()
        raise RuntimeError(f'Telegram returned a non-JSON response (HTTP {response.status_code})')
    if not response.ok or not result.get('ok'):
        description = result.get('description') or f'HTTP {response.status_code}'
        raise RuntimeError(description)
    return result


def get_premium_emojis():
    with db() as c:
        return dict(c.execute('SELECT symbol, emoji_id FROM premium_emojis').fetchall())


def format_vip(text):
    """Escape user content and render configured animated Telegram custom emoji."""
    emojis = get_premium_emojis()
    symbols = sorted(emojis, key=len, reverse=True)
    output = []
    for line_number, line in enumerate(text.split('\n')):
        parts = []
        i = 0
        while i < len(line):
            symbol = next((x for x in symbols if line.startswith(x, i)), None)
            if symbol:
                parts.append(f'<tg-emoji emoji-id="{html.escape(emojis[symbol], quote=True)}">{html.escape(symbol)}</tg-emoji>')
                i += len(symbol)
            else:
                parts.append(html.escape(line[i]))
                i += 1
        rendered = ''.join(parts)
        if line_number == 0 and line.strip():
            rendered = '<b>' + rendered + '</b>'
        output.append(rendered)
    return '\n'.join(output)


# Telegram Bot API 9.4+ supports colored buttons and custom emoji icons.
# Only remove a leading ordinary emoji WHEN its custom icon is installed.
BUTTON_COLORS = {
    'products': 'success', 'deposit': 'success', 'deposit_custom': 'success',
    'balance': 'success', 'history': 'success', 'profile': 'success',
    'guide': 'success', 'menu': 'primary', 'deposit_cancel': 'danger',
    'code_import': 'success', 'game_catalog': 'success', 'proxy_catalog': 'success',
}


def premium_buttons(buttons):
    """Build styled buttons without displaying ordinary + animated emoji twice."""
    emojis = get_premium_emojis()
    result = []
    for row in buttons:
        new_row = []
        for button in row:
            item = dict(button)
            label = item.get('text', '')
            action = item.get('callback_data', '')
            style = item.get('style') or BUTTON_COLORS.get(action)
            if not style:
                if action.startswith(('buy_', 'approve_', 'deposit_paid_')):
                    style = 'success'
                elif action.startswith(('reject_', 'broadcast_cancel_')):
                    style = 'danger'
                elif item.get('url'):
                    style = 'primary'
                else:
                    style = 'success'
            item['style'] = style
            for symbol in sorted(emojis, key=len, reverse=True):
                if label.startswith(symbol):
                    item['icon_custom_emoji_id'] = emojis[symbol]
                    # Avoid two visible emojis: icon + original in button text.
                    item['text'] = label[len(symbol):].lstrip() or label
                    break
            new_row.append(item)
        result.append(new_row)
    return result


def fallback_buttons(buttons):
    """Compatibility with older Telegram Bot API versions or missing permissions."""
    return [[{k: v for k, v in btn.items() if k not in ('icon_custom_emoji_id', 'style')}
             for btn in row] for row in buttons]


def send(chat, text, buttons=None):
    """Send a message, gracefully degrading fancy buttons to standard buttons.

    A failed inline keyboard must not prevent /start or other menus from being
    delivered. The final text-only retry is reserved for markup-related errors.
    """
    base = {'chat_id': chat, 'text': format_vip(text), 'parse_mode': 'HTML'}
    if not buttons:
        # Persistent customer menu: Telegram displays this keyboard below the input box.
        base['reply_markup'] = {
            'keyboard': [
                [{'text': '👑 Tài khoản'}, {'text': '🛍️ Mua hàng'}],
                [{'text': '🧾 Lịch sử mua'}, {'text': '💰 Nạp tiền'}],
                [{'text': '📚 Hướng dẫn'}, {'text': '🎧 Hỗ trợ'}],
                [{'text': '📣 Nhóm & Kênh'}]
            ],
            'resize_keyboard': True,
            'is_persistent': True,
            'input_field_placeholder': 'Chọn chức năng bên dưới...'
        }
        return api('sendMessage', base)

    # First try the configured premium/custom-styled buttons.
    enhanced = dict(base)
    enhanced['reply_markup'] = {'inline_keyboard': premium_buttons(buttons)}
    try:
        return api('sendMessage', enhanced)
    except RuntimeError as first_error:
        error = str(first_error).lower()
        markup_error = any(token in error for token in (
            'button', 'keyboard', 'reply_markup', 'icon_custom_emoji_id',
            'custom emoji', 'style', "can't parse", 'cannot parse'
        ))
        if not markup_error:
            raise

    # Retry with ordinary Telegram inline buttons (no style/custom emoji fields).
    standard = dict(base)
    standard['reply_markup'] = {'inline_keyboard': fallback_buttons(buttons)}
    try:
        return api('sendMessage', standard)
    except RuntimeError as second_error:
        second_text = str(second_error).lower()
        if not any(token in second_text for token in ('button', 'keyboard', 'reply_markup', "can't parse", 'cannot parse')):
            raise
        # Last resort: show the menu text even if this Bot API rejects inline markup.
        return api('sendMessage', base)



def send_acc_file(chat, product_id, codes):
    """Send all purchased account records as one UTF-8 text document."""
    filename = f'ACC_ID{product_id}_{int(time.time())}.txt'
    # Keep stored account lines exactly as entered, one record per line.
    body = ('\n'.join(str(code) for code in codes) + '\n').encode('utf-8')
    document = io.BytesIO(body)
    document.name = filename
    response = requests.post(
        API + 'sendDocument',
        data={'chat_id': str(chat),
              'caption': '\u0110\u00e3 giao ' + str(len(codes)) + ' ACC trong file .txt'},
        files={'document': (filename, document, 'text/plain; charset=utf-8')},
        timeout=60,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get('ok'):
        raise RuntimeError(result.get('description', 'Telegram sendDocument error'))
    return result

def extract_custom_emoji(message):
    """Find first real custom emoji in a Telegram message or replied message."""
    for source in (message.get('reply_to_message'), message):
        if not source:
            continue
        for entity in source.get('entities', []):
            if entity.get('type') == 'custom_emoji' and entity.get('custom_emoji_id'):
                return str(entity['custom_emoji_id'])
    return None


def set_premium_emoji(chat, uid, text, message):
    if uid != ADMIN_ID or chat != uid:
        send(chat, '\u274c Ch\u1ec9 admin \u0111\u01b0\u1ee3c c\u00e0i emoji trong chat ri\u00eang.')
        return
    names = {'gold': '\U0001f451', 'sparkle': '\u2728', 'success': '\U0001f389'}
    parts = text.split(maxsplit=1)
    if len(parts) == 1 or parts[1].lower() in ('help', '?'):
        send(chat, '\U0001f48e C\u00c0I PREMIUM CHO M\u1eccI EMOJI\n1. G\u1eedi m\u1ed9t emoji Premium \u0111\u1ed9ng v\u00e0o chat n\u00e0y.\n2. Nh\u1ea5n gi\u1eef v\u00e0 ch\u1ecdn Tr\u1ea3 l\u1eddi.\n3. G\u1eedi /setemoji auto \u0111\u1ec3 l\u1ea5y bi\u1ec3u t\u01b0\u1ee3ng t\u01b0\u01a1ng \u1ee9ng, ho\u1eb7c /setemoji \U0001f4b0 \u0111\u1ec3 g\u00e1n cho k\u00fd hi\u1ec7u \U0001f4b0.\n\nL\u1eb7p l\u1ea1i v\u1edbi \U0001f451 \u2728 \U0001f48e \U0001f4b0 \U0001f4b3 \U0001f4dc \U0001f6cd\ufe0f \U0001f4e6 \U0001f389 \U0001f4e2 \u2705 \u274c ...\nC\u00f3 th\u1ec3 d\u00f9ng /setemoji gold, sparkle, success nh\u01b0 tr\u01b0\u1edbc.\nG\u00f5 /premium \u0111\u1ec3 xem c\u00e1c emoji \u0111\u00e3 c\u00e0i.')
        return
    emoji_id = extract_custom_emoji(message)
    if not emoji_id:
        send(chat, '\u274c H\u00e3y tr\u1ea3 l\u1eddi (Reply) m\u1ed9t tin nh\u1eafn ch\u1ee9a emoji Premium \u0111\u1ed9ng, r\u1ed3i g\u1eedi /setemoji auto ho\u1eb7c /setemoji \U0001f4b0.')
        return
    try:
        stickers = api('getCustomEmojiStickers', {'custom_emoji_ids': [emoji_id]})['result']
        if not stickers or not (stickers[0].get('is_animated') or stickers[0].get('is_video')):
            send(chat, '\u26a0\ufe0f \u0110\u00e2y kh\u00f4ng ph\u1ea3i emoji Premium chuy\u1ec3n \u0111\u1ed9ng.')
            return
    except Exception as exc:
        print('Emoji verification failed:', repr(exc), flush=True)
        send(chat, '\u274c Kh\u00f4ng x\u00e1c minh \u0111\u01b0\u1ee3c emoji n\u00e0y.')
        return
    requested = parts[1].strip()
    if requested.lower() == 'auto':
        symbol = stickers[0].get('emoji', '')
        if not symbol:
            send(chat, '\u274c Kh\u00f4ng x\u00e1c \u0111\u1ecbnh \u0111\u01b0\u1ee3c k\u00fd hi\u1ec7u. H\u00e3y d\u00f9ng /setemoji \U0001f451 ho\u1eb7c emoji mong mu\u1ed1n.')
            return
    else:
        symbol = names.get(requested.lower(), requested)
    if len(symbol) > 12 or ' ' in symbol or symbol.startswith('/'):
        send(chat, '\u274c H\u00e3y nh\u1eadp m\u1ed9t emoji c\u1ee5 th\u1ec3, v\u00ed d\u1ee5 /setemoji \U0001f4e6.')
        return
    with db() as c:
        c.execute('INSERT OR REPLACE INTO premium_emojis(symbol,emoji_id) VALUES (?,?)', (symbol, emoji_id))
    send(chat, f'\u2705 \u0110\u00e3 c\u00e0i Premium \u0111\u1ed9ng cho {symbol}! D\u00f9ng /start \u0111\u1ec3 xem.')


def list_premium(chat, uid):
    if uid != ADMIN_ID or chat != uid:
        send(chat, '\u274c Ch\u1ec9 admin c\u00f3 quy\u1ec1n xem c\u00e0i \u0111\u1eb7t n\u00e0y.')
        return
    emojis = get_premium_emojis()
    text = '\U0001f48e DANH S\u00c1CH PREMIUM \u0110\u00c3 C\u00c0I\n' + (' '.join(emojis.keys()) if emojis else 'Ch\u01b0a c\u00e0i emoji n\u00e0o.')
    send(chat, text + '\n\nReply m\u1ed9t emoji \u0111\u1ed9ng v\u00e0 g\u1eedi /setemoji auto \u0111\u1ec3 th\u00eam.')


def show_keyboard(chat):
    """Hide the old reply keyboard while keeping the inline menu."""
    return api('sendMessage', {
        'chat_id': chat,
        'text': '\u2705 \u0110\u00e3 \u1ea9n menu d\u01b0\u1edbi b\u00e0n ph\u00edm. H\u00e3y d\u00f9ng menu ph\u00eda tr\u00ean.',
        'reply_markup': {'remove_keyboard': True},
    })


@contextmanager
def db():
    """SQLite unit of work: commit/rollback and ALWAYS close the connection."""
    db_path = Path(DB).expanduser()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = None
    try:
        conn.execute('PRAGMA busy_timeout=30000')
        conn.execute('PRAGMA foreign_keys=ON')
        # WAL improves reader/writer coexistence; gracefully keep the DB usable
        # on filesystems that do not support it.
        try:
            conn.execute('PRAGMA journal_mode=WAL')
        except sqlite3.DatabaseError:
            pass
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def backup_database():
    """Create one daily SQLite backup before applying additive migrations."""
    db_path = Path(DB).expanduser()
    if not db_path.exists() or db_path.stat().st_size == 0:
        return None
    backup_path = db_path.with_name(db_path.stem + '.backup-' + datetime.now().strftime('%Y%m%d') + db_path.suffix)
    if backup_path.exists():
        return str(backup_path)
    source = sqlite3.connect(str(db_path), timeout=30)
    target = sqlite3.connect(str(backup_path), timeout=30)
    try:
        source.backup(target)
        target.commit()
    finally:
        target.close()
        source.close()
    return str(backup_path)


def init():
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS premium_emojis (symbol TEXT PRIMARY KEY, emoji_id TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, balance INTEGER NOT NULL DEFAULT 0)')
        c.execute('CREATE TABLE IF NOT EXISTS user_activity (user_id INTEGER PRIMARY KEY, last_active INTEGER NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS deposit_inputs (user_id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS quantity_inputs (user_id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, created_at INTEGER NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS purchase_receipts (chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, PRIMARY KEY(chat_id, message_id))')
        c.execute('CREATE TABLE IF NOT EXISTS products (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, price INTEGER NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS proxy_products (product_id INTEGER PRIMARY KEY, FOREIGN KEY(product_id) REFERENCES products(id))')
        c.execute('CREATE TABLE IF NOT EXISTS proxy_expirations (code_id INTEGER PRIMARY KEY, expires_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS codes (id INTEGER PRIMARY KEY AUTOINCREMENT, product_id INTEGER NOT NULL, code TEXT NOT NULL, sold INTEGER NOT NULL DEFAULT 0)')
        c.execute('''CREATE TABLE IF NOT EXISTS deposits (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL, reviewed_at INTEGER)''')
        c.execute('''CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL, code_id INTEGER NOT NULL UNIQUE,
            price INTEGER NOT NULL, created_at INTEGER NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS manual_credits (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            amount INTEGER NOT NULL, created_at INTEGER NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS broadcast_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, message TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft', created_at INTEGER NOT NULL,
            finished_at INTEGER)''')
        c.execute('''CREATE TABLE IF NOT EXISTS broadcast_deliveries (
            job_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            status TEXT NOT NULL, PRIMARY KEY(job_id, user_id))''')
        c.execute('CREATE TABLE IF NOT EXISTS broadcast_optouts (user_id INTEGER PRIMARY KEY)')
        # Additive migration: preserve every existing broadcast and shop record.
        broadcast_cols = {r[1] for r in c.execute('PRAGMA table_info(broadcast_jobs)')}
        if 'photo_file_id' not in broadcast_cols:
            c.execute('ALTER TABLE broadcast_jobs ADD COLUMN photo_file_id TEXT')
        c.execute('''CREATE TABLE IF NOT EXISTS broadcast_inputs (
            admin_id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL)''')
        # Independent game-code inventory. Existing product codes and orders remain intact.
        c.execute('''CREATE TABLE IF NOT EXISTS game_import_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_key TEXT NOT NULL,
            code TEXT NOT NULL,
            imported_at INTEGER NOT NULL,
            UNIQUE(game_key, code))''')
        c.execute('''CREATE TABLE IF NOT EXISTS game_import_sessions (
            admin_id INTEGER PRIMARY KEY,
            game_key TEXT NOT NULL,
            created_at INTEGER NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS game_prices (
            game_key TEXT PRIMARY KEY, price INTEGER NOT NULL CHECK(price > 0))''')
        c.execute('''CREATE TABLE IF NOT EXISTS game_order_inputs (
            user_id INTEGER PRIMARY KEY, game_key TEXT NOT NULL, created_at INTEGER NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS game_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            game_key TEXT NOT NULL, accounts TEXT NOT NULL, quantity INTEGER NOT NULL,
            unit_price INTEGER NOT NULL, total INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL,
            reviewed_at INTEGER, delivered_codes TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS game_code_deliveries (
            code_id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL,
            FOREIGN KEY(order_id) REFERENCES game_orders(id))''')
        c.execute('''CREATE TABLE IF NOT EXISTS game_delivery_sessions (
            admin_id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, created_at INTEGER NOT NULL)''')
        # Migration is additive: leave all existing game orders and wallet balances unchanged.
        existing_game_columns = {r[1] for r in c.execute('PRAGMA table_info(game_orders)')}
        if 'charged' not in existing_game_columns:
            c.execute('ALTER TABLE game_orders ADD COLUMN charged INTEGER NOT NULL DEFAULT 0')
        if 'public_code' not in existing_game_columns:
            c.execute('ALTER TABLE game_orders ADD COLUMN public_code TEXT')
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_game_orders_public_code ON game_orders(public_code)')
        # Set prices explicitly; never silently change an admin-set price.
        for game_key, price in [('c168', 20000), ('xx88_288', 62000)]:
            c.execute('INSERT OR IGNORE INTO game_prices(game_key,price) VALUES (?,?)', (game_key, price))
        # Apply this requested price update exactly once to existing databases.
        # Later /setgameprice commands remain effective after subsequent restarts.
        # Missing prices for llwin_1, llwin_2 and sunvip are deliberately untouched.
        c.execute('''CREATE TABLE IF NOT EXISTS game_price_migrations (
            migration_key TEXT PRIMARY KEY, applied_at INTEGER NOT NULL)''')
        migration_key = 'catalog_prices_20261115_v1'
        applied = c.execute('SELECT 1 FROM game_price_migrations WHERE migration_key=?',
                            (migration_key,)).fetchone()
        if not applied:
            updated_prices = (
                ('78win', 20000), ('8kbet', 15000), ('c168', 20000),
                ('hi88', 20000), ('new88', 17000), ('ok9', 10000),
                ('qq88', 25000), ('sc88', 20000), ('shbet', 17000),
                ('xx88_normal', 10000), ('xx88_288', 62000),
            )
            for game_key, price in updated_prices:
                c.execute('INSERT OR REPLACE INTO game_prices(game_key,price) VALUES (?,?)',
                          (game_key, price))
            c.execute('INSERT INTO game_price_migrations(migration_key,applied_at) VALUES (?,?)',
                      (migration_key, int(time.time())))
        # Separate mapping preserves all old deposit rows and balances.
        c.execute('''CREATE TABLE IF NOT EXISTS sepay_deposit_codes (
            deposit_id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE,
            FOREIGN KEY(deposit_id) REFERENCES deposits(id))''')
        c.execute('''CREATE TABLE IF NOT EXISTS sepay_received_transactions (
            transaction_id TEXT PRIMARY KEY, deposit_id INTEGER NOT NULL UNIQUE,
            amount INTEGER NOT NULL, received_at INTEGER NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS delivery_outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            stage INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            created_at INTEGER NOT NULL,
            delivered_at INTEGER)''')
        c.execute('''CREATE TABLE IF NOT EXISTS sepay_extra_transfers (
            transaction_id TEXT PRIMARY KEY, deposit_id INTEGER NOT NULL,
            amount INTEGER NOT NULL, received_at INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT 'duplicate deposit reference; manual reconciliation required')''')


def balance(uid):
    with db() as c:
        c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (uid,))
        return c.execute('SELECT balance FROM users WHERE id=?', (uid,)).fetchone()[0]


def menu(chat, uid, first_name=''):
    # First send a normal message to install Telegram's persistent reply keyboard.
    greeting = f'Chào mừng {first_name or "bạn"} đến với TÙNG VÀNG LUXY!'
    send(chat, f'👑 TÙNG VÀNG LUXY | GOLD VIP\n\n'
         f'{greeting}\n\n'
         f'🆔 UserID: {uid} (dùng làm cú pháp nạp tiền)\n\n'
         f'💰 Số dư: {balance(uid):,}đ\n\n'
         '💬 Hỗ trợ CSKH: @tungvangluxy\n'
         '🛡️ Nạp tiền được admin kiểm tra và xác nhận.')
    # Keep the existing inline shortcuts as well as the new persistent keyboard.
    send(chat, '✨ CHỌN DỊCH VỤ BẠN MUỐN SỬ DỤNG:', [
        [{'text': '🛍️ Sản phẩm', 'callback_data': 'products'},
         {'text': '💎 Nạp tiền', 'callback_data': 'deposit'}],
        [{'text': '👑 Tài khoản', 'callback_data': 'profile'},
         {'text': '🧾 Lịch sử mua', 'callback_data': 'history'}],
        [{'text': '🎧 Hỗ trợ', 'url': 'https://t.me/tungvangluxy'},
         {'text': '📚 Hướng dẫn', 'callback_data': 'guide'}],
        [{'text': '📣 Nhóm & Kênh', 'url': SUPPORT_GROUP_URL}],
        [{'text': '🛒 NHẬP CODE', 'callback_data': 'game_catalog'}],
        [{'text': '🌐 Mua Proxy', 'callback_data': 'proxy_catalog'}],
        [{'text': '🛡️ Điều khoản', 'callback_data': 'terms'}]
    ])


# Game names are configured separately from the existing product catalog.
# Truncated labels in the screenshot are kept distinguishable by their keys.
GAME_IMPORT_CATEGORIES = (
    ('78win', '78WIN'), ('8kbet', '8KBET'), ('c168', 'C168'),
    ('hi88', 'HI88'), ('llwin_1', 'LLWIN 1'), ('llwin_2', 'LLWIN 2'),
    ('new88', 'NEW88'), ('ok9', 'OK9'), ('qq88', 'QQ88'),
    ('sc88', 'SC88'), ('shbet', 'SHBET'), ('sunvip', 'SUNVIP'),
    ('xx88_288', 'XX88 88-288K'), ('xx88_normal', 'XX88 TH\u01af\u1edcNG'),
)
GAME_IMPORT_NAMES = dict(GAME_IMPORT_CATEGORIES)


def show_game_import(chat, uid):
    if uid != ADMIN_ID or chat != uid:
        send(chat, '\U0001f512 Ch\u1ec9 admin \u0111\u01b0\u1ee3c nh\u1eadp code trong chat ri\u00eang v\u1edbi bot.')
        return
    buttons = []
    for i in range(0, 12, 3):
        buttons.append([
            {'text': '\U0001f6d2 ' + name, 'callback_data': 'gimport_' + key}
            for key, name in GAME_IMPORT_CATEGORIES[i:i + 3]
        ])
    buttons.append([
        {'text': '\U0001f6d2 ' + name, 'callback_data': 'gimport_' + key}
        for key, name in GAME_IMPORT_CATEGORIES[12:]
    ])
    buttons.append([{'text': '\U0001f519 Quay l\u1ea1i menu', 'callback_data': 'menu'}])
    send(chat, '\U0001f6d2 NH\u1eacP CODE\n\nVui l\u00f2ng ch\u1ecdn m\u1ee5c b\u1ea1n mu\u1ed1n nh\u1eadp code b\u00ean d\u01b0\u1edbi:', buttons)


def choose_game_import(chat, uid, key):
    if uid != ADMIN_ID or chat != uid:
        send(chat, '\U0001f512 Ch\u1ec9 admin \u0111\u01b0\u1ee3c nh\u1eadp code.')
        return
    if key not in GAME_IMPORT_NAMES:
        send(chat, '\u274c Danh m\u1ee5c kh\u00f4ng h\u1ee3p l\u1ec7.')
        return
    with db() as c:
        c.execute('INSERT OR REPLACE INTO game_import_sessions(admin_id,game_key,created_at) VALUES (?,?,?)',
                  (uid, key, int(time.time())))
        count = c.execute('SELECT COUNT(*) FROM game_import_codes WHERE game_key=?', (key,)).fetchone()[0]
    send(chat, f'\U0001f6d2 NH\u1eacP CODE \u2022 {GAME_IMPORT_NAMES[key]}\n\n'
         f'\U0001f4e6 Kho hi\u1ec7n c\u00f3: {count} code\n\n'
         '\u270f\ufe0f G\u1eedi code mu\u1ed1n nh\u1eadp, m\u1ed7i d\u00f2ng m\u1ed9t code.\n'
         'V\u00ed d\u1ee5:\nABC123\nDEF456\nGHI789\n\n'
         '\U0001f512 Ch\u1ec9 admin m\u1edbi c\u00f3 th\u1ec3 th\u00eam code. G\u00f5 /cancel \u0111\u1ec3 h\u1ee7y.', [
             [{'text': '\u274c H\u1ee7y nh\u1eadp', 'callback_data': 'gimport_cancel'}],
             [{'text': '\U0001f519 Danh m\u1ee5c code', 'callback_data': 'code_import'}]
         ])


def cancel_game_import(uid):
    with db() as c:
        c.execute('DELETE FROM game_import_sessions WHERE admin_id=?', (uid,))


def pending_game_import(uid):
    with db() as c:
        row = c.execute('SELECT game_key,created_at FROM game_import_sessions WHERE admin_id=?', (uid,)).fetchone()
    if not row:
        return None
    if int(time.time()) - row[1] > 1800 or row[0] not in GAME_IMPORT_NAMES:
        cancel_game_import(uid)
        return None
    return row[0]


def receive_game_import(chat, uid, key, text):
    if chat != ADMIN_ID or uid != ADMIN_ID:
        return
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or len(lines) > 100 or any(len(line) > 1000 for line in lines):
        send(chat, '\u274c G\u1eedi t\u1eeb 1 \u0111\u1ebfn 100 code/l\u1ea7n, m\u1ed7i code t\u1ed1i \u0111a 1000 k\u00fd t\u1ef1. Ho\u1eb7c /cancel \u0111\u1ec3 h\u1ee7y.')
        return
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        count = 0
        for line in lines:
            cur = c.execute('INSERT OR IGNORE INTO game_import_codes(game_key,code,imported_at) VALUES (?,?,?)',
                            (key, line, int(time.time())))
            count += cur.rowcount
        total = c.execute('SELECT COUNT(*) FROM game_import_codes WHERE game_key=?', (key,)).fetchone()[0]
        c.execute('DELETE FROM game_import_sessions WHERE admin_id=?', (uid,))
    send(chat, f'\u2705 \u0110\u00c3 NH\u1eacP CODE \u2022 {GAME_IMPORT_NAMES[key]}\n\n'
         f'\u2705 Th\u00eam m\u1edbi: {count}\n'
         f'\u26a0\ufe0f Tr\u00f9ng \u0111\u00e3 b\u1ecf qua: {len(lines) - count}\n'
         f'\U0001f4e6 T\u1ed5ng trong kho: {total}\n\n'
         'Code \u0111\u01b0\u1ee3c l\u01b0u ri\u00eang theo game, kh\u00f4ng t\u1ef1 \u0111\u1ed9ng b\u00e1n ho\u1eb7c giao cho kh\u00e1ch.', [
             [{'text': '\U0001f6d2 Nh\u1eadp code ti\u1ebfp', 'callback_data': 'gimport_' + key}],
             [{'text': '\U0001f519 Danh m\u1ee5c code', 'callback_data': 'code_import'}],
             [{'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
         ])


def show_game_catalog(chat):
    buttons = []
    for i in range(0, len(GAME_IMPORT_CATEGORIES), 3):
        buttons.append([{'text': '\U0001f6d2 ' + name, 'callback_data': 'gdetail_' + key}
                        for key, name in GAME_IMPORT_CATEGORIES[i:i + 3]])
    buttons.append([{'text': '\U0001f3e0 Quay l\u1ea1i menu', 'callback_data': 'menu'}])
    send(chat, '\U0001f6d2 NH\u1eacP CODE\n\nVui l\xf2ng ch\u1ecdn m\u1ee5c b\u1ea1n mu\u1ed1n nh\u1eadp code b\xean d\u01b0\u1edbi:', buttons)


def game_price(key):
    with db() as c:
        row = c.execute('SELECT price FROM game_prices WHERE game_key=?', (key,)).fetchone()
    return row[0] if row else None


def set_game_price(chat, text):
    parts = text.split()
    if len(parts) != 3 or parts[1] not in GAME_IMPORT_NAMES or not parts[2].isdigit() or not (1 <= int(parts[2]) <= 100000000):
        send(chat, 'D\xf9ng: /setgameprice ma_game gia\nV\xed d\u1ee5: /setgameprice c168 20000\nXem m\xe3 game trong danh m\u1ee5c ho\u1eb7c /admincodes.')
        return
    with db() as c:
        c.execute('INSERT OR REPLACE INTO game_prices(game_key,price) VALUES (?,?)', (parts[1], int(parts[2])))
    send(chat, f'\u2705 \u0110\xe3 \u0111\u1eb7t gi\xe1 {GAME_IMPORT_NAMES[parts[1]]}: {int(parts[2]):,} \u0111 / t\xe0i kho\u1ea3n.')


def show_game_detail(chat, key):
    if key not in GAME_IMPORT_NAMES:
        send(chat, '\u274c Game kh\xf4ng h\u1ee3p l\u1ec7.')
        return
    price = game_price(key)
    label = f'{price:,} \u0111 / t\xe0i kho\u1ea3n' if price else 'Ch\u01b0a c\u1eadp nh\u1eadt'
    buttons = [
        [{'text': '\U0001f6cd\ufe0f \u0110\u1eb7t mua', 'callback_data': 'gorder_' + key}],
        [{'text': '\U0001f4cb Danh s\xe1ch Nh\u1eadp Code', 'callback_data': 'gorders_' + key}],
        [{'text': '\u2b05\ufe0f Danh m\u1ee5c game', 'callback_data': 'game_catalog'}],
    ]
    if chat == ADMIN_ID:
        buttons.insert(2, [{'text': '\U0001f4e6 Admin nh\u1eadp kho code', 'callback_data': 'gimport_' + key}])
    send(chat, f'\U0001f6d2 {GAME_IMPORT_NAMES[key]}\n\U0001f4b3 Gi\xe1: {label}\n\nC\xd3 L\u1ecaCH S\u1eec N\u1ea0P, KH\xd4NG L\u1ea0M D\u1ee4NG', buttons)


def start_game_order(chat, uid, key):
    if chat != uid or key not in GAME_IMPORT_NAMES:
        send(chat, '\u274c Vui l\xf2ng \u0111\u1eb7t mua trong chat ri\xeang v\u1edbi bot.')
        return
    price = game_price(key)
    if price is None:
        send(chat, '\u26a0\ufe0f M\u1ee5c n\xe0y ch\u01b0a c\u1eadp nh\u1eadt gi\xe1. Vui l\xf2ng li\xean h\u1ec7 admin.', [
            [{'text': '\u2b05\ufe0f Quay l\u1ea1i', 'callback_data': 'gdetail_' + key}]])
        return
    with db() as c:
        c.execute('INSERT OR REPLACE INTO game_order_inputs(user_id,game_key,created_at) VALUES (?,?,?)',
                  (uid, key, int(time.time())))
    send(chat, f'\U0001f9fe {GAME_IMPORT_NAMES[key]}\n\n'
         'Vui l\xf2ng nh\u1eadp tk:\nM\u1ed7i d\xf2ng 1 t\xe0i kho\u1ea3n, v\xed d\u1ee5: tk\n\n'
         f'\U0001f4b3 \u0110\u01a1n gi\xe1: {price:,} \u0111 / t\xe0i kho\u1ea3n\n'
         'G\u1eedi /cancel ho\u1eb7c b\u1ea5m H\u1ee7y b\u1ecf \u0111\u1ec3 h\u1ee7y.', [
             [{'text': '\u274c H\u1ee7y b\u1ecf', 'callback_data': 'gorder_cancel'}]])


def cancel_game_order_input(uid):
    with db() as c:
        c.execute('DELETE FROM game_order_inputs WHERE user_id=?', (uid,))


def pending_game_order_input(uid):
    with db() as c:
        row = c.execute('SELECT game_key,created_at FROM game_order_inputs WHERE user_id=?', (uid,)).fetchone()
    if not row:
        return None
    if int(time.time()) - row[1] > 1800 or row[0] not in GAME_IMPORT_NAMES:
        cancel_game_order_input(uid)
        return None
    return row[0]


def public_game_order_code(order_id, code=None):
    # New orders get an 8-character public code. Old orders retain their numeric IDs.
    return code if code else str(order_id)


def game_order_action_buttons():
    return [
        [{'text': '\U0001f3e0 V\u1ec1 menu ch\xednh', 'callback_data': 'menu'}],
        [{'text': '\U0001f4ac Li\xean h\u1ec7 CSKH', 'url': 'https://t.me/tungvangluxy'}],
    ]


def submit_game_order(chat, uid, key, user_text):
    accounts = [line.strip() for line in user_text.splitlines() if line.strip()]
    if not accounts or len(accounts) > 30 or any(len(a) > 100 for a in accounts):
        send(chat, '\u274c Vui l\xf2ng g\u1eedi 1\u201330 t\xe0i kho\u1ea3n, m\u1ed7i d\xf2ng t\u1ed1i \u0111a 100 k\xfd t\u1ef1, ho\u1eb7c /cancel \u0111\u1ec3 h\u1ee7y.')
        return
    price = game_price(key)
    if price is None:
        cancel_game_order_input(uid)
        send(chat, '\u26a0\ufe0f Ch\u01b0a c\xf3 gi\xe1 cho m\u1ee5c n\xe0y, vui l\xf2ng li\xean h\u1ec7 admin.')
        return
    total = price * len(accounts)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (uid,))
        # Charge atomically at placement, so the receipt can truthfully say 'amount deducted'.
        paid = c.execute('UPDATE users SET balance=balance-? WHERE id=? AND balance>=?',
                         (total, uid, total)).rowcount
        if paid != 1:
            remaining = c.execute('SELECT balance FROM users WHERE id=?', (uid,)).fetchone()[0]
            send(chat, f'\u274c S\u1ed1 d\u01b0 kh\xf4ng \u0111\u1ee7.\n'
                 f'T\u1ed5ng \u0111\u01a1n: {total:,} \u0111\nS\u1ed1 d\u01b0: {remaining:,} \u0111\n'
                 'Vui l\xf2ng n\u1ea1p th\xeam ti\u1ec1n ho\u1eb7c g\u1eedi /cancel \u0111\u1ec3 h\u1ee7y.')
            return
        # Generate an unpredictable, unique eight-character receipt number.
        public_code = secrets.token_hex(4).upper()
        while c.execute('SELECT 1 FROM game_orders WHERE public_code=?', (public_code,)).fetchone():
            public_code = secrets.token_hex(4).upper()
        order_id = c.execute('INSERT INTO game_orders(user_id,game_key,accounts,quantity,unit_price,total,status,created_at,charged,public_code) '
                             'VALUES (?,?,?,?,?,?,?,?,?,?)',
                             (uid, key, '\n'.join(accounts), len(accounts), price, total,
                              'pending', int(time.time()), 1, public_code)).lastrowid
        c.execute('DELETE FROM game_order_inputs WHERE user_id=?', (uid,))
    order_no = public_game_order_code(order_id, public_code)
    send(chat, '\u2705 \u0110\u1eb6T D\u1ecaCH V\u1ee4 TH\xc0NH C\xd4NG!\n\n'
         f'\u2022 M\xe3 \u0111\u01a1n h\xe0ng: #{order_no}\n'
         f'\u2022 D\u1ecbch v\u1ee5: {GAME_IMPORT_NAMES[key]}\n'
         f'\u2022 S\u1ed1 ti\u1ec1n \u0111\xe3 tr\u1eeb: {total:,} \u0111\n'
         '\u2022 Tr\u1ea1ng th\xe1i: Ch\u1edd x\u1eed l\xfd (Pending)\n\n'
         '\u0110\u01a1n h\xe0ng \u0111\xe3 \u0111\u01b0\u1ee3c chuy\u1ec3n t\u1edbi Admin \u0111\u1ec3 th\u1ef1c hi\u1ec7n. '
         'Khi ho\xe0n th\xe0nh ho\u1eb7c c\xf3 k\u1ebft qu\u1ea3 b\xe0n giao, '
         'Bot s\u1ebd t\u1ef1 \u0111\u1ed9ng g\u1eedi th\xf4ng b\xe1o tr\u1ef1c ti\u1ebfp cho b\u1ea1n!',
         game_order_action_buttons())
    send(ADMIN_ID, f'\U0001f514 \u0110\u01a0N NH\u1eacP CODE M\u1edaI #{order_no}\n'
         f'Kh\xe1ch ID: {uid}\nD\u1ecbch v\u1ee5: {GAME_IMPORT_NAMES[key]}\n'
         f'T\xe0i kho\u1ea3n ({len(accounts)}):\n' + '\n'.join(accounts) + '\n'
         f'S\u1ed1 ti\u1ec1n \u0111\xe3 tr\u1eeb: {total:,} \u0111\n\u23f3 Ch\u1edd x\xe1c nh\u1eadn.', [
             [{'text': '\u2705 Duy\u1ec7t & giao code', 'callback_data': f'gapprove_{order_id}'},
              {'text': '\u274c T\u1eeb ch\u1ed1i & ho\xe0n ti\u1ec1n', 'callback_data': f'greject_{order_id}'}]
         ])


def review_game_order(chat, uid, order_id, approve):
    if uid != ADMIN_ID or chat != ADMIN_ID:
        send(chat, '\U0001f512 Ch\u1ec9 admin \u0111\u01b0\u1ee3c x\u1eed l\xfd \u0111\u01a1n.')
        return
    with db() as c:
        row = c.execute('SELECT user_id,game_key,accounts,quantity,total,status,charged,public_code '
                        'FROM game_orders WHERE id=?', (order_id,)).fetchone()
    if row is None:
        send(chat, '\u274c Kh\xf4ng t\xecm th\u1ea5y \u0111\u01a1n.')
        return
    customer, key, accounts, qty, total, status, charged, public_code = row
    order_no = public_game_order_code(order_id, public_code)
    if status != 'pending':
        send(chat, f'\u2139\ufe0f \u0110\u01a1n #{order_no} \u0111\xe3 x\u1eed l\xfd ({status}).')
        return
    if approve:
        with db() as c:
            c.execute('INSERT OR REPLACE INTO game_delivery_sessions(admin_id,order_id,created_at) VALUES (?,?,?)',
                      (uid, order_id, int(time.time())))
        send(chat, f'\U0001f4dd X\xc1C NH\u1eacN B\xc0N GIAO \u0110\u01a0N #{order_no}\n'
             f'D\u1ecbch v\u1ee5: {GAME_IMPORT_NAMES.get(key,key)}\n'
             f'T\xe0i kho\u1ea3n: {accounts}\n\n'
             'Sau khi b\u1ea1n \u0111\xe3 nh\u1eadp code tr\u1ef1c ti\u1ebfp v\xe0o t\xe0i kho\u1ea3n kh\xe1ch, h\xe3y g\u1eedi K\u1ebeT QU\u1ea2 '
             '\u0111\u1ec3 th\xf4ng b\xe1o cho kh\xe1ch (v\xed d\u1ee5: 288 \u0111i\u1ec3m ho\u1eb7c \u0110\xe3 c\u1ed9ng \u0111i\u1ec3m th\xe0nh c\xf4ng).\n'
             'Kh\xf4ng g\u1eedi m\xe3 code b\xed m\u1eadt v\xe0o \u0111\xe2y.\n'
             'G\u1eedi /cancel \u0111\u1ec3 h\u1ee7y thao t\xe1c, \u0111\u01a1n v\u1eabn ch\u1edd x\u1eed l\xfd.')
        return
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        current = c.execute('SELECT status,charged FROM game_orders WHERE id=?', (order_id,)).fetchone()
        if not current or current[0] != 'pending':
            send(chat, '\u2139\ufe0f \u0110\u01a1n \u0111\xe3 \u0111\u01b0\u1ee3c x\u1eed l\xfd, kh\xf4ng th\u1ec3 t\u1eeb ch\u1ed1i l\u1ea1i.')
            return
        if current[1]:
            c.execute('UPDATE users SET balance=balance+? WHERE id=?', (total, customer))
        c.execute("UPDATE game_orders SET status='rejected', reviewed_at=? WHERE id=? AND status='pending'",
                  (int(time.time()), order_id))
        c.execute('DELETE FROM game_delivery_sessions WHERE order_id=?', (order_id,))
    send(chat, f'\u274c \u0110\xe3 t\u1eeb ch\u1ed1i \u0111\u01a1n #{order_no}.' + (' \u0110\xe3 ho\xe0n ti\u1ec1n.' if charged else ''))
    send(customer, f'\u274c \u0110\u01a1n #{order_no} - {GAME_IMPORT_NAMES.get(key,key)} \u0111\xe3 b\u1ecb t\u1eeb ch\u1ed1i.\n' +
         (f'\U0001f4b0 \u0110\xe3 ho\xe0n {total:,} \u0111 v\xe0o s\u1ed1 d\u01b0.' if charged else 'Ch\u01b0a tr\u1eeb ti\u1ec1n.'), game_order_action_buttons())


def pending_delivery_session(uid):
    with db() as c:
        row = c.execute('SELECT order_id,created_at FROM game_delivery_sessions WHERE admin_id=?', (uid,)).fetchone()
        if row and int(time.time()) - row[1] > 3600:
            c.execute('DELETE FROM game_delivery_sessions WHERE admin_id=?', (uid,))
            return None
    return row[0] if row else None


def finalize_game_delivery(chat, uid, order_id, result):
    result = result.strip()
    if not result or len(result) > 1000:
        send(chat, '\u274c K\u1ebft qu\u1ea3 ph\u1ea3i c\xf3 1\u20131000 k\xfd t\u1ef1. G\u1eedi /cancel \u0111\u1ec3 h\u1ee7y.')
        return
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT user_id,game_key,accounts,total,status,charged,public_code '
                        'FROM game_orders WHERE id=?', (order_id,)).fetchone()
        if not row or row[4] != 'pending':
            c.execute('DELETE FROM game_delivery_sessions WHERE admin_id=?', (uid,))
            send(chat, '\u2139\ufe0f \u0110\u01a1n kh\xf4ng c\xf2n ch\u1edd duy\u1ec7t.')
            return
        customer, key, accounts, total, status, charged, public_code = row
        order_no = public_game_order_code(order_id, public_code)
        if not charged:
            paid = c.execute('UPDATE users SET balance=balance-? WHERE id=? AND balance>=?',
                             (total, customer, total)).rowcount
            if paid != 1:
                send(chat, f'\u26a0\ufe0f \u0110\u01a1n #{order_no}: kh\xe1ch kh\xf4ng \u0111\u1ee7 s\u1ed1 d\u01b0. \u0110\u01a1n v\u1eabn ch\u1edd x\u1eed l\xfd.')
                return
        c.execute("UPDATE game_orders SET status='approved',charged=1,reviewed_at=?,delivered_codes=? WHERE id=? AND status='pending'",
                  (int(time.time()), json.dumps({'result': result}, ensure_ascii=True), order_id))
        c.execute('DELETE FROM game_delivery_sessions WHERE admin_id=?', (uid,))
    # Notify customer with the SERVICE RESULT, never the inventory activation code.
    send(customer, f'\u2705 Th\xf4ng b\xe1o k\u1ebft qu\u1ea3 x\u1eed l\xfd \u0111\u01a1n h\xe0ng \U0001f423\n#{order_no}\n\n'
         f'\U0001f6d2 D\u1ecbch v\u1ee5: {GAME_IMPORT_NAMES.get(key,key)}\n'
         f'\U0001f423 T\xe0i kho\u1ea3n: {accounts}\n'
         '\u2705 Tr\u1ea1ng th\xe1i: Ho\xe0n th\xe0nh\n\n'
         f'\U0001f389 K\u1ebft qu\u1ea3 b\xe0n giao:\n{result}', game_order_action_buttons())
    send(chat, f'\u2705 \u0110\xe3 ho\xe0n th\xe0nh \u0111\u01a1n #{order_no} v\xe0 g\u1eedi k\u1ebft qu\u1ea3 cho kh\xe1ch. Kh\xf4ng ti\u1ebft l\u1ed9 code trong kho.')


def show_game_order_list(chat, uid, key):
    if chat != uid or key not in GAME_IMPORT_NAMES:
        return
    with db() as c:
        rows = c.execute('SELECT id,quantity,total,status,public_code FROM game_orders '
                         'WHERE user_id=? AND game_key=? ORDER BY id DESC LIMIT 10', (uid,key)).fetchall()
    names = {'pending':'\u23f3 Ch\u1edd admin', 'approved':'\u2705 Ho\xe0n t\u1ea5t', 'rejected':'\u274c T\u1eeb ch\u1ed1i'}
    lines = [f'\U0001f4cb DANH S\xc1CH NH\u1eacP CODE \u2013 {GAME_IMPORT_NAMES[key]}']
    for order_id, qty, total, status, public_code in rows:
        lines.append(f'#{public_game_order_code(order_id, public_code)} \u2022 {qty} t\xe0i kho\u1ea3n \u2022 {total:,} \u0111 \u2022 {names.get(status,status)}')
    if not rows:
        lines.append('Ch\u01b0a c\xf3 \u0111\u01a1n nh\u1eadp code n\xe0o.')
    send(chat, '\n'.join(lines), [[{'text':'\u2b05\ufe0f Quay l\u1ea1i','callback_data':'gdetail_'+key}]])


def show_pending_game_orders(chat, uid):
    if chat != uid or uid != ADMIN_ID:
        return
    with db() as c:
        rows = c.execute("SELECT id,user_id,game_key,quantity,total,public_code FROM game_orders WHERE status='pending' "
                         'ORDER BY id LIMIT 20').fetchall()
    if not rows:
        send(chat, '\u2705 Kh\xf4ng c\xf3 \u0111\u01a1n nh\u1eadp code \u0111ang ch\u1edd.')
    for oid, customer, key, qty, total, public_code in rows:
        send(chat, f'\u23f3 \u0110\u01a1n #{public_game_order_code(oid, public_code)}: {GAME_IMPORT_NAMES.get(key,key)}\n'
             f'Kh\xe1ch: {customer} \u2022 {qty} t\xe0i kho\u1ea3n \u2022 {total:,} \u0111', [
                 [{'text':'\u2705 Duy\u1ec7t & giao','callback_data':f'gapprove_{oid}'},
                  {'text':'\u274c T\u1eeb ch\u1ed1i','callback_data':f'greject_{oid}'}]])


def profile(chat, uid):
    send(chat, f'\U0001f464 TH\u00d4NG TIN C\u00c1 NH\u00c2N\n\n\U0001f194 ID: {uid}\n\U0001f4b0 S\u1ed1 d\u01b0: {balance(uid):,}\u0111', [
            [{'text': '\U0001f4b3 N\u1ea1p ti\u1ec1n', 'callback_data': 'deposit'},
         {'text': '\U0001f4dc L\u1ecbch s\u1eed', 'callback_data': 'history'}],
        [{'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
    ])


def guide(chat):
    send(chat, '\U0001f4a1 H\u01af\u1edaNG D\u1eaaN MUA H\u00c0NG\n\n'
         '1. Ch\u1ecdn S\u1ea3n ph\u1ea9m \u0111\u1ec3 xem gi\u00e1 v\u00e0 s\u1ed1 l\u01b0\u1ee3ng c\u00f2n.\n'
         '2. Ch\u1ecdn N\u1ea1p ti\u1ec1n, nh\u1eadp s\u1ed1 ti\u1ec1n v\u00e0 chuy\u1ec3n kho\u1ea3n \u0111\u00fang n\u1ed9i dung QR.\n'
         '3. B\u1ea5m \u0110\u00e3 chuy\u1ec3n kho\u1ea3n r\u1ed3i \u0111\u1ee3i admin x\u00e1c nh\u1eadn giao d\u1ecbch.\n'
         '4. Ch\u1ecdn s\u1ea3n ph\u1ea9m, b\u1ea5m Nh\u1eadp s\u1ed1 l\u01b0\u1ee3ng, g\u1eedi s\u1ed1 acc mu\u1ed1n mua v\u00e0 x\u00e1c nh\u1eadn \u0111\u1ec3 tr\u1eeb v\u00ed.\n'
         '5. Bot g\u1eedi m\u00e3 h\u00e0ng ngay sau khi mua th\u00e0nh c\u00f4ng.\n\n'
         '\u26a0\ufe0f Ch\u1ec9 chuy\u1ec3n ti\u1ec1n khi \u0111\u00e3 ki\u1ec3m tra \u0111\u00fang ng\u01b0\u1eddi nh\u1eadn.', [
         [{'text': '\U0001f6cd\ufe0f S\u1ea3n ph\u1ea9m', 'callback_data': 'products'},
          {'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
    ])


def terms(chat):
    send(chat, '\U0001f6e1\ufe0f \u0110I\u1ec0U KHO\u1ea2N\n\n'
         '\u2022 Ch\u1ec9 mua s\u1ea3n ph\u1ea9m \u0111\u01b0\u1ee3c ph\u00e9p giao d\u1ecbch v\u00e0 s\u1eed d\u1ee5ng h\u1ee3p ph\u00e1p.\n'
         '\u2022 Ki\u1ec3m tra th\u00f4ng tin chuy\u1ec3n kho\u1ea3n tr\u01b0\u1edbc khi x\u00e1c nh\u1eadn.\n'
         '\u2022 B\u1ea3o m\u1eadt m\u00e3 k\u00edch ho\u1ea1t v\u00e0 th\u00f4ng tin giao h\u00e0ng \u0111\u01b0\u1ee3c bot g\u1eedi.\n'
         '\u2022 Li\u00ean h\u1ec7 CSKH n\u1ebfu c\u00f3 v\u1ea5n \u0111\u1ec1 v\u1edbi \u0111\u01a1n h\u00e0ng.', [
         [{'text': '\U0001f4ac CSKH', 'url': 'https://t.me/onyx_463'},
          {'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
    ])


def show_history(chat, uid):
    """Show only this Telegram user's own transactions. No account passwords."""
    if chat != uid:
        send(chat, "\U0001f512 Vui l\u00f2ng m\u1edf chat ri\u00eang v\u1edbi bot \u0111\u1ec3 xem l\u1ecbch s\u1eed giao d\u1ecbch c\u00e1 nh\u00e2n.")
        return
    with db() as c:
        deposits = c.execute(
            'SELECT id,amount,status,created_at FROM deposits WHERE user_id=? '
            'ORDER BY created_at DESC,id DESC LIMIT 20', (uid,)
        ).fetchall()
        orders = c.execute(
            'SELECT o.id,p.name,o.price,o.created_at FROM orders o '
            'LEFT JOIN products p ON p.id=o.product_id WHERE o.user_id=? '
            'ORDER BY o.created_at DESC,o.id DESC LIMIT 20', (uid,)
        ).fetchall()
        credits = c.execute(
            'SELECT id,amount,created_at FROM manual_credits WHERE user_id=? '
            'ORDER BY created_at DESC,id DESC LIMIT 20', (uid,)
        ).fetchall()
    statuses = {
        'created': 'Ch\u01b0a x\u00e1c nh\u1eadn chuy\u1ec3n kho\u1ea3n',
        'pending': '\u0110ang ch\u1edd admin duy\u1ec7t',
        'approved': '\u0110\u00e3 n\u1ea1p th\u00e0nh c\u00f4ng',
        'rejected': '\u0110\u00e3 t\u1eeb ch\u1ed1i',
    }
    items = []
    for dep_id, amount, status, ts in deposits:
        items.append((ts, 1, dep_id,
                      f'\U0001f4b3 N\u1ea1p ti\u1ec1n #{dep_id}: +{amount:,}\u0111\n   {statuses.get(status, status)}'))
    for order_id, name, amount, ts in orders:
        items.append((ts, 2, order_id,
                      f'\U0001f6cd\ufe0f Mua {name or "S\u1ea3n ph\u1ea9m \u0111\u00e3 x\u00f3a"} #{order_id}: -{amount:,}\u0111'))
    for credit_id, amount, ts in credits:
        items.append((ts, 3, credit_id,
                      f'\U0001f4b0 Admin c\u1ed9ng v\u00ed #{credit_id}: +{amount:,}\u0111'))
    if not items:
        send(chat, '\U0001f4dc L\u1ecaCH S\u1eec GIAO D\u1ecaCH C\u00c1 NH\u00c2N\n\nB\u1ea1n ch\u01b0a c\u00f3 giao d\u1ecbch n\u00e0o.', [
            [{'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
        ])
        return
    lines = ['\U0001f4dc L\u1ecaCH S\u1eec GIAO D\u1ecaCH C\u1ee6A B\u1ea0N', '\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501']
    for ts, _, _, detail in sorted(items, key=lambda x: (x[0], x[1], x[2]), reverse=True)[:15]:
        timestamp = datetime.fromtimestamp(ts, timezone(timedelta(hours=7))).strftime('%d/%m/%Y %H:%M')
        lines.append(f'\U0001f552 {timestamp}\n{detail}')
    lines.append('\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\nHi\u1ec3n th\u1ecb t\u1ed1i \u0111a 15 giao d\u1ecbch g\u1ea7n nh\u1ea5t.\nKh\u00f4ng bao g\u1ed3m m\u1eadt kh\u1ea9u ho\u1eb7c m\u00e3 h\u00e0ng.')
    send(chat, '\n\n'.join(lines), [
        [{'text': '\U0001f504 L\u00e0m m\u1edbi', 'callback_data': 'history'},
         {'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
    ])

def is_proxy(pid):
    with db() as c:
        return c.execute('SELECT 1 FROM proxy_products WHERE product_id=?', (pid,)).fetchone() is not None


def proxy_catalog(chat):
    with db() as c:
        rows = c.execute('''SELECT p.id,p.name,p.price,
            (SELECT COUNT(*) FROM codes x WHERE x.product_id=p.id AND x.sold=0)
            FROM products p JOIN proxy_products pp ON pp.product_id=p.id
            ORDER BY p.id''').fetchall()
    buttons = []
    if rows:
        lines = ['\U0001f310 MUA PROXY', 'Ch\u1ecdn lo\u1ea1i Proxy b\u1ea1n mu\u1ed1n mua:', '']
        for pid, name, price, stock in rows:
            lines.append(f'\U0001f4e6 ID {pid} \u2022 {name}\n\U0001f4b0 {price:,}\u0111/proxy | C\u00f2n {stock}\n')
            if stock:
                buttons.append([{'text': f'\U0001f310 {name} | {price:,}\u0111 | C\u00f2n {stock}',
                                 'callback_data': f'quantity_{pid}'}])
        message = '\n'.join(lines)
    else:
        message = '\U0001f310 MUA PROXY\n\nHi\u1ec7n ch\u01b0a c\u00f3 Proxy trong c\u1eeda h\u00e0ng. Vui l\u00f2ng quay l\u1ea1i sau.'
    buttons.append([{'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}])
    send(chat, message, buttons)


def parse_proxy_stock_line(line):
    """Accept IP:PORT:USER:PASS | YYYY-MM-DD HH:MM:SS.

    Expiration is supplied by admin/provider, never invented by the bot.
    """
    parts = [p.strip() for p in line.rsplit('|', 1)]
    if len(parts) == 2:
        proxy, expires_at = parts
        try:
            parsed = datetime.strptime(expires_at, '%Y-%m-%d %H:%M:%S')
            if parsed.strftime('%Y-%m-%d %H:%M:%S') != expires_at:
                raise ValueError()
        except ValueError:
            raise ValueError('H\u1ea1n d\u00f9ng ph\u1ea3i theo YYYY-MM-DD HH:MM:SS')
    else:
        proxy, expires_at = line.strip(), None
    if not proxy or len(proxy) > 1000 or '\n' in proxy or '\r' in proxy:
        raise ValueError('Proxy kh\u00f4ng h\u1ee3p l\u1ec7')
    return proxy, expires_at


def proxy_admin_command(chat, uid, text):
    if uid != ADMIN_ID or chat != uid:
        send(chat, '\U0001f512 Ch\u1ec9 admin \u0111\u01b0\u1ee3c qu\u1ea3n l\u00fd Proxy trong chat ri\u00eang.')
        return
    command = text.split(None, 1)[0].split('@', 1)[0]
    raw = text[len(text.split(None, 1)[0]):].strip()
    if command == '/addproxy':
        try:
            name, raw_price = [x.strip() for x in raw.rsplit('|', 1)]
            if not name or len(name) > 120 or not raw_price.isascii() or not raw_price.isdecimal():
                raise ValueError()
            price = int(raw_price)
            if price < 1 or price > 1000000000:
                raise ValueError()
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /addproxy T\u00ean Proxy | Gi\u00e1\nV\u00ed d\u1ee5: /addproxy HTTP Vi\u1ec7t Nam | 5000')
            return
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            cur = c.execute('INSERT INTO products(name,price) VALUES (?,?)', (name,price))
            pid = cur.lastrowid
            c.execute('INSERT INTO proxy_products(product_id) VALUES (?)', (pid,))
        send(chat, f'\u2705 \u0110\u00e3 t\u1ea1o Proxy ID {pid}: {name} \u2022 {price:,}\u0111\nTh\u00eam kho: /addproxycode {pid} | ip:port:user:pass')
    elif command == '/addproxycode':
        try:
            raw_id, payload = raw.split('|', 1)
            pid = int(raw_id.strip())
            payload = payload.strip()
            proxy_value, expires_at = parse_proxy_stock_line(payload)
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /addproxycode ID | ip:port:user:pass | YYYY-MM-DD HH:MM:SS\nV\u00ed d\u1ee5: /addproxycode 15 | 1.2.3.4:8080:user:pass | 2026-11-16 23:44:30')
            return
        with db() as c:
            if not c.execute('SELECT 1 FROM proxy_products WHERE product_id=?', (pid,)).fetchone():
                send(chat, '\u274c Kh\u00f4ng t\u00ecm th\u1ea5y ID Proxy. G\u00f5 /proxy \u0111\u1ec3 xem danh s\u00e1ch.')
                return
            cur = c.execute('INSERT INTO codes(product_id,code) VALUES (?,?)', (pid, proxy_value))
            if expires_at:
                c.execute('INSERT INTO proxy_expirations(code_id,expires_at) VALUES (?,?)', (cur.lastrowid, expires_at))
        send(chat, f'\u2705 \u0110\u00e3 th\u00eam 1 Proxy v\u00e0o kho ID {pid}.')
    elif command == '/addproxycodes':
        try:
            raw_id, payload = raw.split('|', 1)
            pid = int(raw_id.strip())
            lines = [line.strip() for line in payload.splitlines() if line.strip()]
            entries = [parse_proxy_stock_line(line) for line in lines]
            if not entries or len(entries) > 100:
                raise ValueError()
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /addproxycodes ID | ip:port:user:pass | YYYY-MM-DD HH:MM:SS\nproxy2 | YYYY-MM-DD HH:MM:SS\n(T\u1ed1i \u0111a 100 Proxy/l\u1ea7n)')
            return
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM proxy_products WHERE product_id=?', (pid,)).fetchone():
                send(chat, '\u274c Kh\u00f4ng t\u00ecm th\u1ea5y ID Proxy.')
                return
            for proxy_value, expires_at in entries:
                cur = c.execute('INSERT INTO codes(product_id,code) VALUES (?,?)', (pid, proxy_value))
                if expires_at:
                    c.execute('INSERT INTO proxy_expirations(code_id,expires_at) VALUES (?,?)', (cur.lastrowid, expires_at))
        send(chat, f'\u2705 \u0110\u00e3 th\u00eam {len(entries)} Proxy v\u00e0o kho ID {pid}.')
    elif command == '/setproxyprice':
        try:
            pid_str, price_str = raw.split()
            pid, price = int(pid_str), int(price_str)
            if not (1 <= price <= 1000000000):
                raise ValueError()
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /setproxyprice ID GI\u00c1\nV\u00ed d\u1ee5: /setproxyprice 15 7000')
            return
        with db() as c:
            if not c.execute('SELECT 1 FROM proxy_products WHERE product_id=?', (pid,)).fetchone():
                send(chat, '\u274c Kh\u00f4ng t\u00ecm th\u1ea5y ID Proxy.')
                return
            c.execute('UPDATE products SET price=? WHERE id=?', (price,pid))
        send(chat, f'\u2705 \u0110\u00e3 c\u1eadp nh\u1eadt gi\u00e1 Proxy ID {pid}: {price:,}\u0111.')


def products(chat):
    """Display the product catalog via inline buttons only (including sold-out items)."""
    with db() as c:
        rows = c.execute(
            'SELECT id,name,price FROM products '
            'WHERE id NOT IN (SELECT product_id FROM proxy_products) ORDER BY id'
        ).fetchall()
        buttons = []
        for pid, name, price in rows:
            stock = c.execute(
                'SELECT COUNT(*) FROM codes WHERE product_id=? AND sold=0', (pid,)
            ).fetchone()[0]
            if stock > 0:
                label = f'\U0001f3ae {name} \u00b7 {price:,}\u0111 \u00b7 c\u00f2n {stock} acc'
            else:
                label = f'\U0001f3ae {name} \u00b7 h\u1ebft h\u00e0ng'
            # The existing quantity handler checks stock again and rejects sold-out items.
            buttons.append([{'text': label, 'callback_data': f'quantity_{pid}'}])

    if not rows:
        send(chat, '\U0001f6cd\ufe0f Ch\u01b0a c\u00f3 s\u1ea3n ph\u1ea9m.', [
            [{'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
        ])
        return

    buttons.append([{'text': '\U0001f3e0 Quay l\u1ea1i menu', 'callback_data': 'menu'}])
    send(chat,
         f'\U0001f3ae ACC GAME\n\n'
         f'\u2022 C\u00f3 {len(rows)} s\u1ea3n ph\u1ea9m trong danh m\u1ee5c\n'
         f'\u2022 Acc giao t\u1ef1 \u0111\u1ed9ng sau khi thanh to\u00e1n\n\n'
         f'Ch\u1ecdn s\u1ea3n ph\u1ea9m b\u00ean d\u01b0\u1edbi:',
         buttons)


MAX_ORDER_QUANTITY = 100


def begin_quantity_input(chat, uid, pid):
    if chat != uid:
        send(chat, '\U0001f512 Vui l\u00f2ng nh\u1eafn ri\u00eang v\u1edbi bot \u0111\u1ec3 mua h\u00e0ng.')
        return
    with db() as c:
        product = c.execute('SELECT name, price FROM products WHERE id=?', (pid,)).fetchone()
        stock = c.execute('SELECT COUNT(*) FROM codes WHERE product_id=? AND sold=0', (pid,)).fetchone()[0]
        if product and stock:
            c.execute('INSERT OR REPLACE INTO quantity_inputs(user_id,product_id,created_at) VALUES (?,?,?)',
                      (uid, pid, int(time.time())))
    if not product:
        send(chat, '\u274c S\u1ea3n ph\u1ea9m kh\u00f4ng t\u1ed3n t\u1ea1i.')
    elif not stock:
        send(chat, '\u274c S\u1ea3n ph\u1ea9m \u0111\u00e3 h\u1ebft h\u00e0ng.')
    else:
        unit = 'proxy' if is_proxy(pid) else 'acc'
        send(chat, f'\U0001f451 {product[0]}\n\U0001f4b0 Gi\u00e1: {product[1]:,}\u0111/{unit}\n\U0001f4e6 C\u00f2n: {stock} {unit}\n\n'
             f'\u270f\ufe0f Nh\u1eadp s\u1ed1 l\u01b0\u1ee3ng mu\u1ed1n mua (1\u2013{min(MAX_ORDER_QUANTITY, stock)}).\n'
             'V\u00ed d\u1ee5: 7\nBot s\u1ebd t\u1ef1 t\u00ednh s\u1ed1 ti\u1ec1n v\u00e0 tr\u1eeb trong s\u1ed1 d\u01b0 v\u00ed sau khi b\u1ea1n x\u00e1c nh\u1eadn.', [
                 [{'text': '\u274c H\u1ee7y', 'callback_data': 'quantity_cancel'}]
             ])


def clear_quantity_input(uid):
    with db() as c:
        c.execute('DELETE FROM quantity_inputs WHERE user_id=?', (uid,))


def pending_quantity(uid):
    with db() as c:
        row = c.execute('SELECT product_id,created_at FROM quantity_inputs WHERE user_id=?', (uid,)).fetchone()
    if row and int(time.time()) - row[1] <= 1800:
        return row[0]
    if row:
        clear_quantity_input(uid)
    return None


def deliver_pending_outbox(chat_id=None, limit=20):
    """Retry durable deliveries after transient Telegram/network failures."""
    with db() as c:
        if chat_id is None:
            rows = c.execute("SELECT id,chat_id,kind,payload,stage,attempts FROM delivery_outbox "
                             "WHERE status='pending' AND next_attempt<=? ORDER BY id LIMIT ?",
                             (int(time.time()), limit)).fetchall()
        else:
            rows = c.execute("SELECT id,chat_id,kind,payload,stage,attempts FROM delivery_outbox "
                             "WHERE status='pending' AND chat_id=? AND next_attempt<=? ORDER BY id LIMIT ?",
                             (chat_id, int(time.time()), limit)).fetchall()
    for outbox_id, recipient, kind, raw_payload, stage, attempts in rows:
        try:
            payload = json.loads(raw_payload)
            if kind != 'purchase':
                raise ValueError('Unknown outbox kind: ' + str(kind))
            codes = payload.get('codes') or []
            if payload.get('proxy'):
                lines = [f"{i}. {item[0]}" + (f"\nHạn dùng: {item[1]}" if item[1] else '')
                         for i, item in enumerate(codes, 1)]
                body = ('THÔNG TIN PROXY ĐÃ MUA\n\n' + '\n\n'.join(lines)).encode('utf-8')
                filename = f"proxy_order_{outbox_id}.txt"
            else:
                body = ('\n'.join(str(x) for x in codes) + '\n').encode('utf-8')
                filename = f"ACC_ID{payload.get('product_id')}_{outbox_id}.txt"
            if stage < 1:
                doc = io.BytesIO(body)
                doc.name = filename
                response = requests.post(API + 'sendDocument',
                    data={'chat_id': str(recipient), 'caption': f"Đã giao {len(codes)} {payload.get('unit','sản phẩm')} trong file .txt"},
                    files={'document': (filename, doc, 'text/plain; charset=utf-8')}, timeout=60)
                response.raise_for_status()
                result = response.json()
                if not result.get('ok'):
                    raise RuntimeError(result.get('description', 'Telegram sendDocument error'))
                with db() as c:
                    c.execute("UPDATE delivery_outbox SET stage=1 WHERE id=? AND status='pending'", (outbox_id,))
                stage = 1
            if stage < 2:
                send(recipient, f"✅ MUA HÀNG THÀNH CÔNG\nSản phẩm: {payload.get('name','')}\n"
                     f"Số lượng: {payload.get('quantity',len(codes))} {payload.get('unit','sản phẩm')}\n"
                     f"Đã trừ ví: {payload.get('total',0):,}đ\n\n"
                     "Thông tin đã được gửi trong file .txt. Hãy giữ bí mật thông tin đăng nhập.")
                with db() as c:
                    c.execute("UPDATE delivery_outbox SET stage=2,status='delivered',delivered_at=?,last_error=NULL WHERE id=?",
                              (int(time.time()), outbox_id))
        except Exception as exc:
            delay = min(3600, 15 * (2 ** min(attempts, 8)))
            with db() as c:
                c.execute("UPDATE delivery_outbox SET attempts=attempts+1,next_attempt=?,last_error=? WHERE id=?",
                          (int(time.time()) + delay, str(exc)[:500], outbox_id))
            print('Delivery outbox retry scheduled:', outbox_id, repr(exc), flush=True)


def buy(chat, uid, pid, quantity=1, confirmation_message_id=None):
    if chat != uid:
        send(chat, '\U0001f512 H\u00e3y m\u1edf chat ri\u00eang v\u1edbi bot \u0111\u1ec3 mua v\u00e0 nh\u1eadn t\u00e0i kho\u1ea3n.')
        return
    if not isinstance(quantity, int) or not 1 <= quantity <= MAX_ORDER_QUANTITY:
        send(chat, f'\u274c Ch\u1ec9 mua t\u1eeb 1 \u0111\u1ebfn {MAX_ORDER_QUANTITY} s\u1ea3n ph\u1ea9m/\u0111\u01a1n.')
        return
    delivered = []
    proxy_order = is_proxy(pid)
    unit = 'proxy' if proxy_order else 'acc'
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (uid,))
        duplicate = False
        if confirmation_message_id is not None:
            duplicate = c.execute('SELECT 1 FROM purchase_receipts WHERE chat_id=? AND message_id=?',
                                  (chat, confirmation_message_id)).fetchone() is not None
        product = c.execute('SELECT name,price FROM products WHERE id=?', (pid,)).fetchone()
        if duplicate:
            message = '\u26a0\ufe0f \u0110\u01a1n n\u00e0y \u0111\u00e3 \u0111\u01b0\u1ee3c x\u1eed l\u00fd. Kh\u00f4ng tr\u1eeb ti\u1ec1n l\u1ea7n hai.'
        elif not product:
            message = '\u274c S\u1ea3n ph\u1ea9m kh\u00f4ng t\u1ed3n t\u1ea1i.'
        else:
            name, unit_price = product
            available = c.execute('SELECT id,code FROM codes WHERE product_id=? AND sold=0 ORDER BY id LIMIT ?',
                                  (pid, quantity)).fetchall()
            money = c.execute('SELECT balance FROM users WHERE id=?', (uid,)).fetchone()[0]
            total = unit_price * quantity
            if len(available) != quantity:
                message = f'\u274c Kho kh\u00f4ng \u0111\u1ee7 h\u00e0ng. Hi\u1ec7n c\u00f2n {len(available)} {unit} (t\u1ed1i \u0111a ki\u1ec3m tra {quantity}).'
            elif money < total:
                message = f'\u274c S\u1ed1 d\u01b0 kh\u00f4ng \u0111\u1ee7.\n{quantity} {unit} \u00d7 {unit_price:,}\u0111 = {total:,}\u0111\nS\u1ed1 d\u01b0 hi\u1ec7n t\u1ea1i: {money:,}\u0111\nH\u00e3y n\u1ea1p th\u00eam ti\u1ec1n r\u1ed3i mua l\u1ea1i.'
            else:
                c.execute('UPDATE users SET balance=balance-? WHERE id=?', (total, uid))
                ts = int(time.time())
                for code_id, code_value in available:
                    c.execute('UPDATE codes SET sold=1 WHERE id=? AND sold=0', (code_id,))
                    if c.execute('SELECT changes()').fetchone()[0] != 1:
                        raise RuntimeError('Code stock unexpectedly changed')
                    c.execute('INSERT INTO orders(user_id,product_id,code_id,price,created_at) VALUES (?,?,?,?,?)',
                              (uid, pid, code_id, unit_price, ts))
                    if proxy_order:
                        expiry_row = c.execute('SELECT expires_at FROM proxy_expirations WHERE code_id=?', (code_id,)).fetchone()
                        delivered.append((code_value, expiry_row[0] if expiry_row else None))
                    else:
                        delivered.append(code_value)
                message = f'\U0001f389 MUA H\u00c0NG TH\u00c0NH C\u00d4NG\n\U0001f451 S\u1ea3n ph\u1ea9m: {name}\n\U0001f4e6 S\u1ed1 l\u01b0\u1ee3ng: {quantity} {unit}\n\U0001f4b0 \u0110\u00e3 tr\u1eeb v\u00ed: {total:,}\u0111\n\n\U0001f511 M\u00e3 h\u00e0ng / Proxy:'
                if confirmation_message_id is not None:
                    c.execute('INSERT OR IGNORE INTO purchase_receipts(chat_id,message_id) VALUES (?,?)',
                              (chat, confirmation_message_id))
                payload = {'product_id': pid, 'quantity': quantity, 'unit': unit, 'name': name,
                           'total': total, 'codes': delivered, 'proxy': proxy_order}
                c.execute('INSERT INTO delivery_outbox(chat_id,kind,payload,created_at) VALUES (?,?,?,?)',
                          (chat, 'purchase', json.dumps(payload, ensure_ascii=False), int(time.time())))
    if delivered:
        deliver_pending_outbox(chat)
    else:
        send(chat, message)


def confirm_quantity(chat, uid, pid, qty):
    # A second click is required before balance is deducted.
    if chat != uid:
        send(chat, '\U0001f512 H\u00e3y mua trong chat ri\u00eang.')
        return
    with db() as c:
        product = c.execute('SELECT name,price FROM products WHERE id=?', (pid,)).fetchone()
        stock = c.execute('SELECT COUNT(*) FROM codes WHERE product_id=? AND sold=0', (pid,)).fetchone()[0]
    if not product or stock < qty:
        send(chat, '\u274c S\u1ea3n ph\u1ea9m kh\u00f4ng t\u1ed3n t\u1ea1i ho\u1eb7c kho kh\u00f4ng \u0111\u1ee7. H\u00e3y ch\u1ecdn l\u1ea1i trong /shop.')
        return
    total = product[1] * qty
    unit = 'proxy' if is_proxy(pid) else 'acc'
    send(chat, f'\U0001f9fe X\u00c1C NH\u1eacN MUA H\u00c0NG\n\U0001f4e6 {product[0]} \u00d7 {qty} {unit}\n\U0001f4b0 T\u1ed5ng: {total:,}\u0111\n'
         f'\U0001f4b3 S\u1ed1 d\u01b0 v\u00ed: {balance(uid):,}\u0111\n\nCh\u1ec9 tr\u1eeb ti\u1ec1n khi b\u1ea1n b\u1ea5m X\u00e1c nh\u1eadn mua.', [
             [{'text': f'\u2705 X\u00e1c nh\u1eadn mua {qty} {unit}', 'callback_data': f'purchase_{pid}_{qty}'}],
             [{'text': '\u274c H\u1ee7y', 'callback_data': 'quantity_cancel'}]
         ])


MIN_DEPOSIT = 20000
MAX_DEPOSIT = 1000000000  # Safeguard against accidental unrealistic amounts.


def deposit_info(chat, uid):
    send(chat, '\U0001f451 \u2501\u2501 N\u1ea0P TI\u1ec0N GOLD VIP \u2501\u2501 \U0001f451\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\U0001f3e6 Ng\u00e2n h\u00e0ng: TPBANK\n\U0001f4b3 S\u1ed1 t\u00e0i kho\u1ea3n: ' + BANK_ACCOUNT + '\n\U0001f464 Ch\u1ee7 t\u00e0i kho\u1ea3n: ' + BANK_OWNER + '\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\U0001f4b0 Nh\u1eadp s\u1ed1 ti\u1ec1n t\u1eeb 20.000\u0111 \u0111\u1ec3 nh\u1eadn m\u00e3 QR c\u00f3 s\u1eb5n s\u1ed1 ti\u1ec1n v\u00e0 n\u1ed9i dung chuy\u1ec3n kho\u1ea3n.\n\u2705 SePay s\u1ebd t\u1ef1 \u0111\u1ed9ng ki\u1ec3m tra giao d\u1ecbch v\u00e0 c\u1ed9ng ti\u1ec1n v\u00e0o v\u00ed.', [
        [{'text': '\U0001f4b0 Nh\u1eadp s\u1ed1 ti\u1ec1n n\u1ea1p', 'callback_data': 'deposit_custom'}],
        [{'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
    ])


def create_payment_qr(chat, uid, amount):
    # Every new request gets an unpredictable reference, not guessable deposit IDs.
    if not SEPAY_WEBHOOK_KEY:
        send(chat, '\u26a0\ufe0f Admin ch\u01b0a c\u1ea5u h\u00ecnh SEPAY_WEBHOOK_KEY tr\u00ean Railway. Ch\u01b0a th\u1ec3 n\u1ea1p t\u1ef1 \u0111\u1ed9ng.')
        return
    if not BANK_ACCOUNT.isdigit() or not (6 <= len(BANK_ACCOUNT) <= 19):
        send(chat, '\u274c T\u00e0i kho\u1ea3n TPBank ch\u01b0a \u0111\u01b0\u1ee3c c\u1ea5u h\u00ecnh h\u1ee3p l\u1ec7. Vui l\u00f2ng li\u00ean h\u1ec7 admin.')
        return
    with db() as c:
        cur = c.execute('INSERT INTO deposits(user_id,amount,status,created_at) VALUES (?,?,?,?)',
                        (uid, amount, 'created', int(time.time())))
        dep_id = cur.lastrowid
        memo = 'NAP' + secrets.token_hex(6).upper()
        transfer_memo = 'SEVQR ' + memo
        c.execute('INSERT INTO sepay_deposit_codes(deposit_id,code) VALUES (?,?)', (dep_id, memo))
    qr_url = 'https://img.vietqr.io/image/970423-' + BANK_ACCOUNT + '-compact2.svg?' + urlencode({
        'amount': amount,
        'addInfo': transfer_memo,
        'accountName': BANK_OWNER,
    })
    caption = (f'\U0001f451 QR N\u1ea0P TI\u1ec0N #{dep_id}\n\U0001f3e6 TPBank\n'
               f'\U0001f4b3 S\u1ed1 t\u00e0i kho\u1ea3n: {BANK_ACCOUNT}\n\U0001f464 Ch\u1ee7 t\u00e0i kho\u1ea3n: {BANK_OWNER}\n'
               f'\U0001f4b0 S\u1ed1 ti\u1ec1n: {amount:,}\u0111\n\U0001f4dd N\u1ed9i dung: {transfer_memo}\n\n'
               '\u26a0\ufe0f Ki\u1ec3m tra \u0111\u00fang ng\u01b0\u1eddi nh\u1eadn, s\u1ed1 ti\u1ec1n v\u00e0 n\u1ed9i dung trong \u1ee9ng d\u1ee5ng ng\u00e2n h\u00e0ng tr\u01b0\u1edbc khi chuy\u1ec3n.\n'
               '\u2705 SePay s\u1ebd t\u1ef1 \u0111\u1ed9ng x\u00e1c nh\u1eadn khi ti\u1ec1n v\u1ec1 \u0111\u00fang m\u00e3 v\u00e0 s\u1ed1 ti\u1ec1n.\n'
               '\u23f3 N\u1ebfu \u0111\u00e3 chuy\u1ec3n, b\u1ea5m Ki\u1ec3m tra n\u1ea1p ti\u1ec1n \u0111\u1ec3 xem tr\u1ea1ng th\u00e1i.')
    buttons = {'inline_keyboard': [
        [{'text': '\U0001f504 Ki\u1ec3m tra n\u1ea1p ti\u1ec1n', 'callback_data': f'deposit_paid_{dep_id}'}],
        [{'text': '\U0001f4b0 T\u1ea1o QR s\u1ed1 ti\u1ec1n kh\u00e1c', 'callback_data': 'deposit_custom'},
         {'text': '\U0001f3e0 Menu', 'callback_data': 'menu'}]
    ]}
    buttons['inline_keyboard'] = premium_buttons(buttons['inline_keyboard'])
    try:
        # Download the PNG ourselves, then upload as multipart/form-data.
        # Telegram fetching a third-party image by URL can fail even when
        # the link opens successfully in a browser.
        qr_response = requests.get(qr_url, timeout=25, headers={
            'User-Agent': 'Mozilla/5.0 (compatible; ShopBotVietQR/1.0)',
            'Accept': 'image/svg+xml,image/png,image/*',
        })
        qr_response.raise_for_status()
        response_bytes = qr_response.content
        if response_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            qr_bytes = response_bytes
        elif b'<svg' in response_bytes[:2048].lower() and cairosvg is not None:
            # Convert SVG only when CairoSVG is installed; Pydroid can instead
            # use the PNG endpoint by installing cairosvg or using the fallback URL.
            qr_bytes = cairosvg.svg2png(bytestring=response_bytes, output_width=720)
        else:
            kind = qr_response.headers.get('Content-Type', 'unknown')
            raise ValueError(f'VietQR returned an unsupported response ({kind})')
        if not qr_bytes.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError('QR conversion did not produce PNG')
        if not (100 < len(qr_bytes) <= 10 * 1024 * 1024):
            raise ValueError('VietQR PNG file size is invalid')

        photo = io.BytesIO(qr_bytes)
        photo.name = f'vietqr_nap_{dep_id}.png'
        with photo:
            response = requests.post(
                API + 'sendPhoto',
                data={
                    'chat_id': str(chat),
                    'caption': format_vip(caption),
                    'parse_mode': 'HTML',
                    'reply_markup': json.dumps(buttons, ensure_ascii=False),
                },
                files={'photo': (photo.name, photo, 'image/png')},
                timeout=45,
            )
        response.raise_for_status()
        result = response.json()
        if not result.get('ok'):
            raise RuntimeError(result.get('description', 'Telegram sendPhoto failed'))
    except Exception as e:
        print('VietQR photo upload failed:', type(e).__name__, str(e)[:200], flush=True)
        # If an image cannot be fetched, keep the payment details and buttons
        # visible instead of losing the pending deposit request.
        send(chat, caption + '\n\n\U0001f517 M\u1edf m\u00e3 QR: ' + qr_url, buttons['inline_keyboard'])


def confirm_payment(chat, uid, dep_id):
    with db() as c:
        # Automatic payments cannot be self-reported or manually approved.
        auto = c.execute('SELECT code FROM sepay_deposit_codes WHERE deposit_id=?', (dep_id,)).fetchone()
        if auto:
            r = c.execute('SELECT user_id,amount,status FROM deposits WHERE id=?', (dep_id,)).fetchone()
            if not r or r[0] != uid:
                send(chat, '\u274c Kh\u00f4ng t\u00ecm th\u1ea5y y\u00eau c\u1ea7u n\u1ea1p c\u1ee7a b\u1ea1n.')
            elif r[2] == 'approved':
                send(chat, f'\u2705 \u0110\u00e3 n\u1ea1p th\u00e0nh c\u00f4ng #{dep_id}: {r[1]:,}\u0111.\n\U0001f4b0 S\u1ed1 d\u01b0: {balance(uid):,}\u0111')
            else:
                send(chat, f'\u23f3 Y\u00eau c\u1ea7u #{dep_id} ch\u01b0a \u0111\u01b0\u1ee3c x\u00e1c nh\u1eadn t\u1ef1 \u0111\u1ed9ng.\nVui l\u00f2ng ki\u1ec3m tra \u0111\u00fang s\u1ed1 ti\u1ec1n {r[1]:,}\u0111 v\u00e0 n\u1ed9i dung {auto[0]}.\nN\u1ebfu \u0111\u00e3 chuy\u1ec3n nh\u01b0ng ch\u01b0a c\u1ed9ng, h\u00e3y li\u00ean h\u1ec7 nh\u00f3m h\u1ed7 tr\u1ee3 \u0111\u1ec3 \u0111\u1ed1i so\u00e1t.')
            return
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT user_id,amount,status FROM deposits WHERE id=?', (dep_id,)).fetchone()
        if not row or row[0] != uid:
            answer = '\u274c Y\u00eau c\u1ea7u n\u1ea1p kh\u00f4ng thu\u1ed9c t\u00e0i kho\u1ea3n c\u1ee7a b\u1ea1n.'
            should_notify = False
        elif row[2] == 'pending':
            answer = '\u23f3 Y\u00eau c\u1ea7u \u0111ang ch\u1edd admin ki\u1ec3m tra, kh\u00f4ng c\u1ea7n g\u1eedi l\u1ea1i.'
            should_notify = False
        elif row[2] != 'created':
            answer = '\u26a0\ufe0f Y\u00eau c\u1ea7u n\u00e0y \u0111\u00e3 \u0111\u01b0\u1ee3c x\u1eed l\u00fd ho\u1eb7c kh\u00f4ng c\u00f2n h\u1ee3p l\u1ec7.'
            should_notify = False
        else:
            c.execute("UPDATE deposits SET status='pending' WHERE id=? AND status='created'", (dep_id,))
            amount = row[1]
            answer = f'\u23f3 \u0110\u00e3 g\u1eedi y\u00eau c\u1ea7u #{dep_id} ({amount:,}\u0111) \u0111\u1ebfn admin \u0111\u1ec3 ki\u1ec3m tra VCB.'
            should_notify = True
    send(chat, answer)
    if should_notify:
        send(ADMIN_ID, f'\U0001f514 Y\u00caU C\u1ea6U N\u1ea0P TI\u1ec0N #{dep_id}\nKh\u00e1ch ID: {uid}\n'
             f'S\u1ed1 ti\u1ec1n kh\u00e1ch khai b\u00e1o: {amount:,}\u0111\nN\u1ed9i dung chuy\u1ec3n kho\u1ea3n: NAP{dep_id}\n\n'
             '\u26a0\ufe0f Ch\u1ec9 b\u1ea5m Duy\u1ec7t khi \u0111\u00e3 th\u1ea5y giao d\u1ecbch t\u01b0\u01a1ng \u1ee9ng v\u00e0o VCB, \u0111\u00fang s\u1ed1 ti\u1ec1n, \u0111\u00fang n\u1ed9i dung, v\u00e0 ch\u01b0a \u0111\u01b0\u1ee3c ghi nh\u1eadn tr\u01b0\u1edbc \u0111\u00f3.', [
                 [{'text': '\u2705 Duy\u1ec7t', 'callback_data': f'approve_{dep_id}'},
                  {'text': '\u274c T\u1eeb ch\u1ed1i', 'callback_data': f'reject_{dep_id}'}]
             ])


def begin_deposit_input(chat, uid):
    with db() as c:
        c.execute('INSERT OR REPLACE INTO deposit_inputs(user_id,created_at) VALUES (?,?)', (uid, int(time.time())))
    send(chat, '\U0001f4b0 Nh\u1eadp s\u1ed1 ti\u1ec1n mu\u1ed1n n\u1ea1p (t\u1ed1i thi\u1ec3u 20.000\u0111).\nV\u00ed d\u1ee5: 20000 ho\u1eb7c 25.000\nBot s\u1ebd t\u1ea1o m\u00e3 QR VCB v\u00e0 t\u1ef1 c\u1ed9ng ti\u1ec1n khi SePay x\u00e1c nh\u1eadn.', [
        [{'text': '\u274c H\u1ee7y', 'callback_data': 'deposit_cancel'}]
    ])


def clear_deposit_input(uid):
    with db() as c:
        c.execute('DELETE FROM deposit_inputs WHERE user_id=?', (uid,))


def awaiting_deposit_input(uid):
    with db() as c:
        row = c.execute('SELECT created_at FROM deposit_inputs WHERE user_id=?', (uid,)).fetchone()
    if not row:
        return False
    if int(time.time()) - row[0] > 1800:
        clear_deposit_input(uid)
        return False
    return True


def parse_deposit_amount(text):
    # Accept 10000, 10.000, 10,000 or 10 000; reject fractions and symbols.
    cleaned = text.strip().replace('.', '').replace(',', '').replace(' ', '')
    if not cleaned.isascii() or not cleaned.isdecimal():
        return None
    return int(cleaned)


def submit_deposit(chat, uid, amount):
    dep_id, created = request_deposit(uid, amount)
    if not created:
        send(chat, f'\u23f3 Y\u00eau c\u1ea7u #{dep_id} c\u00f9ng s\u1ed1 ti\u1ec1n \u0111ang ch\u1edd x\u1eed l\u00fd. Kh\u00f4ng c\u1ea7n g\u1eedi l\u1ea1i.')
        return
    send(chat, f'\u23f3 \u0110\u00e3 g\u1eedi y\u00eau c\u1ea7u n\u1ea1p #{dep_id} ({amount:,}\u0111). Vui l\u00f2ng ch\u1edd ch\u1ee7 shop ki\u1ec3m tra giao d\u1ecbch VCB.')
    send(ADMIN_ID, f'\U0001f514 Y\u00caU C\u1ea6U N\u1ea0P TI\u1ec0N #{dep_id}\nKh\u00e1ch ID: {uid}\nS\u1ed1 ti\u1ec1n kh\u00e1ch khai b\u00e1o: {amount:,}\u0111\nN\u1ed9i dung chuy\u1ec3n kho\u1ea3n: NAP {uid}\n\n\u26a0\ufe0f M\u1edf \u1ee9ng d\u1ee5ng TPbank, ki\u1ec3m tra \u0111\u00fang s\u1ed1 ti\u1ec1n, n\u1ed9i dung v\u00e0 giao d\u1ecbch ch\u01b0a t\u1eebng \u0111\u01b0\u1ee3c duy\u1ec7t. Ch\u1ec9 sau \u0111\u00f3 m\u1edbi b\u1ea5m Duy\u1ec7t.', [
        [{'text': '\u2705 Duy\u1ec7t', 'callback_data': f'approve_{dep_id}'}, {'text': '\u274c T\u1eeb ch\u1ed1i', 'callback_data': f'reject_{dep_id}'}]
    ])


def request_deposit(uid, amount):
    with db() as c:
        existing = c.execute("SELECT id FROM deposits WHERE user_id=? AND amount=? AND status='pending'", (uid, amount)).fetchone()
        if existing:
            return existing[0], False
        cur = c.execute('INSERT INTO deposits(user_id,amount,status,created_at) VALUES (?,?,?,?)', (uid, amount, 'pending', int(time.time())))
        return cur.lastrowid, True


def review_deposit(chat, admin_uid, dep_id, approve):
    if admin_uid != ADMIN_ID:
        send(chat, '\u274c B\u1ea1n kh\u00f4ng c\u00f3 quy\u1ec1n duy\u1ec7t.')
        return
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT user_id,amount,status FROM deposits WHERE id=?', (dep_id,)).fetchone()
        is_auto = c.execute('SELECT 1 FROM sepay_deposit_codes WHERE deposit_id=?', (dep_id,)).fetchone()
        if is_auto:
            message = '\u26a0\ufe0f \u0110\u01a1n n\u1ea1p SePay kh\u00f4ng \u0111\u01b0\u1ee3c duy\u1ec7t tay \u0111\u1ec3 tr\u00e1nh c\u1ed9ng sai. H\u00e3y \u0111\u1ed1i so\u00e1t v\u1edbi ng\u00e2n h\u00e0ng.'
            customer = None
        elif not row:
            message = '\u274c Kh\u00f4ng t\u00ecm th\u1ea5y y\u00eau c\u1ea7u.'
            customer = None
        elif row[2] != 'pending':
            message = '\u26a0\ufe0f Y\u00eau c\u1ea7u n\u00e0y \u0111\u00e3 \u0111\u01b0\u1ee3c x\u1eed l\u00fd tr\u01b0\u1edbc \u0111\u00f3.'
            customer = None
        else:
            customer, amount, _ = row
            status = 'approved' if approve else 'rejected'
            c.execute('UPDATE deposits SET status=?, reviewed_at=? WHERE id=? AND status=?', (status, int(time.time()), dep_id, 'pending'))
            if approve:
                c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (customer,))
                c.execute('UPDATE users SET balance=balance+? WHERE id=?', (amount, customer))
            message = f'{"\u2705 \u0110\u00e3 duy\u1ec7t" if approve else "\u274c \u0110\u00e3 t\u1eeb ch\u1ed1i"} y\u00eau c\u1ea7u #{dep_id} ({amount:,}\u0111).'
    send(chat, message)
    if customer is not None:
        try:
            send(customer, f'{"\u2705 N\u1ea1p ti\u1ec1n th\u00e0nh c\u00f4ng" if approve else "\u274c Y\u00eau c\u1ea7u n\u1ea1p ti\u1ec1n b\u1ecb t\u1eeb ch\u1ed1i"}\nM\u00e3 y\u00eau c\u1ea7u: #{dep_id}\nS\u1ed1 ti\u1ec1n: {amount:,}\u0111' + (f'\nS\u1ed1 d\u01b0 hi\u1ec7n t\u1ea1i: {balance(customer):,}\u0111' if approve else '\nLi\u00ean h\u1ec7 ch\u1ee7 shop n\u1ebfu c\u1ea7n h\u1ed7 tr\u1ee3.'))
        except Exception as e:
            print('Cannot notify customer:', repr(e), flush=True)


def remember_private_user(chat, uid):
    # Record user interactions in private chats only.
    if chat == uid and uid != ADMIN_ID:
        with db() as c:
            c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (uid,))
            c.execute('''INSERT INTO user_activity(user_id, last_active)
                         VALUES (?, ?)
                         ON CONFLICT(user_id) DO UPDATE
                         SET last_active=excluded.last_active''', (uid, int(time.time())))


def show_user_statistics(chat, uid):
    """Admin-only user stats. ASCII-only literals avoid source encoding damage."""
    if uid != ADMIN_ID or chat != ADMIN_ID:
        send(chat, '\u274c Ch\u1ec9 admin \u0111\u01b0\u1ee3c xem th\u1ed1ng k\xea ng\u01b0\u1eddi d\xf9ng.')
        return
    now = int(time.time())
    with db() as c:
        total = c.execute('SELECT COUNT(*) FROM users WHERE id != ?', (ADMIN_ID,)).fetchone()[0]
        monthly = c.execute('SELECT COUNT(*) FROM user_activity WHERE user_id != ? AND last_active >= ?',
                            (ADMIN_ID, now - 30 * 86400)).fetchone()[0]
        daily = c.execute('SELECT COUNT(*) FROM user_activity WHERE user_id != ? AND last_active >= ?',
                          (ADMIN_ID, now - 86400)).fetchone()[0]
    message = (
        '\U0001f4ca TH\u1ed0NG K\xca NG\u01af\u1edcI D\xd9NG\n\n'
        + f'\U0001f465 T\u1ed5ng kh\xe1ch \u0111\xe3 ghi nh\u1eadn: {total:,}\n'
        + f'\U0001f4c5 Ho\u1ea1t \u0111\u1ed9ng 30 ng\xe0y: {monthly:,}\n'
        + f'\U0001f552 Ho\u1ea1t \u0111\u1ed9ng 24 gi\u1edd: {daily:,}\n\n'
        + '\u2139\ufe0f Ho\u1ea1t \u0111\u1ed9ng ch\u1ec9 \u0111\u01b0\u1ee3c t\xednh k\u1ec3 t\u1eeb khi c\xe0i b\u1ea3n c\u1eadp nh\u1eadt. S\u1ed1 ng\u01b0\u1eddi d\xf9ng m\u1ed7i th\xe1ng d\u01b0\u1edbi t\xean bot do Telegram t\u1ef1 hi\u1ec3n th\u1ecb.'
    )
    send(chat, message)

def send_broadcast_photo(chat, photo_file_id, caption, buttons=None):
    # Reuse Telegram file_id, avoiding image reupload.
    data = {'chat_id': chat, 'photo': photo_file_id, 'caption': caption}
    if buttons:
        data['reply_markup'] = {'inline_keyboard': premium_buttons(buttons)}
    try:
        return api('sendPhoto', data)
    except RuntimeError as exc:
        if buttons and any(word in str(exc).lower() for word in
                           ('icon_custom_emoji_id', 'style', 'button style', 'custom emoji')):
            data['reply_markup'] = {'inline_keyboard': fallback_buttons(buttons)}
            return api('sendPhoto', data)
        raise


def prepare_broadcast(chat, uid, text, photo_file_id=None):
    if uid != ADMIN_ID or chat != ADMIN_ID:
        send(chat, '\u274c Ch\u1ec9 admin \u0111\u01b0\u1ee3c d\u00f9ng ch\u1ee9c n\u0103ng th\u00f4ng b\u00e1o.')
        return
    # Accept both /thongbao <content> and a follow-up message after /thongbao.
    # Strip the command token so customers never receive the command itself.
    raw_text = (text or '').strip()
    parts = raw_text.split(None, 1)
    first_token = parts[0].split('@', 1)[0].lower() if parts else ''
    if first_token == '/thongbao':
        content = parts[1].strip() if len(parts) > 1 else ''
    else:
        content = raw_text
    if not content and not photo_file_id:
        with db() as c:
            c.execute('INSERT OR REPLACE INTO broadcast_inputs(admin_id,created_at) VALUES (?,?)',
                      (uid, int(time.time())))
        send(chat, '\U0001f4e2 T\u1ea0O TH\u00d4NG B\u00c1O\n\nG\u1eedi m\u1ed9t \u1ea3nh k\u00e8m l\u1eddi nh\u1eafn trong tin ti\u1ebfp theo. '
             'Bot s\u1ebd cho b\u1ea1n xem tr\u01b0\u1edbc v\u00e0 x\u00e1c nh\u1eadn tr\u01b0\u1edbc khi g\u1eedi cho kh\u00e1ch.\n\n'
             'Ho\u1eb7c g\u1eedi ngay: /thongbao N\u1ed9i dung th\u00f4ng b\u00e1o\n'
             'Ho\u1eb7c g\u1eedi \u1ea3nh v\u1edbi ch\u00fa th\u00edch b\u1eaft \u0111\u1ea7u b\u1eb1ng /thongbao.\n'
             'G\u00f5 /huythongbao \u0111\u1ec3 h\u1ee7y.')
        return
    if len(content) > (900 if photo_file_id else 2000):
        send(chat, '\u274c N\u1ed9i dung qu\u00e1 d\u00e0i. \u1ea2nh t\u1ed1i \u0111a 900 k\u00fd t\u1ef1, ch\u1eef t\u1ed1i \u0111a 2.000 k\u00fd t\u1ef1.')
        return
    with db() as c:
        cur = c.execute('''INSERT INTO broadcast_jobs(message,status,created_at,photo_file_id)
                           VALUES (?,?,?,?)''', (content, 'draft', int(time.time()), photo_file_id))
        job_id = cur.lastrowid
        c.execute('DELETE FROM broadcast_inputs WHERE admin_id=?', (uid,))
        audience = c.execute('''SELECT COUNT(*) FROM users WHERE id != ? AND id NOT IN
                              (SELECT user_id FROM broadcast_optouts)''', (ADMIN_ID,)).fetchone()[0]
    buttons = [[
        {'text': '\u2705 X\u00e1c nh\u1eadn g\u1eedi', 'callback_data': f'broadcast_send_{job_id}'},
        {'text': '\u274c H\u1ee7y', 'callback_data': f'broadcast_cancel_{job_id}'},
    ]]
    if photo_file_id:
        caption = f'\U0001f4e2 XEM TR\u01af\u1edaC TH\u00d4NG B\u00c1O #{job_id}\n\n{content}' if content else f'\U0001f4e2 XEM TR\u01af\u1edaC TH\u00d4NG B\u00c1O #{job_id}'
        # Caption preview is also kept below Telegram's 1024-character limit.
        send_broadcast_photo(chat, photo_file_id, caption, buttons)
        send(chat, f'\U0001f465 D\u1ef1 ki\u1ebfn g\u1eedi \u0111\u1ebfn {audience} kh\u00e1ch. Ki\u1ec3m tra \u1ea3nh v\u00e0 ch\u1eef tr\u01b0\u1edbc khi x\u00e1c nh\u1eadn.')
    else:
        send(chat, f'\U0001f4e2 XEM TR\u01af\u1edaC TH\u00d4NG B\u00c1O #{job_id}\n\n{content}\n\n'
             f'\U0001f465 D\u1ef1 ki\u1ebfn g\u1eedi \u0111\u1ebfn {audience} kh\u00e1ch. Ki\u1ec3m tra tr\u01b0\u1edbc khi x\u00e1c nh\u1eadn.', buttons)
        
def handle_broadcast_photo(chat, uid, message):
    # Accept caption command or an image after the command.
    if uid != ADMIN_ID or chat != ADMIN_ID:
        return
    photos = message.get('photo') or []
    if not photos:
        return
    caption = (message.get('caption') or '').strip()
    command = caption.split(None, 1)[0].split('@', 1)[0] if caption else ''
    with db() as c:
        waiting = c.execute('SELECT 1 FROM broadcast_inputs WHERE admin_id=?', (uid,)).fetchone()
    if command == '/thongbao':
        content = caption.split(None, 1)[1].strip() if len(caption.split(None, 1)) > 1 else ''
    elif waiting:
        content = caption
    else:
        return
    prepare_broadcast(chat, uid, content, photos[-1]['file_id'])
def process_broadcast(chat, uid, job_id, confirm):
    if uid != ADMIN_ID or chat != ADMIN_ID:
        send(chat, '\u274c Ch\u1ec9 admin \u0111\u01b0\u1ee3c s\u1eed d\u1ee5ng.')
        return
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        job = c.execute('SELECT message,status,photo_file_id FROM broadcast_jobs WHERE id=?',
                        (job_id,)).fetchone()
        if not job or job[1] != 'draft':
            send(chat, '\u26a0\ufe0f Th\u00f4ng b\u00e1o n\u00e0y \u0111\u00e3 x\u1eed l\u00fd ho\u1eb7c kh\u00f4ng c\u00f2n ch\u1edd x\u00e1c nh\u1eadn.')
            return
        if not confirm:
            c.execute("UPDATE broadcast_jobs SET status='cancelled',finished_at=? WHERE id=?",
                      (int(time.time()),job_id))
            send(chat, '\u2705 \u0110\u00e3 h\u1ee7y th\u00f4ng b\u00e1o.')
            return
        c.execute("UPDATE broadcast_jobs SET status='sending' WHERE id=?", (job_id,))
        recipients = [r[0] for r in c.execute('''SELECT id FROM users WHERE id != ? AND id NOT IN
                               (SELECT user_id FROM broadcast_optouts) ORDER BY id''',
                                             (ADMIN_ID,)).fetchall()]
    send(chat, f'\U0001f4e2 B\u1eaft \u0111\u1ea7u g\u1eedi th\u00f4ng b\u00e1o #{job_id} \u0111\u1ebfn {len(recipients)} kh\u00e1ch...')
    succeeded, failed = 0, 0
    for customer in recipients:
        try:
            if job[2]:
                caption = '\U0001f4e2 TH\u00d4NG B\u00c1O T\u1eea SHOP ACC T\u00c2N TH\u1ee6'
                if job[0]:
                    caption += '\n\n' + job[0]
                send_broadcast_photo(customer, job[2], caption)
            else:
                send(customer, '\U0001f4e2 TH\u00d4NG B\u00c1O T\u1eea SHOP ACC T\u00c2N TH\u1ee6\n\n' + job[0])
            status = 'sent'
            succeeded += 1
        except Exception as exc:
            status = 'failed'
            failed += 1
            print('Broadcast delivery failed:', customer, repr(exc), flush=True)
        with db() as c:
            c.execute('INSERT OR REPLACE INTO broadcast_deliveries(job_id,user_id,status) VALUES (?,?,?)',
                      (job_id,customer,status))
        time.sleep(0.12)
    with db() as c:
        c.execute("UPDATE broadcast_jobs SET status='finished',finished_at=? WHERE id=?",
                  (int(time.time()),job_id))
    send(chat, f'\u2705 G\u1eecI TH\u00d4NG B\u00c1O HO\u00c0N T\u1ea4T #{job_id}\n'
         f'\u2705 Th\u00e0nh c\u00f4ng: {succeeded}\n\u274c Th\u1ea5t b\u1ea1i: {failed}\n'
         '(Kh\u00e1ch ch\u1eb7n bot ho\u1eb7c Telegram l\u1ed7i s\u1ebd kh\u00f4ng nh\u1eadn \u0111\u01b0\u1ee3c.)')


def toggle_broadcast(chat, uid, enable):
    if chat != uid:
        send(chat, '\U0001f512 H\u00e3y m\u1edf chat ri\u00eang v\u1edbi bot \u0111\u1ec3 \u0111\u1ed5i c\u00e0i \u0111\u1eb7t th\u00f4ng b\u00e1o.')
        return
    with db() as c:
        if enable:
            c.execute('DELETE FROM broadcast_optouts WHERE user_id=?', (uid,))
        else:
            c.execute('INSERT OR IGNORE INTO broadcast_optouts(user_id) VALUES (?)', (uid,))
    send(chat, '\U0001f514 \u0110\u00e3 b\u1eadt nh\u1eadn th\u00f4ng b\u00e1o t\u1eeb shop.' if enable else '\U0001f515 \u0110\u00e3 t\u1eaft th\u00f4ng b\u00e1o t\u1eeb shop. G\u00f5 /batthongbao \u0111\u1ec3 b\u1eadt l\u1ea1i.')



def handle_addcodes(chat, uid, text):
    """Bulk import standard account inventory; separate from proxy stock."""
    if uid != ADMIN_ID or chat != ADMIN_ID:
        send(chat, '\u274c Ch\u1ec9 admin \u0111\u01b0\u1ee3c ph\xe9p nh\u1eadp kho trong chat ri\xeang v\u1edbi bot.')
        return
    lines = text.strip().splitlines()
    header = lines[0].split()
    if len(header) != 2 or not header[1].isdigit() or int(header[1]) < 1:
        send(chat, '\U0001f4cc C\xfa ph\xe1p nh\xe2p kho ACC:\n/addcodes ID (ho\xe1c /addstock ID)\ntai_khoan1:mat_khau1\ntai_khoan2:mat_khau2\nM\u1ed7i d\xf2ng l\xe0 m\u1ed9t ACC; t\u1ed1i \u0111a 500 ACC/l\u1ea7n.')
        return
    pid = int(header[1])
    codes = [line.strip() for line in lines[1:] if line.strip()]
    if not codes:
        send(chat, '\u274c Ch\u01b0a c\xf3 t\xe0i kho\u1ea3n \u0111\u1ec3 nh\u1eadp. G\u1eedi m\u1ed7i t\xe0i kho\u1ea3n:m\u1eadt kh\u1ea9u tr\xean m\u1ed9t d\xf2ng.')
        return
    if len(codes) > 500:
        send(chat, '\u274c T\u1ed1i \u0111a 500 t\xe0i kho\u1ea3n m\u1ed7i l\u1ea7n. H\xe3y chia th\xe0nh nhi\u1ec1u tin nh\u1eafn.')
        return
    # Accept both username:password and pipe-delimited inventory records.
    # Preserve each raw record unchanged; the delivery flow uses its full content.
    def valid_inventory_line(code):
        separator = ':' if ':' in code else '|' if '|' in code else None
        if separator is None:
            return False
        left, right = code.split(separator, 1)
        return bool(left.strip() and right.strip())

    invalid = [str(i) for i, code in enumerate(codes, start=1)
               if not valid_inventory_line(code)]
    if invalid:
        send(chat, '\u274c D\xf2ng t\xe0i kho\u1ea3n kh\xf4ng \u0111\xfang \u0111\u1ecbnh d\u1ea1ng (d\u00f2ng th\u1ee9 ' + ', '.join(invalid[:10]) + '). Ch\u1ea5p nh\u1eadn d\u1ea5u : ho\u1eb7c | gi\u1eefa c\xe1c ph\u1ea7n. Ch\u01b0a nh\u1eadp t\xe0i kho\u1ea3n n\xe0o.')
        return
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        product = c.execute('SELECT name FROM products WHERE id=?', (pid,)).fetchone()
        if product is None:
            send(chat, f'\u274c Kh\xf4ng t\xecm th\u1ea5y s\u1ea3n ph\u1ea9m ID {pid}. Ch\u01b0a nh\u1eadp t\xe0i kho\u1ea3n n\xe0o.')
            return
        if c.execute('SELECT 1 FROM proxy_products WHERE product_id=?', (pid,)).fetchone():
            send(chat, '\u274c \u0110\xe2y l\xe0 s\u1ea3n ph\u1ea9m Proxy. D\xf9ng /addproxycodes \u0111\u1ec3 nh\u1eadp kho Proxy.')
            return
        c.executemany('INSERT INTO codes(product_id,code) VALUES (?,?)', ((pid, code) for code in codes))
        stock = c.execute('SELECT COUNT(*) FROM codes WHERE product_id=? AND sold=0', (pid,)).fetchone()[0]
    send(chat, f'\u2705 \u0110\xe3 th\xeam th\xe0nh c\xf4ng {len(codes)} t\xe0i kho\u1ea3n!\n\U0001f4e6 ID {pid}: {product[0]}\n\U0001f4ca T\u1ed3n kho hi\u1ec7n t\u1ea1i: {stock} acc')


def handle(chat, uid, text, message=None):
    remember_private_user(chat, uid)
    if not text or not text.strip():
        return

    # Normalize every persistent reply-keyboard label to an action already
    # understood by the shop. Clear an unfinished quantity/deposit prompt when
    # the customer deliberately chooses another menu item.
    reply_menu_actions = {
        '👑 Tài khoản': 'Cá nhân',
        '🛍️ Mua hàng': 'Mua hàng',
        '🧾 Lịch sử mua': 'Lịch sử giao dịch',
        '💰 Nạp tiền': 'Nạp tiền',
        '📚 Hướng dẫn': 'Hướng dẫn',
        '🎧 Hỗ trợ': '🎧 Hỗ trợ',
        '📣 Nhóm & Kênh': '📣 Nhóm & Kênh',
    }
    if text in reply_menu_actions:
        if chat == uid:
            clear_quantity_input(uid)
            clear_deposit_input(uid)
        text = reply_menu_actions[text]

    if text.split(None, 1)[0].split('@', 1)[0] in ('/addcodes', '/addstock', '/addaccs'):
        handle_addcodes(chat, uid, text)
        return
    command = text.split(None, 1)[0].split('@', 1)[0]
    if command == '/admin':
        if uid != ADMIN_ID or chat != ADMIN_ID:
            send(chat, '\u274c L\xeanh ch\u1ec9 d\xe0nh cho admin trong chat ri\xeang.')
        else:
            send(chat, '\U0001f451 QU\u1ea2N TR\u1eca SHOP\n\n'
                 '/credit ID SOTIEN  - C\u1ed9ng ti\u1ec1n cho kh\xe1ch\n'
                 '/addproduct Ten | Gia  - T\u1ea1o s\u1ea3n ph\u1ea9m\n'
                 '/addcode ID | acc:pass  - Th\xeam 1 ACC\n'
                 '/addcodes ID  - Nh\xe2p nhi\u1ec1u ACC (m\u1ed7i d\xf2ng 1 ACC)\n'
                 '/setprice ID GIA  - \u0110\u1ed5i gi\xe1\n'
                 '/pending  - Y\xeau c\u1ea7u n\u1ea1p ch\u1edd duy\u1ec7t\n'
                 '/users  - Th\xf4ng k\xea kh\xe1ch h\xe0ng\n'
                 '/admincodes  - Nh\xe2p kho code game\n'
                 '/thongbao Noi dung  - Xem truoc va gui thong bao cho khach\n'
                 '/huythongbao  - Huy thong bao dang soan\n'
                 '/batthongbao va /tatthongbao  - Khach bat/tat nhan thong bao')
        return
    if command == '/users':
        show_user_statistics(chat, uid)
        return
    # Admin manual service result: never automatically expose inventory codes.
    if uid == ADMIN_ID and chat == uid:
        delivery_id = pending_delivery_session(uid)
        if delivery_id is not None:
            if text in ('/cancel', '/start', '/menu'):
                with db() as c:
                    c.execute('DELETE FROM game_delivery_sessions WHERE admin_id=?', (uid,))
                if text == '/cancel':
                    send(chat, '\u2705 \u0110\xe3 h\u1ee7y nh\u1eadp k\u1ebft qu\u1ea3, \u0111\u01a1n v\u1eabn ch\u1edd x\u1eed l\xfd.')
                    return
            elif not text.startswith('/'):
                finalize_game_delivery(chat, uid, delivery_id, text)
                return
            else:
                send(chat, '\U0001f4dd H\xe3y nh\u1eadp k\u1ebft qu\u1ea3 b\xe0n giao ho\u1eb7c /cancel \u0111\u1ec3 h\u1ee7y thao t\xe1c.')
                return
    # Admin game-code input uses its own separate stock table.
    game_key = pending_game_import(uid) if chat == uid == ADMIN_ID else None
    if game_key is not None:
        if text in ('/cancel', '/start', '/menu', '\U0001f3e0 Menu', 'Menu', '/nhapcode', '\U0001f6d2 NH\u1eacP CODE'):
            cancel_game_import(uid)
            if text == '/cancel':
                send(chat, '\u2705 \u0110\u00e3 h\u1ee7y nh\u1eadp code.', [
                    [{'text': '\U0001f519 Danh m\u1ee5c code', 'callback_data': 'code_import'}]
                ])
                return
        elif text.startswith('/'):
            cancel_game_import(uid)
        else:
            receive_game_import(chat, uid, game_key, text)
            return
    waiting_game = pending_game_order_input(uid) if chat == uid else None
    if waiting_game:
        if text in ('/cancel', '/start', '/menu', '\U0001f3e0 Menu', 'Menu', '/nhapcode', '\U0001f6d2 NH\u1eacP CODE'):
            cancel_game_order_input(uid)
            if text == '/cancel':
                send(chat, '\u2705 \u0110\xe3 h\u1ee7y \u0111\u1eb7t mua.')
                return
        elif not text.startswith('/'):
            submit_game_order(chat, uid, waiting_game, text)
            return
        else:
            cancel_game_order_input(uid)
    # Quantity input is private, expires after 30 minutes and does not affect admin commands.
    chosen_pid = pending_quantity(uid) if chat == uid else None
    if chosen_pid is not None:
        if text in ('/cancel', '/start', '/menu', '\U0001f3e0 Menu', 'Menu', '\U0001f310 Mua Proxy'):
            clear_quantity_input(uid)
            if text == '/cancel':
                send(chat, '\u2705 \u0110\u00e3 h\u1ee7y nh\u1eadp s\u1ed1 l\u01b0\u1ee3ng.')
                return
        elif text.strip().isascii() and text.strip().isdecimal():
            qty = int(text.strip())
            if qty < 1 or qty > MAX_ORDER_QUANTITY:
                send(chat, f'\u274c Vui l\u00f2ng nh\u1eadp s\u1ed1 l\u01b0\u1ee3ng t\u1eeb 1 \u0111\u1ebfn {MAX_ORDER_QUANTITY}, ho\u1eb7c /cancel \u0111\u1ec3 h\u1ee7y.')
                return
            clear_quantity_input(uid)
            confirm_quantity(chat, uid, chosen_pid, qty)
            return
        elif not text.startswith('/'):
            send(chat, '\u274c Vui l\u00f2ng nh\u1eadp m\u1ed9t s\u1ed1 nguy\u00ean, v\u00ed d\u1ee5 7, ho\u1eb7c /cancel \u0111\u1ec3 h\u1ee7y.')
            return
        else:
            clear_quantity_input(uid)
    if awaiting_deposit_input(uid):
        if text in ('/cancel', '/start', '/menu', '\U0001f3e0 Menu', 'Menu', '\U0001f310 Mua Proxy'):
            clear_deposit_input(uid)
            if text == '/cancel':
                send(chat, '\u2705 \u0110\u00e3 h\u1ee7y nh\u1eadp s\u1ed1 ti\u1ec1n.')
                return
        elif not text.startswith('/') and text not in ('\U0001f6cd\ufe0f Mua h\u00e0ng', '\U0001f4b3 N\u1ea1p ti\u1ec1n', '\U0001f4b0 S\u1ed1 d\u01b0', '\U0001f4dc L\u1ecbch s\u1eed giao d\u1ecbch', '\U0001f4ac CSKH', 'CSKH', '\U0001f465 Nh\u00f3m h\u1ed7 tr\u1ee3', 'Nh\u00f3m h\u1ed7 tr\u1ee3', 'S\u1ea3n ph\u1ea9m', 'N\u1ea1p ti\u1ec1n', 'C\u00e1 nh\u00e2n', 'L\u1ecbch s\u1eed giao d\u1ecbch', '\U0001f310 Mua Proxy'):
            amount = parse_deposit_amount(text)
            if amount is None or amount < MIN_DEPOSIT or amount > MAX_DEPOSIT:
                send(chat, '\u274c S\u1ed1 ti\u1ec1n kh\u00f4ng h\u1ee3p l\u1ec7. Nh\u1eadp t\u1eeb 20.000\u0111 tr\u1edf l\u00ean (v\u00ed d\u1ee5 20000 ho\u1eb7c 25000). G\u1eedi /cancel \u0111\u1ec3 h\u1ee7y.')
                return
            clear_deposit_input(uid)
            create_payment_qr(chat, uid, amount)
            return
        else:
            clear_deposit_input(uid)
    if text == '/huythongbao' and uid == ADMIN_ID and chat == ADMIN_ID:
        with db() as c:
            c.execute('DELETE FROM broadcast_inputs WHERE admin_id=?', (uid,))
        send(chat, '\u2705 \u0110\u00e3 h\u1ee7y ch\u1ebf \u0111\u1ed9 ch\u1edd \u1ea3nh th\u00f4ng b\u00e1o.')
        return
    # Allow a captionless /thongbao followed by a text message too.
    if uid == ADMIN_ID and chat == ADMIN_ID and text and not text.startswith('/'):
        with db() as c:
            waiting = c.execute('SELECT 1 FROM broadcast_inputs WHERE admin_id=?', (uid,)).fetchone()
        if waiting:
            prepare_broadcast(chat, uid, text)
            return
    if text == '/tatthongbao':
        toggle_broadcast(chat, uid, False)
    elif text == '/batthongbao':
        toggle_broadcast(chat, uid, True)
    elif command == '/thongbao':
        prepare_broadcast(chat, uid, text)
    elif text == '/premium':
        list_premium(chat, uid)
    elif text.startswith('/setemoji'):
        set_premium_emoji(chat, uid, text, message or {})
    elif text in ('/start', '/menu', '\U0001f3e0 Menu', 'Menu'):
        menu(chat, uid, (message or {}).get('from', {}).get('first_name', ''))
    elif text in ('/proxy', '\U0001f310 Mua Proxy', 'Mua Proxy'):
        proxy_catalog(chat)
    elif text.split(None, 1)[0].split('@', 1)[0] in ('/addproxy', '/addproxycode', '/addproxycodes', '/setproxyprice'):
        proxy_admin_command(chat, uid, text)
    elif text in ('/nhapcode', '\U0001f6d2 NH\u1eacP CODE', 'Nh\u1eadp code'):
        show_game_catalog(chat)
    elif text.startswith('/setgameprice ') and uid == ADMIN_ID:
        set_game_price(chat, text)
    elif text == '/admincodes' and uid == ADMIN_ID:
        show_game_import(chat, uid)
    elif text == '/pendingcodes' and uid == ADMIN_ID:
        show_pending_game_orders(chat, uid)
    elif text in ('/shop', '/products', '\U0001f6cd\ufe0f Mua h\u00e0ng', '\U0001f6cd\ufe0f S\u1ea3n ph\u1ea9m', 'S\u1ea3n ph\u1ea9m', 'Mua h\u00e0ng'):
        products(chat)
    elif text in ('\U0001f4b3 N\u1ea1p ti\u1ec1n', 'N\u1ea1p ti\u1ec1n'):
        deposit_info(chat, uid)
    elif text in ('\U0001f4b0 S\u1ed1 d\u01b0', 'S\u1ed1 d\u01b0'):
        send(chat, f'\U0001f4b0 S\u1ed1 d\u01b0: {balance(uid):,}\u0111')
    elif text in ('\U0001f4dc L\u1ecbch s\u1eed giao d\u1ecbch', 'L\u1ecbch s\u1eed giao d\u1ecbch', '/history', '/orders'):
        show_history(chat, uid)
    elif text in ('\U0001f465 Nh\u00f3m h\u1ed7 tr\u1ee3', 'Nh\u00f3m h\u1ed7 tr\u1ee3', '/nhomhotro', '/support'):
        send(chat, '\U0001f465 NH\u00d3M H\u1ed6 TR\u1ee2 KH\u00c1CH H\u00c0NG\n\nNh\u1ea5n n\u00fat b\u00ean d\u01b0\u1edbi \u0111\u1ec3 tham gia nh\u00f3m h\u1ed7 tr\u1ee3:', [
            [{'text': '\U0001f465 Tham gia nh\u00f3m h\u1ed7 tr\u1ee3', 'url': SUPPORT_GROUP_URL}]
        ])
    elif text in ('📣 Nhóm & Kênh',):
        send(chat, '📣 NHÓM & KÊNH TÙNG VÀNG LUXY\n\nChọn liên kết bên dưới để tham gia:', [
            [{'text': '👥 Nhóm hỗ trợ', 'url': SUPPORT_GROUP_URL}],
            [{'text': '🎧 Liên hệ CSKH', 'url': 'https://t.me/tungvangluxy'}]
        ])
    elif text in ('\U0001f4ac CSKH', 'CSKH', '/cskh', '🎧 Hỗ trợ'):
        send(chat, '\U0001f451 GOLD VIP | CH\u0102M S\u00d3C KH\u00c1CH H\u00c0NG\n\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\u2501\n\U0001f4ac C\u1ea7n h\u1ed7 tr\u1ee3 \u0111\u01a1n h\u00e0ng ho\u1eb7c n\u1ea1p ti\u1ec1n?\n\u2728 Nh\u1ea5n n\u00fat d\u01b0\u1edbi \u0111\u00e2y \u0111\u1ec3 li\u00ean h\u1ec7 admin tr\u1ef1c ti\u1ebfp:', [
            [{'text': '\U0001f4e9 Li\u00ean h\u1ec7 Admin', 'url': 'https://t.me/onyx_463'}],
            [{'text': '\U0001f465 Nh\u00f3m h\u1ed7 tr\u1ee3', 'url': SUPPORT_GROUP_URL}]
        ])
    elif text in ('\U0001f4b0 C\u00e1 nh\u00e2n', 'C\u00e1 nh\u00e2n', '/profile'):
        profile(chat, uid)
    elif text in ('/guide', 'H\u01b0\u1edbng d\u1eabn'):
        guide(chat)
    elif text == '/id':
        send(chat, f'\U0001f194 Telegram ID c\u1ee7a b\u1ea1n: {uid}')
    elif text.split(None, 1)[0].split('@', 1)[0] == '/setprice':
        # Only the configured admin may change product prices, in private chat.
        if uid != ADMIN_ID or chat != ADMIN_ID:
            send(chat, '\u274c L\u1ec7nh n\xe0y ch\u1ec9 d\xe0nh cho admin trong chat ri\xeang v\u1edbi bot.')
        else:
            args = text.split()
            try:
                if len(args) != 3:
                    raise ValueError('usage')
                pid_str, amount_str = args[1:]
                if not pid_str.isdecimal() or not amount_str.isdecimal():
                    raise ValueError('usage')
                pid, amount = int(pid_str), int(amount_str)
                if pid < 1 or amount < 1 or amount > 1000000000:
                    raise ValueError('usage')
            except ValueError:
                send(chat, '\U0001f4cc C\xfa ph\xe1p: /setprice ID GIA_MOI\nV\xed d\u1ee5: /setprice 2 25000\n(Gi\xe1 nh\u1eadp b\u1eb1ng s\u1ed1 nguy\xean VN\u0110, kh\xf4ng c\xf3 d\u1ea5u ch\u1ea5m.)')
            else:
                with db() as c:
                    existing = c.execute('SELECT name, price FROM products WHERE id=?', (pid,)).fetchone()
                    if existing is not None:
                        c.execute('UPDATE products SET price=? WHERE id=?', (amount, pid))
                if existing is None:
                    send(chat, f'\u274c Kh\xf4ng t\xecm th\u1ea5y s\u1ea3n ph\u1ea9m ID {pid}. G\xf5 /shop \u0111\u1ec3 xem danh s\xe1ch.')
                else:
                    name, old_price = existing
                    send(chat, f'\u2705 \u0110\xe3 \u0111\u1ed5i gi\xe1 s\u1ea3n ph\u1ea9m!\n\U0001f4e6 ID {pid} \u2022 {name}\n\U0001f4b0 Gi\xe1 c\u0169: {old_price:,}\u0111\n\U0001f4b0 Gi\xe1 m\u1edbi: {amount:,}\u0111\n\nG\xf5 /shop \u0111\u1ec3 xem gi\xe1 m\u1edbi.')
    elif text.split(None, 1)[0].split('@', 1)[0] == '/setname':
        # Rename an existing product without replacing its inventory or history.
        if uid != ADMIN_ID or chat != ADMIN_ID:
            send(chat, '\u274c Ch\u1ec9 admin m\u1edbi \u0111\u01b0\u1ee3c \u0111\u1ed5i t\u00ean s\u1ea3n ph\u1ea9m trong chat ri\u00eang v\u1edbi bot.')
        else:
            parts = text.split(maxsplit=2)
            if len(parts) != 3 or not parts[1].isdecimal() or int(parts[1]) <= 0 or not parts[2].strip():
                send(chat, '\U0001f4cc C\u00fa ph\u00e1p: /setname ID T\u00caN_M\u1edaI\nV\u00ed d\u1ee5: /setname 14 Acc Ok9')
            else:
                pid, new_name = int(parts[1]), parts[2].strip()
                with db() as c:
                    existing = c.execute('SELECT name FROM products WHERE id=?', (pid,)).fetchone()
                    if existing:
                        c.execute('UPDATE products SET name=? WHERE id=?', (new_name, pid))
                if existing:
                    send(chat, f'\u2705 \u0110\u00e3 \u0111\u1ed5i t\u00ean s\u1ea3n ph\u1ea9m ID {pid}\nT\u00ean c\u0169: {existing[0]}\nT\u00ean m\u1edbi: {new_name}\n\U0001f4b0 Gi\u00e1 b\u00e1n v\u00e0 kho h\u00e0ng kh\u00f4ng thay \u0111\u1ed5i.')
                else:
                    send(chat, f'\u274c Kh\u00f4ng t\u00ecm th\u1ea5y s\u1ea3n ph\u1ea9m ID {pid}.')
    elif text.startswith('/addproduct ') and uid == ADMIN_ID and chat == ADMIN_ID:
        try:
            name, price = text[len('/addproduct '):].rsplit('|', 1)
            price = int(price.strip())
            if not name.strip() or price <= 0:
                raise ValueError()
            with db() as c:
                cur = c.execute('INSERT INTO products(name,price) VALUES (?,?)', (name.strip(), price))
                pid = cur.lastrowid
            send(chat, f'\u2705 \u0110\u00e3 th\u00eam s\u1ea3n ph\u1ea9m ID {pid}.')
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /addproduct T\u00ean | Gi\u00e1')
    elif text.split(None, 1)[0].split('@', 1)[0] in ('/addcode', '/addacc') and uid == ADMIN_ID and chat == ADMIN_ID:
        try:
            if len(text.split(None, 1)) != 2:
                raise ValueError()
            pid, code = text.split(None, 1)[1].split('|', 1)
            pid = int(pid.strip())
            if not code.strip():
                raise ValueError()
            with db() as c:
                if not c.execute('SELECT 1 FROM products WHERE id=?', (pid,)).fetchone():
                    send(chat, '\u274c ID s\u1ea3n ph\u1ea9m kh\u00f4ng t\u1ed3n t\u1ea1i.')
                    return
                if c.execute('SELECT 1 FROM proxy_products WHERE product_id=?', (pid,)).fetchone():
                    send(chat, '\u274c \u0110\u00e2y l\u00e0 ID Proxy. H\u00e3y s\u1eed d\u1ee5ng /addproxycode \u0111\u1ec3 nh\u1eadp v\u00e0o kho Proxy ri\u00eang.')
                    return
                c.execute('INSERT INTO codes(product_id,code) VALUES (?,?)', (pid, code.strip()))
            send(chat, '\u2705 \u0110\u00e3 th\u00eam t\u00e0i kho\u1ea3n/m\u1eadt kh\u1ea9u.')
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /addcode ID | t\u00e0i_kho\u1ea3n:m\u1eadt_kh\u1ea9u')
    elif text.startswith('/deleteproduct') and uid == ADMIN_ID and chat == ADMIN_ID:
        try:
            parts = text.split()
            if len(parts) != 2:
                raise ValueError()
            pid = int(parts[1])
            if pid <= 0:
                raise ValueError()
            parts = text.split()
            if len(parts) != 2:
                raise ValueError()
            pid = int(parts[1])
            if pid <= 0:
                raise ValueError()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                product = c.execute('SELECT name FROM products WHERE id=?', (pid,)).fetchone()
                if not product:
                    message = '\u274c Kh\u00f4ng t\u00ecm th\u1ea5y s\u1ea3n ph\u1ea9m.'
                elif c.execute('SELECT 1 FROM orders WHERE product_id=? LIMIT 1', (pid,)).fetchone():
                    message = '\u274c S\u1ea3n ph\u1ea9m \u0111\u00e3 c\u00f3 \u0111\u01a1n h\u00e0ng, kh\u00f4ng th\u1ec3 x\u00f3a.'
                else:
                    c.execute('DELETE FROM codes WHERE product_id=?', (pid,))
                    c.execute('DELETE FROM proxy_products WHERE product_id=?', (pid,))
                    c.execute('DELETE FROM products WHERE id=?', (pid,))
                    message = f'\u2705 \u0110\u00e3 x\u00f3a s\u1ea3n ph\u1ea9m ID {pid}: {product[0]}'
            send(chat, message)
        except ValueError:
            send(chat, 'C\u00fa ph\u00e1p: /deleteproduct ID')
    elif text.split(None, 1)[0].split('@', 1)[0] in ('/credit', '/congtien'):
        if uid != ADMIN_ID or chat != ADMIN_ID:
            send(chat, '\u274c L\xeanh n\xe0y ch\u1ec9 d\xe0nh cho admin trong chat ri\xeang.')
            return
        try:
            parts = text.split()
            if len(parts) != 3 or not parts[1].isdecimal() or not parts[2].isdecimal():
                raise ValueError()
            customer_id, amount = int(parts[1]), int(parts[2])
            if customer_id <= 0 or amount <= 0 or amount > 1000000000:
                raise ValueError()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (customer_id,))
                c.execute('UPDATE users SET balance=balance+? WHERE id=?', (amount, customer_id))
                c.execute('INSERT INTO manual_credits(user_id,amount,created_at) VALUES (?,?,?)',
                          (customer_id, amount, int(time.time())))
                new_balance = c.execute('SELECT balance FROM users WHERE id=?', (customer_id,)).fetchone()[0]
            send(chat, f'\u2705 \u0110\xe3 c\u1ed9ng {amount:,}\u0111 cho kh\xe1ch ID {customer_id}.\nS\u1ed1 d\u01b0 m\u1edbi: {new_balance:,}\u0111')
            try:
                send(customer_id, f'\u2705 SHOP \u0110\xc3 C\u1ed8NG TI\u1ec0N\n\U0001f4b0 S\u1ed1 ti\u1ec1n: +{amount:,}\u0111\n\U0001f4b5 S\u1ed1 d\u01b0 hi\u1ec7n t\u1ea1i: {new_balance:,}\u0111')
            except Exception as notify_error:
                print('Manual credit saved; customer notification failed:', repr(notify_error), flush=True)
        except ValueError:
            send(chat, 'C\xfa ph\xe1p: /credit ID SOTIEN\nV\xed d\u1ee5: /credit 123456789 50000')
    elif text == '/pending' and uid == ADMIN_ID and chat == ADMIN_ID:
        with db() as c:
            rows = c.execute("SELECT id,user_id,amount FROM deposits WHERE status='pending' ORDER BY id LIMIT 20").fetchall()
        if not rows:
            send(chat, 'Kh\u00f4ng c\u00f3 y\u00eau c\u1ea7u n\u1ea1p \u0111ang ch\u1edd.')
        for dep_id, customer, amount in rows:
            send(chat, f'\u23f3 Y\u00eau c\u1ea7u #{dep_id}\nKh\u00e1ch: {customer}\nS\u1ed1 ti\u1ec1n: {amount:,}\u0111\n\u26a0\ufe0f Ki\u1ec3m tra VCB tr\u01b0\u1edbc khi duy\u1ec7t.', [
                [{'text': '\u2705 Duy\u1ec7t', 'callback_data': f'approve_{dep_id}'}, {'text': '\u274c T\u1eeb ch\u1ed1i', 'callback_data': f'reject_{dep_id}'}]
            ])
    else:
        # Do not resend the full welcome/menu for every unrecognized message.
        # Keep the persistent reply keyboard installed by send(), and give a
        # short hint so customers know how to continue.
        send(chat, 'Mình chưa nhận diện được nội dung này. Vui lòng chọn chức năng trên menu hoặc gửi /menu để mở lại menu chính.')


# SePay sends a bank event to this public HTTP endpoint, separate from Telegram polling.

@WEBHOOK_APP.post('/webhook/sepay')
def receive_sepay():
    key = SEPAY_WEBHOOK_KEY
    auth = request.headers.get('Authorization', '')

    if not key or not hmac.compare_digest(auth, 'Apikey ' + key):
        return jsonify(success=False), 401
    event = request.get_json(silent=True)
    if not isinstance(event, dict):
        return jsonify(success=False), 400
    if event.get('transferType') != 'in':
        return jsonify(success=True), 201
    if str(event.get('accountNumber', '')).strip() != BANK_ACCOUNT.strip():
        return jsonify(success=False), 400
    if str(event.get('gateway', '')).strip().lower().replace(' ', '') not in ('tpbank', 'tpb', 'icb'):
        return jsonify(success=False), 400
    try:
        amount = int(event['transferAmount'])
        tx_id = str(event['id'])
    except (TypeError, ValueError, KeyError):
        return jsonify(success=False), 400
    if amount <= 0 or not tx_id.isdecimal() or isinstance(event.get('transferAmount'), bool):
        return jsonify(success=False), 400

    # The payment reference is uniquely issued and follows the mandatory SEVQR prefix.
    # Bank transaction descriptions may prepend their own reference before SEVQR.
    content = str(event.get('content') or '').upper()
    matches = set(re.findall(r'(?<![A-Z0-9])SEVQR\s+((?:NAP)[A-F0-9]{12})(?![A-Z0-9])', content))
    if len(matches) != 1:
        return jsonify(success=True), 201
    code = matches.pop()
    recipient = None
    try:
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            old = c.execute('SELECT 1 FROM sepay_received_transactions WHERE transaction_id=?', (tx_id,)).fetchone()
            if old:
                return jsonify(success=True), 201
            row = c.execute('''SELECT d.id,d.user_id,d.amount,d.status
                               FROM sepay_deposit_codes sc JOIN deposits d ON d.id=sc.deposit_id
                               WHERE sc.code=?''', (code,)).fetchone()
            if not row or row[3] != 'created' or row[2] != amount:
                return jsonify(success=True), 201
            dep_id, recipient, expected, _ = row
            existing_for_deposit = c.execute('SELECT transaction_id FROM sepay_received_transactions WHERE deposit_id=?',
                                              (dep_id,)).fetchone()
            if existing_for_deposit:
                # Do not credit a second transfer against one QR. Record it for
                # manual reconciliation rather than returning HTTP 500 forever.
                c.execute('INSERT OR IGNORE INTO sepay_extra_transfers(transaction_id,deposit_id,amount,received_at) VALUES (?,?,?,?)',
                          (tx_id, dep_id, amount, int(time.time())))
                return jsonify(success=True), 201
            c.execute('INSERT INTO sepay_received_transactions(transaction_id,deposit_id,amount,received_at) VALUES(?,?,?,?)',
                      (tx_id, dep_id, amount, int(time.time())))
            c.execute("UPDATE deposits SET status='approved',reviewed_at=? WHERE id=? AND status='created'",
                      (int(time.time()), dep_id))
            c.execute('INSERT OR IGNORE INTO users(id) VALUES (?)', (recipient,))
            c.execute('UPDATE users SET balance=balance+? WHERE id=?', (amount, recipient))
        # Commit happens before notification; retries cannot credit a second time.
    except sqlite3.Error as exc:
        print('SePay database processing failed:', repr(exc), flush=True)
        return jsonify(success=False), 500
    if recipient is not None:
        try:
            send(recipient, f'\u2705 N\u1ea0P TI\u1ec0N T\u1ef0 \u0110\u1ed8NG TH\u00c0NH C\u00d4NG\n\U0001f4b3 M\u00e3 n\u1ea1p: #{dep_id}\n\U0001f4b0 \u0110\u00e3 c\u1ed9ng: {amount:,}\u0111\n\U0001f4b5 S\u1ed1 d\u01b0: {balance(recipient):,}\u0111')
        except Exception as exc:
            print('SePay: credited, but customer notification failed:', repr(exc), flush=True)
    return jsonify(success=True), 201


def start_sepay_server():
    if not SEPAY_WEBHOOK_KEY:
        print('SEPAY_WEBHOOK_KEY missing: automatic deposits disabled', flush=True)
        return
    from werkzeug.serving import make_server
    port = int(os.getenv('PORT', '8080'))
    server = make_server('0.0.0.0', port, WEBHOOK_APP, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True, name='sepay-webhook').start()
    print(f'SePay webhook listening on port {port}', flush=True)


def main():
    backup = backup_database()
    if backup:
        print('SQLite backup created/available:', backup, flush=True)
    init()
    start_sepay_server()
    # Retry any committed purchases whose Telegram delivery failed before a restart.
    try:
        deliver_pending_outbox(limit=100)
    except Exception as exc:
        print('Outbox startup recovery warning:', repr(exc), flush=True)
    offset = 0
    try:
        api('deleteWebhook', {'drop_pending_updates': False})
    except Exception as e:
        print('Webhook cleanup warning:', repr(e), flush=True)
    while True:
        try:
            result = api('getUpdates', {'offset': offset, 'timeout': 25, 'allowed_updates': ['message', 'callback_query']})
            # Retry delayed deliveries on each polling cycle; bounded to avoid starving updates.
            deliver_pending_outbox(limit=10)
            for update in result.get('result', []):
                offset = update['update_id'] + 1
                try:
                    if 'message' in update:
                        m = update['message']
                        if 'photo' in m:
                            handle_broadcast_photo(m['chat']['id'], m['from']['id'], m)
                        elif 'text' in m:
                            handle(m['chat']['id'], m['from']['id'], m['text'], m)
                    elif 'callback_query' in update:
                        q = update['callback_query']
                        chat = q['message']['chat']['id']
                        uid = q['from']['id']
                        action = q['data']
                        remember_private_user(chat, uid)
                        api('answerCallbackQuery', {'callback_query_id': q['id']})
                        if action.startswith('broadcast_send_'):
                            process_broadcast(chat, uid, int(action[len('broadcast_send_'):]), True)
                        elif action.startswith('broadcast_cancel_'):
                            process_broadcast(chat, uid, int(action[len('broadcast_cancel_'):]), False)
                        elif action == 'menu':
                            if uid == ADMIN_ID and chat == uid:
                                cancel_game_import(uid)
                            menu(chat, uid, q['from'].get('first_name', ''))
                        elif action == 'proxy_catalog':
                            proxy_catalog(chat)
                        elif action == 'game_catalog':
                            show_game_catalog(chat)
                        elif action.startswith('gdetail_'):
                            show_game_detail(chat, action[len('gdetail_'):])
                        elif action.startswith('gorder_'):
                            start_game_order(chat, uid, action[len('gorder_'):])
                        elif action == 'gorder_cancel':
                            cancel_game_order_input(uid)
                            send(chat, '\u2705 \u0110\xe3 h\u1ee7y \u0111\u1eb7t mua.', [[{'text': '\U0001f6d2 Danh m\u1ee5c game', 'callback_data': 'game_catalog'}]])
                        elif action.startswith('gapprove_'):
                            review_game_order(chat, uid, int(action[len('gapprove_'):]), True)
                        elif action.startswith('greject_'):
                            review_game_order(chat, uid, int(action[len('greject_'):]), False)
                        elif action.startswith('gorders_'):
                            show_game_order_list(chat, uid, action[len('gorders_'):])
                        elif action == 'code_import':
                            cancel_game_import(uid) if uid == ADMIN_ID and chat == uid else None
                            show_game_import(chat, uid)
                        elif action == 'gimport_cancel':
                            if uid == ADMIN_ID and chat == uid:
                                cancel_game_import(uid)
                                send(chat, '\u2705 \u0110\u00e3 h\u1ee7y nh\u1eadp code.', [
                                    [{'text': '\U0001f519 Danh m\u1ee5c code', 'callback_data': 'code_import'}]
                                ])
                        elif action.startswith('gimport_'):
                            choose_game_import(chat, uid, action[len('gimport_'):])
                        elif action == 'profile':
                            profile(chat, uid)
                        elif action == 'guide':
                            guide(chat)
                        elif action == 'terms':
                            terms(chat)
                        elif action == 'products':
                            products(chat)
                        elif action == 'balance':
                            send(chat, f'\U0001f4b0 S\u1ed1 d\u01b0: {balance(uid):,}\u0111')
                        elif action == 'history':
                            show_history(chat, uid)
                        elif action == 'deposit':
                            deposit_info(chat, uid)
                        elif action == 'deposit_custom':
                            begin_deposit_input(chat, uid)
                        elif action.startswith('deposit_paid_'):
                            confirm_payment(chat, uid, int(action[len('deposit_paid_'):]))
                        elif action == 'deposit_cancel':
                            clear_deposit_input(uid)
                            send(chat, '\u2705 \u0110\u00e3 h\u1ee7y nh\u1eadp s\u1ed1 ti\u1ec1n.')
                        elif action.startswith('approve_'):
                            review_deposit(chat, uid, int(action.split('_', 1)[1]), True)
                        elif action.startswith('reject_'):
                            review_deposit(chat, uid, int(action.split('_', 1)[1]), False)
                        elif action == 'quantity_cancel':
                            clear_quantity_input(uid)
                            send(chat, '\u2705 \u0110\u00e3 h\u1ee7y ch\u1ecdn s\u1ed1 l\u01b0\u1ee3ng.')
                        elif action.startswith('quantity_'):
                            begin_quantity_input(chat, uid, int(action[len('quantity_'):]))
                        elif action.startswith('purchase_'):
                            _, pid_str, qty_str = action.split('_')
                            # Clear the button before purchase to discourage accidental repeat taps.
                            try:
                                api('editMessageReplyMarkup', {'chat_id': chat, 'message_id': q['message']['message_id'],
                                                               'reply_markup': {'inline_keyboard': []}})
                            except Exception as exc:
                                print('Cannot clear confirmation button:', repr(exc), flush=True)
                            buy(chat, uid, int(pid_str), int(qty_str), q['message']['message_id'])
                        elif action.startswith('buy_'):
                            begin_quantity_input(chat, uid, int(action[4:]))
                except Exception as e:
                    print('Update error:', repr(e), flush=True)
        except Exception as e:
            print('ERROR:', repr(e), flush=True)
            time.sleep(5)


if __name__ == '__main__':
    main()
