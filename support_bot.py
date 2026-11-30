import asyncio
import html
import logging
import os
import sqlite3
import time

from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from config import PROXY, SUPPORT_ADMIN_IDS as SUPPORT_ADMIN_IDS_RAW, SUPPORT_TOKEN as TOKEN

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("sapronem_support")

DB_PATH = os.getenv("SUPPORT_DB_PATH", "support.db")
USER_COOLDOWN = 15  # минимальный интервал между сообщениями от одного пользователя


def load_ids():
    raw = SUPPORT_ADMIN_IDS_RAW
    out = set()
    for value in raw.replace(";", ",").split(","):
        value = value.strip()
        if value.isdigit():
            out.add(int(value))
    return out


ADMIN_IDS = load_ids()
# Заглушка позволяет импортировать модуль до заполнения config.py; проверка в main().
session = AiohttpSession(proxy=PROXY) if PROXY else None
bot = Bot(
    token=TOKEN or "0:invalid_token",
    session=session,
    default=DefaultBotProperties(parse_mode="HTML"),
)
dp = Dispatcher()

conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cursor = conn.cursor()
user_cooldowns = {}


def init_db():
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        username TEXT DEFAULT '',
        full_name TEXT DEFAULT '',
        created_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'open',
        closed_at INTEGER
    )
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS ticket_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER NOT NULL,
        sender_id INTEGER NOT NULL,
        sender_role TEXT NOT NULL,
        summary TEXT NOT NULL,
        created_at INTEGER NOT NULL
    )
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS admin_message_map (
        message_id INTEGER PRIMARY KEY,
        ticket_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        admin_id INTEGER NOT NULL,
        kind TEXT NOT NULL
    )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_tickets_user_status ON tickets(user_id, status)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ticket_messages_ticket ON ticket_messages(ticket_id, id)")
    conn.commit()


def support_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✉️ Написать в поддержку", callback_data="support_start")],
    ])


def message_summary(message: types.Message) -> str:
    text = message.text or message.caption or ""
    if text.strip():
        return text.strip()
    return f"[{message.content_type}]"


def get_or_create_ticket(user: types.User):
    cursor.execute(
        "SELECT id FROM tickets WHERE user_id=? AND status='open' ORDER BY id DESC LIMIT 1",
        (user.id,),
    )
    row = cursor.fetchone()
    if row:
        ticket_id = row[0]
        cursor.execute(
            "UPDATE tickets SET username=?, full_name=? WHERE id=?",
            (user.username or "", user.full_name, ticket_id),
        )
        conn.commit()
        return ticket_id, False
    cursor.execute(
        "INSERT INTO tickets(user_id, username, full_name, created_at, status) VALUES(?,?,?,?, 'open')",
        (user.id, user.username or "", user.full_name, int(time.time())),
    )
    conn.commit()
    return cursor.lastrowid, True


def store_message(ticket_id: int, sender_id: int, role: str, summary: str):
    cursor.execute(
        "INSERT INTO ticket_messages(ticket_id,sender_id,sender_role,summary,created_at) VALUES(?,?,?,?,?)",
        (ticket_id, sender_id, role, summary[:2000], int(time.time())),
    )
    conn.commit()


def register_admin_message(message_id: int, ticket_id: int, user_id: int, admin_id: int, kind: str):
    cursor.execute(
        "INSERT OR REPLACE INTO admin_message_map(message_id,ticket_id,user_id,admin_id,kind) VALUES(?,?,?,?,?)",
        (message_id, ticket_id, user_id, admin_id, kind),
    )
    conn.commit()


def resolve_admin_reply(message_id: int):
    cursor.execute(
        "SELECT ticket_id, user_id FROM admin_message_map WHERE message_id=?",
        (message_id,),
    )
    return cursor.fetchone()


def user_ticket_header(user: types.User, ticket_id: int, summary: str, created: bool) -> str:
    parts = [
        "🆘 <b>" + ("Новый тикет" if created else "Новое сообщение") + f"</b> · <code>#{ticket_id}</code>",
        f"👤 {html.escape(user.full_name)}",
        f"🆔 <code>{user.id}</code>",
    ]
    if user.username:
        parts.append(f"🔗 @{html.escape(user.username)}")
    parts.append(f"🕐 {time.strftime('%d.%m %H:%M')}")
    parts.append(f"💬 {html.escape(summary[:200])}")
    return "\n".join(parts)


@dp.message(CommandStart(), F.chat.type == "private")
async def start(message: types.Message):
    await message.answer(
        "🛟 <b>Поддержка Sapronem</b>\n\n"
        "Есть вопрос, ошибка или предложение? Просто напиши сообщение сюда.\n\n"
        "📨 Мы передадим его разработчику и ответим прямо в этом чате.\n"
        "Можно отправить текст, фото, видео, документ или скриншот.\n\n"
        "Пожалуйста, опиши проблему подробнее — так помочь будет проще.\n\n"
        "Команды: <code>/status</code> — состояние тикета, <code>/id</code> — твой Telegram ID.",
        reply_markup=support_menu(),
    )


@dp.callback_query(F.data == "support_start")
async def support_start(callback: types.CallbackQuery):
    await callback.message.answer("✉️ <b>Напиши сообщение следующим сообщением.</b>")
    await callback.answer()


@dp.message(Command("status"), F.chat.type == "private")
async def ticket_status(message: types.Message):
    cursor.execute(
        "SELECT id, created_at FROM tickets WHERE user_id=? AND status='open' ORDER BY id DESC LIMIT 1",
        (message.from_user.id,),
    )
    row = cursor.fetchone()
    if not row:
        await message.answer("📭 Открытых обращений нет. Просто напиши сообщение — мы его получим.")
        return
    ticket_id, created_at = row
    cursor.execute("SELECT COUNT(*) FROM ticket_messages WHERE ticket_id=?", (ticket_id,))
    count = cursor.fetchone()[0]
    await message.answer(
        f"📨 Открыт тикет <code>#{ticket_id}</code> от {time.strftime('%d.%m %Y', time.localtime(created_at))}.\n"
        f"Всего сообщений: <b>{count}</b>."
    )


@dp.message(Command("id"), F.chat.type == "private")
async def show_id(message: types.Message):
    await message.answer(f"🆔 Твой Telegram ID: <code>{message.from_user.id}</code>")


@dp.message(Command("tickets"), F.chat.type == "private")
async def open_tickets(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    rows = cursor.execute(
        "SELECT id, user_id, full_name, created_at FROM tickets "
        "WHERE status='open' ORDER BY id DESC LIMIT 20"
    ).fetchall()
    if not rows:
        await message.answer("📭 Открытых тикетов нет.")
        return
    lines = ["📨 <b>Открытые тикеты</b>", ""]
    for ticket_id, user_id, full_name, created_at in rows:
        when = time.strftime("%d.%m %H:%M", time.localtime(created_at))
        lines.append(f"<code>#{ticket_id}</code> · {html.escape(full_name)} · <code>{user_id}</code> · {when}")
    lines.append("\nОтветь на сообщение тикета, чтобы отправить ответ.")
    await message.answer("\n".join(lines))


@dp.message(Command("close"), F.chat.type == "private", F.reply_to_message)
async def close_ticket(message: types.Message):
    if message.from_user.id not in ADMIN_IDS:
        return
    target = resolve_admin_reply(message.reply_to_message.message_id)
    if not target:
        await message.answer("⚠️ Не нашёл тикет для этого сообщения. Ответь на шапку или скопированное сообщение.")
        return
    ticket_id, user_id = target
    cursor.execute(
        "UPDATE tickets SET status='closed', closed_at=? WHERE id=?",
        (int(time.time()), ticket_id),
    )
    conn.commit()
    try:
        await bot.send_message(user_id, f"✅ Тикет <code>#{ticket_id}</code> закрыт. Если появятся вопросы — напиши снова.")
    except Exception:
        pass
    await message.answer(f"✅ Тикет <code>#{ticket_id}</code> закрыт.")


@dp.message(Command("close"), F.chat.type == "private")
async def close_ticket_hint(message: types.Message):
    if message.from_user.id not in ADMIN_IDS or message.reply_to_message:
        return
    await message.answer("⚠️ Ответь командой <code>/close</code> на сообщение тикета, который нужно закрыть.")


@dp.message(F.chat.type == "private", ~F.from_user.id.in_(ADMIN_IDS))
async def user_message(message: types.Message):
    raw_text = (message.text or "").strip()
    if raw_text.startswith("/"):
        return

    user = message.from_user
    now = time.time()
    last = user_cooldowns.get(user.id, 0)
    left = int(USER_COOLDOWN - (now - last) + 0.999)
    if left > 0:
        await message.answer(f"⏳ Подожди {left} сек. перед следующим сообщением в поддержку.")
        return
    user_cooldowns[user.id] = now

    ticket_id, created = get_or_create_ticket(user)
    summary = message_summary(message)
    store_message(ticket_id, user.id, "user", summary)
    header = user_ticket_header(user, ticket_id, summary, created)

    for admin_id in ADMIN_IDS:
        try:
            notice = await bot.send_message(admin_id, header)
            register_admin_message(notice.message_id, ticket_id, user.id, admin_id, "header")
            copied = await bot.copy_message(
                chat_id=admin_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
            register_admin_message(copied.message_id, ticket_id, user.id, admin_id, "message")
        except Exception:
            logger.exception("Не удалось передать обращение админу %s", admin_id)

    logger.info("Тикет #%s от пользователя %s: %s", ticket_id, user.id, summary[:80])
    await message.answer("✅ Сообщение отправлено в поддержку. Ответ придёт сюда.")


@dp.message(F.chat.type == "private", F.from_user.id.in_(ADMIN_IDS), F.reply_to_message)
async def admin_reply(message: types.Message):
    if (message.text or "").startswith("/"):
        return
    target = resolve_admin_reply(message.reply_to_message.message_id)
    if not target:
        await message.answer(
            "⚠️ Не нашёл пользователя для этого обращения.\n"
            "Ответь на шапку тикета или на скопированное сообщение пользователя."
        )
        return

    ticket_id, user_id = target
    summary = message_summary(message)
    store_message(ticket_id, message.from_user.id, "admin", summary)
    logger.info("Ответ админа %s по тикету #%s пользователю %s", message.from_user.id, ticket_id, user_id)

    try:
        await bot.copy_message(
            chat_id=user_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
        await message.answer("✅ Ответ отправлен пользователю.")
    except Exception:
        logger.exception("Не удалось отправить ответ пользователю %s", user_id)
        await message.answer("❌ Не удалось отправить ответ. Возможно, пользователь заблокировал бота.")
        return

    # Остальные админы видят ответ, чтобы не отвечать дважды.
    for admin_id in ADMIN_IDS - {message.from_user.id}:
        try:
            await bot.send_message(admin_id, f"💬 Ответ админа по тикету <code>#{ticket_id}</code>:")
            await bot.copy_message(
                chat_id=admin_id,
                from_chat_id=message.chat.id,
                message_id=message.message_id,
            )
        except Exception:
            logger.exception("Не удалось показать ответ админу %s", admin_id)


async def main():
    if not TOKEN:
        raise RuntimeError("SUPPORT_TOKEN не задан: впиши его в config.py")
    if not ADMIN_IDS:
        raise RuntimeError("SUPPORT_ADMIN_IDS не задан: впиши его в config.py")
    init_db()
    try:
        await bot.delete_webhook(drop_pending_updates=True)
    except TelegramNetworkError:
        print("[ОШИБКА] Нет соединения с Telegram API. Проверь прокси/VPN в config.py (PROXY) и интернет.")
        await bot.session.close()
        return
    print("[OK] Бот поддержки запущен и слушает сообщения...", flush=True)
    try:
        await dp.start_polling(bot)
    except TelegramNetworkError:
        print("[ОШИБКА] Соединение с Telegram API потеряно. Проверь прокси/VPN и попробуй снова.")


if __name__ == "__main__":
    asyncio.run(main())
