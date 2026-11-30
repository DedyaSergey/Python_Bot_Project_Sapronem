import asyncio
import time
import random
import logging
import html
import json
from aiogram import Bot, Dispatcher, F, types
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramNetworkError
from aiogram.filters import Command, CommandStart
from aiogram.types import FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton, LabeledPrice
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
import os
import database
import rp
import rights
import farm
import top
from config import ADMIN_IDS as ADMIN_IDS_RAW, DEV_IDS as DEV_IDS_RAW, PROXY, TOKEN

# Логи ошибок будут видны во вкладке "Deployments -> Logs" на Railway.
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

# Заглушка нужна только чтобы модуль импортировался до заполнения config.py;
# реальная проверка делается в main().
session = AiohttpSession(proxy=PROXY) if PROXY else None
bot = Bot(
    token=TOKEN or "0:invalid_token",
    session=session,
    default=DefaultBotProperties(parse_mode="HTML"),
)
dp = Dispatcher()

PROPOSED_MARRIAGES = {}

# Короткие кулдауны живут в памяти: после рестарта они сбрасываются,
# а дневные лимиты доходов хранятся в БД (см. database.minigame_claim).
RATE_LIMITS = {}


def rate_limit(key: str, user_id: int, chat_id: int, seconds: int) -> int:
    """Возвращает 0, если можно выполнять действие, иначе секунды ожидания."""
    now = time.time()
    bucket = (key, chat_id, user_id)
    last = RATE_LIMITS.get(bucket, 0)
    left = int(seconds - (now - last) + 0.999)
    if left > 0:
        return left
    RATE_LIMITS[bucket] = now
    if len(RATE_LIMITS) > 5000:
        for old_key, ts in list(RATE_LIMITS.items()):
            if now - ts > 86400:
                RATE_LIMITS.pop(old_key, None)
    return 0

RARITY_INFO = {
    1: ("⚪", "Обычная"),
    2: ("🟢", "Необычная"),
    3: ("🔵", "Редкая"),
    4: ("🟣", "Эпическая"),
    5: ("🟠", "Легендарная"),
}

def rarity_text(rarity: int) -> str:
    icon, name = RARITY_INFO.get(int(rarity), ("⭐", "Особая"))
    return f"{icon} {name} · {int(rarity)}/5"

AWARD_DEFS = [
    (1, "👏 Лайк", "За приятную помощь"),
    (1, "😊 Добряк", "За хорошее настроение"),
    (1, "💬 Душа чата", "За активность"),
    (1, "🌱 Поддержка", "За помощь новичкам"),
    (2, "⭐ Уважение", "За заметный вклад"),
    (2, "🎯 Точный игрок", "За полезность и меткость"),
    (2, "🎁 Даритель", "За щедрость"),
    (2, "🤝 Надёжный", "За взаимопомощь"),
    (3, "🔥 Огненный участник", "За мощную активность"),
    (3, "🏅 Герой группы", "За вклад в сообщество"),
    (3, "🧠 Мозг чата", "За полезные идеи"),
    (3, "🛡️ Защитник", "За поддержку участников"),
    (4, "👑 Легенда", "За выдающийся вклад"),
    (4, "🐉 Дракон чата", "За редкие достижения"),
    (4, "💎 Элита", "За исключительный вклад"),
    (4, "🌌 Звезда сообщества", "За влияние на группу"),
    (5, "🏆 Гранд-мастер", "Высшая награда группы"),
    (5, "👑 Вечная легенда", "Исключительная награда"),
    (5, "💠 Артефакт группы", "За событие, которое запомнили все"),
    (5, "🌠 Герой сезона", "Особая награда от администрации"),
]

# ID владельца/админов и разработчиков задаются в config.py:
# ADMIN_IDS = "123456789,987654321"
def parse_ids(raw):
    result = set()
    for value in str(raw).replace(";", ",").split(","):
        value = value.strip()
        if value.isdigit():
            result.add(int(value))
    return result

def load_admin_ids():
    return parse_ids(ADMIN_IDS_RAW)

ADMIN_IDS = load_admin_ids()

def is_owner(user_id: int) -> bool:
    return user_id in ADMIN_IDS

def load_dev_ids():
    return parse_ids(DEV_IDS_RAW)

DEV_IDS = load_dev_ids()

def is_developer(user_id: int) -> bool:
    return user_id in DEV_IDS

def group_feature_enabled(chat_id: int, key: str) -> bool:
    mapping={"farm":0,"quests":1,"seasons":2,"events":3,"economy":4}
    idx=mapping.get(key)
    if idx is None: return True
    if not database.feature_enabled(key, chat_id): return False
    return bool(database.get_group_settings(chat_id)[idx])

def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Статистика", callback_data="admin_stats"),
         InlineKeyboardButton(text="📈 Аналитика", callback_data="admin_analytics")],
        [InlineKeyboardButton(text="👤 Пользователь", callback_data="admin_user")],
        [InlineKeyboardButton(text="🏠 Группы", callback_data="admin_groups"),
         InlineKeyboardButton(text="📜 Действия", callback_data="admin_actions")],
        [InlineKeyboardButton(text="🛡️ Проверка прав", callback_data="admin_rights_help")],
        [InlineKeyboardButton(text="🏷️ Выдать титул", callback_data="admin_add_title"),
         InlineKeyboardButton(text="✏️ Сменить ник", callback_data="admin_nickname")],
        [InlineKeyboardButton(text="🔄 Обновить ID админов", callback_data="admin_reload")],
    ])

def dev_menu():
    status = "ВКЛ" if database.is_global_season_enabled() else "ВЫКЛ"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Проект", callback_data="dev_project_stats"),
         InlineKeyboardButton(text="🏠 Все группы", callback_data="dev_groups")],
        [InlineKeyboardButton(text="🚨 Алерты", callback_data="dev_alerts"),
         InlineKeyboardButton(text="📡 Мониторинг", callback_data="dev_monitor")],
        [InlineKeyboardButton(text="🚨 Центр событий", callback_data="dev_events"),
         InlineKeyboardButton(text="🩺 Состояние", callback_data="dev_health")],
        [InlineKeyboardButton(text="👮 Админы · активность", callback_data="dev_admin_online"),
         InlineKeyboardButton(text="📜 Действия админов", callback_data="dev_admin_actions")],
        [InlineKeyboardButton(text="🏅 Рейтинг админов", callback_data="dev_admin_rating"),
         InlineKeyboardButton(text="💾 Бэкап БД", callback_data="dev_backup")],
        [InlineKeyboardButton(text="🔎 Поиск журнала", callback_data="dev_log_search"),
         InlineKeyboardButton(text="📝 История изменений", callback_data="dev_change_history")],
        [InlineKeyboardButton(text="🌐 Глобальный сезон", callback_data="dev_global")],
        [InlineKeyboardButton(text="📦 Экономика", callback_data="dev_economy")],
        [InlineKeyboardButton(text="🧪 Функции", callback_data="dev_features"),
         InlineKeyboardButton(text="📦 Версии групп", callback_data="dev_group_versions")],
        [InlineKeyboardButton(text="🧹 Очистка БД", callback_data="dev_cleanup")],
        [InlineKeyboardButton(text="🔎 Пользователь", callback_data="dev_user_lookup")],
        [InlineKeyboardButton(text="🧪 Тестовый центр", callback_data="dev_sandbox")],
        [InlineKeyboardButton(text=f"🌐 Сезон: {status}", callback_data="dev_global_toggle")],
        [InlineKeyboardButton(text="✏️ Название сезона", callback_data="dev_global_name"),
         InlineKeyboardButton(text="🎁 Награды сезона", callback_data="dev_global_rewards")],
        [InlineKeyboardButton(text="⚡ Безлимитные сапы", callback_data="dev_add_sapy"),
         InlineKeyboardButton(text="➖ Забрать сапы", callback_data="dev_remove_sapy")],
        [InlineKeyboardButton(text="👑 Выдать VIP", callback_data="dev_add_vip"),
         InlineKeyboardButton(text="❌ Снять VIP", callback_data="dev_remove_vip")],
        [InlineKeyboardButton(text="💳 Платежи", callback_data="dev_payments"),
         InlineKeyboardButton(text="📢 Рассылка", callback_data="dev_broadcast")],
    ])

class AdminForm(StatesGroup):
    USER_ID = State()
    SAPY_ACTION = State()
    SAPY_AMOUNT = State()
    VIP_USER = State()
    VIP_DAYS = State()
    TITLE_ACTION = State()
    NICKNAME_ACTION = State()
    BROADCAST = State()

class DevForm(StatesGroup):
    GLOBAL_NAME = State()
    GLOBAL_REWARDS = State()
    SAPY_ACTION = State()

class GroupAdminForm(StatesGroup):
    PLAYER = State()
    AWARD = State()
    ANNOUNCEMENT = State()
    TEMPLATE = State()
    TEMPLATE_NAME = State()

class DevSearchForm(StatesGroup):
    QUERY = State()

# Покупка сапов за Telegram Stars. Цены указаны в Stars (XTR).
STAR_PACKAGES = {
    "50": {"stars": 50, "sapy": 500, "title": "💎 500 сапов"},
    "150": {"stars": 150, "sapy": 1650, "title": "💎 1 650 сапов"},
    "500": {"stars": 500, "sapy": 6000, "title": "💎 6 000 сапов"},
}

pending_quizzes = {}

class ProfileForm(StatesGroup):
    SET_NAME = State()
    SET_AGE = State()
    SET_CITY = State()
    SET_BIO = State()
    SET_PHOTO = State()

def private_menu(profile_exists=False):
    profile_button = "👤 Мой профиль" if profile_exists else "✨ Создать профиль"
    profile_callback = "menu_profile" if profile_exists else "create_profile"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=profile_button, callback_data=profile_callback),
         InlineKeyboardButton(text="🎮 Как играть", callback_data="menu_help")],
        [InlineKeyboardButton(text="💎 Магазин Sapronem", callback_data="menu_shop")],
        [InlineKeyboardButton(text="👑 Sapronem VIP", callback_data="menu_vip")],
        [InlineKeyboardButton(text="🎁 Пригласить друзей", callback_data="menu_ref")],
        [InlineKeyboardButton(text="➕ Добавить в группу", url="https://t.me/Sapronem_Bot?startgroup=true")],
    ])


def group_menu():
    # Постоянная клавиатура в сообщениях игры — только полезная ежедневная кнопка.
    # Полное меню показываем один раз при добавлении бота в группу.
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Бонус", callback_data="group_bonus")],
    ])


def group_onboarding_menu():
    # Полное меню только для приветственного сообщения после добавления бота.
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🌱 Ферма", callback_data="group_farm"), InlineKeyboardButton(text="🎁 Бонус", callback_data="group_bonus")],
        [InlineKeyboardButton(text="🏆 Топ", callback_data="group_top"), InlineKeyboardButton(text="📜 Задание", callback_data="group_quest")],
        [InlineKeyboardButton(text="👑 Сезон", callback_data="group_season"), InlineKeyboardButton(text="🎉 Событие", callback_data="group_event")],
        [InlineKeyboardButton(text="❓ Команды", callback_data="group_help")],
    ])



def group_admin_menu(chat_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📊 Статистика", callback_data=f"gadmin_stats:{chat_id}"),
         InlineKeyboardButton(text="📈 Аналитика", callback_data=f"gadmin_analytics:{chat_id}")],
        [InlineKeyboardButton(text="📅 Сравнить 7/30д", callback_data=f"gadmin_compare:{chat_id}"),
         InlineKeyboardButton(text="🚨 Мод-центр", callback_data=f"gadmin_modcenter:{chat_id}")],
        [InlineKeyboardButton(text="👥 Игроки", callback_data=f"gadmin_players:{chat_id}"),
         InlineKeyboardButton(text="📜 Журнал", callback_data=f"gadmin_log:{chat_id}")],
        [InlineKeyboardButton(text="🎁 Награды", callback_data=f"gadmin_awards:{chat_id}"),
         InlineKeyboardButton(text="🏆 Сезон", callback_data=f"gadmin_season:{chat_id}")],
        [InlineKeyboardButton(text="📢 Объявление", callback_data=f"gadmin_announce:{chat_id}"),
         InlineKeyboardButton(text="📋 Шаблоны", callback_data=f"gadmin_templates:{chat_id}")],
        [InlineKeyboardButton(text="🛡️ Модерация", callback_data=f"gadmin_moderation:{chat_id}"),
         InlineKeyboardButton(text="⚙️ Настройки", callback_data=f"gadmin_settings:{chat_id}")],
    ])

def group_moderation_menu(chat_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚠️ Варн", callback_data=f"gmod:warn:{chat_id}"),
         InlineKeyboardButton(text="🔇 Мут", callback_data=f"gmod:mute:{chat_id}")],
        [InlineKeyboardButton(text="🚫 Бан", callback_data=f"gmod:ban:{chat_id}"),
         InlineKeyboardButton(text="🧹 Удалить", callback_data=f"gmod:delete:{chat_id}")],
        [InlineKeyboardButton(text="⬅️ Админка", callback_data=f"gadmin_home:{chat_id}")],
    ])

def funny_admin_denial():
    return random.choice([
        "🚫 Доступ запрещён. Ты не админ!",
        "   Проверка админа... 0%... 0%... 0%. Отказано в доступе!.",
        "🔐 Секретная админов! Секрет в том, что тебе её нельзя нажимать ",
        "👀 Я бы пустил тебя в админов, но Telegram уже пожаловался на твою наглость.",
        " Админская магия не сработала. Нужен статус администратора группы.",
    ])

async def deny_group_admin_click(callback: types.CallbackQuery):
    try:
        msg = await callback.message.answer(funny_admin_denial())
        await asyncio.sleep(4)
        await msg.delete()
    except Exception:
        pass
    await callback.answer("Доступ только для админов", show_alert=False)


def group_settings_menu(chat_id: int):
    vals=database.get_group_settings(chat_id)
    names=[("farm_enabled","🌱 Ферма",vals[0]),("quests_enabled","📜 Задания",vals[1]),("seasons_enabled","🏆 Сезоны",vals[2]),("events_enabled","🎉 События",vals[3]),("economy_enabled","💎 Экономика",vals[4])]
    rows=[]
    for key,label,val in names:
        rows.append([InlineKeyboardButton(text=f"{label}: {'ВКЛ' if val else 'ВЫКЛ'}", callback_data=f"gset:{chat_id}:{key}")])
    rows.append([InlineKeyboardButton(text="⬅️ Админка", callback_data=f"gadmin_home:{chat_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

@dp.message(Command("admin"), F.chat.type.in_({"group","supergroup"}))
async def group_admin_command(message: types.Message, state: FSMContext):
    if not await rights.is_admin(bot, message.chat.id, message.from_user.id):
        await message.reply("❌ Эта панель доступна только администраторам группы.")
        return
    await state.clear()
    await message.reply("🛠️ <b>Настройка для администраторов группы</b>\n\nУправляй Sapronem в этой группе. Выдача сапов и глобальные функции находятся только у разработчика.", reply_markup=group_admin_menu(message.chat.id))

@dp.callback_query(F.data.startswith("gadmin_"))
async def group_admin_callbacks(callback: types.CallbackQuery, state: FSMContext):
    try:
        action, chat_id_s=callback.data.split(":",1); chat_id=int(chat_id_s)
    except Exception:
        await callback.answer("Ошибка", show_alert=True); return
    if not await rights.is_admin(bot, chat_id, callback.from_user.id):
        await deny_group_admin_click(callback); return
    database.touch_activity(callback.from_user.id, chat_id, count_message=False)
    await callback.answer()
    if action == "gadmin_home":
        await callback.message.edit_text("🛠️ <b>Настройка для администраторов группы</b>\n\nВыбери действие:", reply_markup=group_admin_menu(chat_id)); return
    if action == "gadmin_compare":
        st=database.admin_group_stats(chat_id)
        await callback.message.answer("📅 <b>Сравнение активности</b>\n\n" f"Текущие данные группы: 👥 {st['members']} · 💬 {st['messages']} · 🔥 {st['active']}\n\n<i>Полная история по периодам будет доступна по мере накопления статистики.</i>",reply_markup=group_admin_menu(chat_id)); return
    if action == "gadmin_modcenter":
        st=database.admin_group_stats(chat_id)
        await callback.message.answer("🚨 <b>Центр модерации</b>\n\n⚠️ Предупреждения: <b>"+str(st.get('warns',0))+"</b>\n\nИспользуй раздел 🛡️ Модерация для действий. Все действия админов попадают в журнал.",reply_markup=group_admin_menu(chat_id)); return
    if action == "gadmin_stats":
        st=database.admin_group_stats(chat_id)
        await callback.message.answer("📊 <b>Статистика группы</b>\n\n" f"👥 Участников Sapronem: <b>{st['members']}</b>\n" f"💬 Сообщений: <b>{st['messages']}</b>\n" f"🔥 Активных игроков: <b>{st['active']}</b>\n" f"🌱 Активных ферм: <b>{st['farms']}</b>\n" f"🏆 Игроков в сезоне: <b>{st['season_players']}</b>"); return
    if action == "gadmin_analytics":
        st=database.admin_group_stats(chat_id)
        top_msgs=database.get_top_messages(chat_id,5)
        lines=["📈 <b>Аналитика группы</b>","",f"💬 Всего сообщений: <b>{st['messages']}</b>",f"🔥 Активных игроков: <b>{st['active']}</b>",f"🌱 Активных ферм: <b>{st['farms']}</b>","","🏅 <b>Самые активные</b>"]
        if top_msgs:
            for i,(uid,name,count) in enumerate(top_msgs,1):
                display=database.get_display_name(uid,name)
                lines.append(f"{i}. <a href=\"tg://user?id={uid}\">{html.escape(display)}</a> — {count} соо")
        else: lines.append("Пока недостаточно данных.")
        await callback.message.answer("\n".join(lines)); return
    if action == "gadmin_players":
        await callback.message.answer(" <b>Игроки</b>\n\nОтветь командой <code>профиль</code> на сообщение игрока, чтобы открыть его карточку.\n\nДля быстрого просмотра можно использовать <code>топ</code> и <code>сезон</code>."); return
    if action == "gadmin_log":
        rows=database.admin_action_log(chat_id,15)
        if not rows:
            await callback.message.answer("📜 Журнал пока пуст."); return
        lines=["📜 <b>Последние действия админов</b>",""]
        for aid,act,target,amount,details,created in rows:
            dt=time.strftime("%d.%m %H:%M",time.localtime(created)); t=f" → <code>{target}</code>" if target else ""; a=f" · {amount} 💎" if amount else ""
            lines.append(f"👮 <code>{aid}</code> — {html.escape(act)}{t}{a}\n└ {html.escape(details or '')} · {dt}")
        await callback.message.answer("\n".join(lines)); return
    if action == "gadmin_awards":
        lines=["🎁 <b>Награды группы</b>","","Награждать можно только другого участника группы.","Ответь на его сообщение командой <code>награда НОМЕР</code>.","","Доступные награды:"]
        for i,(rarity,name,desc) in enumerate(AWARD_DEFS,1):
            lines.append(f"<code>{i}</code>. {rarity_text(rarity)} · <b>{html.escape(name)}</b> — {html.escape(desc)}")
        await callback.message.answer("\n".join(lines)); return
    if action == "gadmin_season":
        if not group_feature_enabled(chat_id,"seasons"):
            await callback.message.answer("🏆 Сезоны сейчас выключены в настройках группы."); return
        await callback.message.answer("🏆 <b>Сезон группы</b>\n\nИспользуйте <code>сезон</code> для текущего рейтинга. Глобальные сезоны и их награды настраиваются только разработчиком."); return
    if action == "gadmin_announce":
        await state.set_state(GroupAdminForm.ANNOUNCEMENT); await state.update_data(group_chat_id=chat_id)
        await callback.message.answer("📢 <b>Новое объявление</b>\n\nОтправь текст объявления одним сообщением. Оно будет красиво опубликовано в этой группе.\n\nДля отмены: <code>отмена</code>")
        return
    if action == "gadmin_templates":
        rows=database.get_group_templates(chat_id)
        lines=["📋 <b>Шаблоны объявлений</b>",""]
        if not rows: lines.append("Шаблонов пока нет.")
        else:
            for name,text in rows: lines.append(f"• <b>{html.escape(name)}</b> — {html.escape(text[:100])}")
        lines += ["", "Для создания шаблона отправь: <code>Название | Текст</code>"]
        await state.set_state(GroupAdminForm.TEMPLATE); await state.update_data(group_chat_id=chat_id)
        await callback.message.answer("\n".join(lines)); return
    if action == "gadmin_moderation":
        await callback.message.edit_text(" <b>Модерация</b>\n\nВыбери действие и следуй подсказке. Бот должен иметь нужные права администратора.", reply_markup=group_moderation_menu(chat_id)); return
    if action == "gadmin_settings":
        await callback.message.answer("⚙️ <b>Настройки группы</b>", reply_markup=group_settings_menu(chat_id)); return

@dp.callback_query(F.data.startswith("gmod:"))
async def group_moderation_callbacks(callback: types.CallbackQuery):
    try:
        _, action, chat_id_s = callback.data.split(":",2); chat_id=int(chat_id_s)
    except Exception:
        await callback.answer("Ошибка", show_alert=True); return
    if not await rights.is_admin(bot, chat_id, callback.from_user.id):
        await deny_group_admin_click(callback); return
    tips={
        "warn":"⚠️ Ответьте на сообщение игрока командой <code>варн</code>.",
        "mute":"🔇 Ответьте на сообщение игрока командой <code>мут 10</code> (минут).",
        "ban":"🚫 Ответьте на сообщение игрока командой <code>бан</code>.",
        "delete":"🧹 Ответьте на сообщение командой <code>удалить</code> или используй обычное удаление сообщения.",
    }
    if action == "home":
        await callback.answer(); await callback.message.edit_text("🛡️ <b>Модерация</b>", reply_markup=group_moderation_menu(chat_id)); return
    tip=tips.get(action)
    if not tip:
        await callback.answer("Неизвестное действие", show_alert=True); return
    await callback.answer(); await callback.message.answer(tip)

@dp.callback_query(F.data.startswith("gset:"))
async def group_setting_toggle(callback: types.CallbackQuery):
    try:
        _,chat_id_s,key=callback.data.split(":",2); chat_id=int(chat_id_s)
    except Exception:
        await callback.answer("Ошибка", show_alert=True); return
    if not await rights.is_admin(bot, chat_id, callback.from_user.id):
        await deny_group_admin_click(callback); return
    vals=database.get_group_settings(chat_id); mapping={"farm_enabled":0,"quests_enabled":1,"seasons_enabled":2,"events_enabled":3,"economy_enabled":4}
    idx=mapping.get(key)
    if idx is None: await callback.answer("Ошибка", show_alert=True); return
    database.set_group_setting(chat_id,key,not bool(vals[idx]))
    database.log_admin_action(chat_id,callback.from_user.id,"изменил настройку",details=key)
    await callback.answer("Настройка изменена")
    await callback.message.edit_reply_markup(reply_markup=group_settings_menu(chat_id))

@dp.message(Command("admin"), F.chat.type == "private")
async def admin_command(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await message.answer("❌ Доступ запрещён.")
        return
    await state.clear()
    await message.answer("🔐 <b>Панель администратора в боте Sapronem</b>\n\nВыбери действие:", reply_markup=admin_menu())

@dp.message(Command("dev"), F.chat.type == "private")
async def dev_command(message: types.Message, state: FSMContext):
    if not is_developer(message.from_user.id):
        await message.answer("❌ Нет доступа.")
        return
    await state.clear()
    name, _ = database.get_global_season_config()
    await message.answer(
        "🧬 <b>Developer Panel Sapronem</b>\n\n"
        f"🌐 Глобальный сезон: <b>{'ВКЛ' if database.is_global_season_enabled() else 'ВЫКЛ'}</b>\n"
        f"🏷️ Название: <b>{html.escape(name or 'не задано')}</b>\n\n"
        "⚠️ Здесь находятся функции, которые не должны попадать обычным администраторам.",
        reply_markup=dev_menu()
    )

@dp.callback_query(F.data == "admin_groups")
async def admin_groups(callback: types.CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("❌ Нет доступа", show_alert=True); return
    groups=database.admin_known_group_ids(30)
    lines=["🏠 <b>Группы Sapronem</b>",""]
    for gid in groups:
        try:
            chat=await bot.get_chat(gid); title=html.escape(chat.title or str(gid))
            st=database.admin_group_stats(gid)
            lines.append(f"• <b>{title}</b> · 👥 {st['members']} · 💬 {st['messages']}")
        except Exception:
            lines.append(f"• <code>{gid}</code> · ⚠️ недоступна")
    if len(lines)==2: lines.append("Групп пока нет.")
    await callback.message.answer("\n".join(lines),reply_markup=admin_menu()); await callback.answer()

@dp.callback_query(F.data == "admin_actions")
async def admin_actions(callback: types.CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("❌ Нет доступа", show_alert=True); return
    rows=database.admin_recent_actions_all(25); lines=["📜 <b>Последние действия админов</b>",""]
    for chat_id,admin_id,act,target,amount,details,created in rows:
        dt=time.strftime("%d.%m %H:%M",time.localtime(created)); extra=f" · {html.escape(details)}" if details else ""
        lines.append(f"🕐 {dt} · 👮 <code>{admin_id}</code> · {html.escape(act)}{extra} · <code>{chat_id}</code>")
    if len(lines)==2: lines.append("Действий пока нет.")
    await callback.message.answer("\n".join(lines),reply_markup=admin_menu()); await callback.answer()

@dp.callback_query(F.data == "admin_rights_help")
async def admin_rights_help(callback: types.CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("❌ Нет доступа", show_alert=True); return
    await callback.message.answer("🛡️ <b>Права</b>\n\nОбычная админка предназначена для безопасных действий проекта. Сапы, VIP, глобальные сезоны, платежи и рассылки остаются только в /dev.\n\nДля админов групп права проверяются по реальной роли Telegram в конкретной группе.",reply_markup=admin_menu()); await callback.answer()

@dp.callback_query(F.data == "admin_reload")
async def admin_reload(callback: types.CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer("❌ Нет доступа.", show_alert=True)
        return
    global ADMIN_IDS
    ADMIN_IDS = load_admin_ids()
    await callback.answer("✅ Список админов обновлён.", show_alert=True)

@dp.callback_query(F.data.startswith("dev_"))
async def dev_callbacks(callback: types.CallbackQuery, state: FSMContext):
    if not is_developer(callback.from_user.id):
        await callback.answer("❌ Нет доступа.", show_alert=True)
        return
    action = callback.data
    await callback.answer()
    if action == "dev_project_stats":
        s = database.admin_stats()
        await callback.message.answer(
            "📊 <b>Статистика проекта</b>\n\n"
            f"👤 Пользователей: <b>{s['users']}</b>\n"
            f"👥 Групп: <b>{s['groups']}</b>\n"
            f"💬 Сообщений: <b>{s['messages']}</b>\n"
            f"🔥 Активных 24ч: <b>{s['active_24h']}</b>\n"
            f"📅 Активных 7д: <b>{s['active_7d']}</b>\n"
            f"🌱 Посаженных культур: <b>{s['planted']}</b>\n"
            f"🏆 Игроков в сезоне: <b>{s['season_players']}</b>\n"
            f"🎁 Заданий сегодня: <b>{s['quests_today']}</b>\n"
            f"💳 Платежей: <b>{s['payments']}</b> · ⭐ Stars: <b>{s['stars']}</b>\n"
            f"👑 Активных VIP: <b>{s['vip']}</b>\n"
            f"💎 Сапов в экономике: <b>{s['sapy']}</b>")
    elif action == "dev_groups":
        groups = database.admin_known_group_ids(50)
        lines=["🏠 <b>Группы Sapronem</b>", ""]
        if not groups:
            lines.append("Групп пока не найдено.")
        else:
            for gid in groups:
                try:
                    chat = await bot.get_chat(gid)
                    title = html.escape(chat.title or str(gid))
                    members = database.admin_group_stats(gid)['members']
                    lines.append(f"• <b>{title}</b> · <code>{gid}</code> · 👥 {members}")
                except Exception:
                    st=database.admin_group_stats(gid)
                    lines.append(f"• <code>{gid}</code> · 👥 {st['members']} · ⚠️ недоступна")
        lines.append("\n<i>Показаны последние известные группы, максимум 50.</i>")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_alerts":
        rows=database.get_dev_alerts(25, unresolved_only=True)
        lines=["🚨 <b>Алерты разработчика</b>",""]
        if not rows: lines.append("🟢 Нерешённых алертов нет.")
        for aid,kind,cid,uid,details,created,resolved in rows:
            dt=time.strftime("%d.%m %H:%M",time.localtime(created))
            lines.append(f"⚠️ <b>#{aid}</b> · {dt} · <code>{cid}</code> · <code>{uid}</code>\n{html.escape(details)}")
        await callback.message.answer("\n".join(lines),)
    elif action == "dev_monitor":
        s=database.admin_stats()
        alerts=len(database.get_dev_alerts(100, unresolved_only=True))
        groups=database.admin_known_group_ids(100)
        lines=["📡 <b>Мониторинг проекта</b>","",f"🏠 Известных групп: <b>{len(groups)}</b>",f"👥 Активных 24ч: <b>{s['active_24h']}</b>",f"📅 Активных 7д: <b>{s['active_7d']}</b>",f"🚨 Нерешённых алертов: <b>{alerts}</b>","", "🟢 Бот работает, если Telegram API и БД отвечают."]
        await callback.message.answer("\n".join(lines),)
    elif action == "dev_events":
        rows = database.dev_recent_events(30)
        lines=["🚨 <b>Центр событий</b>", ""]
        if not rows:
            lines.append("Событий пока нет.")
        else:
            for created, kind, chat_id, user_id, details in rows:
                dt=time.strftime("%d.%m %H:%M", time.localtime(created))
                icon={"admin":"👮","group":"🏠","error":"🔴","system":"⚙️"}.get(kind,"🔔")
                lines.append(f"{icon} {dt} · <code>{user_id or '-'} </code> · {html.escape(details or kind)} · <code>{chat_id or 0}</code>")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_health":
        try:
            me=await bot.get_me()
            bot_ok=True
            bot_name=me.username or me.full_name
        except Exception:
            bot_ok=False; bot_name="неизвестно"
        db_ok=True
        db_info=""
        try:
            database.health_check()
            db_info="OK"
        except Exception as e:
            db_ok=False; db_info=str(e)[:80]
        await callback.message.answer(
            "🩺 <b>Состояние Sapronem</b>\n\n"
            f"{'🟢' if bot_ok else '🔴'} Telegram API: <b>{html.escape(str(bot_name))}</b>\n"
            f"{'🟢' if db_ok else '🔴'} База данных: <b>{html.escape(db_info)}</b>\n"
            f"💾 DB_PATH: <code>{html.escape(database.DB_PATH)}</code>\n"
            f"🕐 Проверено: <b>{time.strftime('%d.%m.%Y %H:%M:%S')}</b>")
    elif action == "dev_admin_rating":
        rows=database.admin_action_rating(20)
        lines=["🏅 <b>Рейтинг админов</b>", "", "Количество действий за всё время"]
        if not rows:
            lines.append("Пока нет действий.")
        else:
            for i,(admin_id,count,last_seen) in enumerate(rows,1):
                dt=time.strftime("%d.%m %H:%M", time.localtime(last_seen)) if last_seen else "—"
                lines.append(f"{i}. 👮 <code>{admin_id}</code> · <b>{count}</b> действий · последнее {dt}")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_backup":
        try:
            path = database.create_db_backup()
            size_mb = os.path.getsize(path) / (1024 * 1024)
            caption = (f"💾 <b>Резервная копия создана</b>\n\n"
                       f"<code>{html.escape(os.path.basename(path))}</code> · {size_mb:.1f} МБ")
            try:
                await callback.message.answer_document(FSInputFile(path), caption=caption)
            except Exception:
                logger.exception("Не удалось отправить бэкап документом")
                await callback.message.answer(caption + "\n\n⚠️ Не удалось отправить файлом — он сохранён на диске сервера.")
        except Exception as e:
            await callback.message.answer(f"❌ Не удалось создать бэкап: <code>{html.escape(str(e)[:300])}</code>")
    if action == "dev_admin_online":
        groups = database.admin_known_group_ids(80)
        admins = {}
        checked = 0
        for gid in groups:
            try:
                members = await bot.get_chat_administrators(gid)
                checked += 1
                for m in members:
                    if getattr(m, "user", None) and not m.user.is_bot:
                        admins[m.user.id] = (m.user.full_name, m.user.username)
            except Exception:
                continue
        now = int(time.time())
        recent = []
        for uid, (name, username) in admins.items():
            last_seen, last_chat, msg_count = database.admin_user_activity(uid)
            age = now - last_seen if last_seen else 10**9
            if age <= 6 * 3600:
                recent.append((age, uid, name, username, msg_count))
        recent.sort(key=lambda x: x[0])
        lines = ["👮 <b>Активность администраторов</b>", "", "🟢 — активность ≤ 5 минут", "🟡 — активность ≤ 1 часа", "⚪ — активность сегодня", ""]
        if not recent:
            lines.append("Пока не вижу активности админов в известных группах.")
        else:
            for age, uid, name, username, msg_count in recent[:25]:
                icon = "🟢" if age <= 300 else ("🟡" if age <= 3600 else "⚪")
                who = f"@{html.escape(username)}" if username else html.escape(name)
                when = "сейчас" if age < 60 else (f"{age//60} мин назад" if age < 3600 else f"{age//3600} ч назад")
                lines.append(f"{icon} <b>{who}</b> · {when} · 💬 {msg_count}")
        lines.append(f"\n🔎 Проверено групп: <b>{checked}</b>")
        lines.append("\n<i>Это не точный Telegram-статус online: Bot API не раскрывает его. Здесь показывается последняя активность, которую видел бот.</i>")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_admin_actions":
        rows = database.admin_recent_actions_all(30)
        lines = ["📜 <b>Последние действия администраторов</b>", ""]
        if not rows:
            lines.append("Действий пока нет.")
        else:
            for chat_id, admin_id, act, target_id, amount, details, created in rows:
                dt = time.strftime("%d.%m %H:%M", time.localtime(created))
                target = f" → <code>{target_id}</code>" if target_id else ""
                extra = f" · {html.escape(details)}" if details else ""
                amount_txt = f" · {amount}" if amount else ""
                lines.append(f"🕐 {dt} · 👮 <code>{admin_id}</code> · {html.escape(act)}{target}{amount_txt}{extra} · чат <code>{chat_id}</code>")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_log_search":
        await state.set_state(DevSearchForm.QUERY)
        await callback.message.answer("🔎 <b>Поиск по журналу</b>\n\nВведи ID админа, ID группы или слово из действия.\nНапример: <code>123456789</code> или <code>награда</code>\n\nДля отмены: <code>отмена</code>")
    elif action == "dev_change_history":
        rows=database.get_dev_changes(30)
        lines=["📝 <b>История изменений разработчика</b>",""]
        if not rows: lines.append("Изменений пока нет.")
        for did,act,details,created in rows:
            dt=time.strftime("%d.%m %H:%M",time.localtime(created)); extra=f" — {html.escape(details)}" if details else ""
            lines.append(f"🕐 {dt} · 👤 <code>{did}</code> · {html.escape(act)}{extra}")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_economy":
        s=database.admin_stats()
        await callback.message.answer("📦 <b>Экономика проекта</b>\n\n"
            f"💎 Сапов в кошельках: <b>{s['sapy']}</b>\n"
            f"⭐ Stars: <b>{s['stars']}</b>\n"
            f"💳 Платежей: <b>{s['payments']}</b>\n"
            "🛡️ Лимит админов: <b>300 💎/нед.</b>\n\n"
            "Сильные операции выполняются только через Developer Panel.")
    elif action == "dev_user_lookup":
        await state.set_state(AdminForm.USER_ID)
        await callback.message.answer("🔎 Отправь Telegram ID пользователя для расширенной карточки.\n\nДля отмены: <code>отмена</code>")
    elif action == "dev_sandbox":
        await callback.message.answer("🧪 <b>Тестовый центр</b>\n\nБезопасные тесты: профиль, коллекция, уровень, мастерство и интерфейс.\n\n💡 Сильные операции с валютой и VIP здесь специально не выполняются автоматически — чтобы случайный клик не изменил экономику.",)
    elif action == "dev_features":
        rows=database.get_feature_flags()
        lines=["🧪 <b>Управление функциями</b>","", "Формат: кнопки меняют состояние функции. Процент rollout хранится для будущих A/B тестов.",""]
        if not rows:
            for key in ["quests","events","clans","cosmetics","minigames","player_path"]: database.set_feature_flag(key,True,100)
            rows=database.get_feature_flags()
        for key,en,rollout,updated in rows:
            lines.append(f"{'🟢' if en else '🔴'} <code>{html.escape(key)}</code> · {rollout}%")
        await callback.message.answer("\n".join(lines)+"\n\nЧтобы изменить: напиши в /dev <code>функция on/off</code>.")
    elif action == "dev_group_versions":
        groups=database.admin_known_group_ids(50); lines=["📦 <b>Версии групп</b>",""]
        for gid in groups:
            database.set_group_version(gid,'1.22')
            try: title=html.escape((await bot.get_chat(gid)).title or str(gid))
            except Exception: title=str(gid)
            lines.append(f"• <b>{title}</b> · <code>{gid}</code> · 1.22")
        if len(lines)==2: lines.append("Групп пока нет.")
        await callback.message.answer("\n".join(lines))
    elif action == "dev_cleanup":
        preview=database.cleanup_preview()
        await callback.message.answer("🧹 <b>Очистка базы</b>\n\nПредпросмотр старых данных (>180 дней):\n"+"\n".join(f"• {k}: <b>{v}</b>" for k,v in preview.items())+"\n\nДля удаления используй в ЛС разработчика: <code>очистить 180</code>.")
    elif action == "dev_global":
        name, rewards = database.get_global_season_config()
        await callback.message.answer(
            "🌐 <b>Настройка глобального сезона</b>\n\n"
            f"🏷️ Название: <b>{html.escape(name or 'не задано')}</b>\n"
            f"🎁 Награды: <b>{'настроены' if rewards else 'по умолчанию'}</b>\n\n"
            "Название и награды доступны только разработчику.\n"
            "Награды вводятся диапазонами мест.")
    elif action == "dev_global_toggle":
        enabled = database.toggle_global_season()
        database.add_dev_change(callback.from_user.id, "глобальный сезон", "включён" if enabled else "выключен")
        await callback.message.answer(
            ("🌐 <b>Глобальный сезон включён.</b>\n\n"
             f"🏷️ {html.escape(database.get_global_season_config()[0] or 'Глобальный сезон')}\n"
             "Теперь очки суммируются из всех групп.") if enabled else
            "🏠 <b>Глобальный сезон выключен.</b>\nРейтинг снова отдельный по группам.")
    elif action == "dev_global_name":
        await state.set_state(DevForm.GLOBAL_NAME)
        await callback.message.answer("✏️ Введи публичное название глобального сезона.\nНапример: <code>Битва легенд</code>\nДля стандартного названия: <code>-</code>")
    elif action == "dev_global_rewards":
        await state.set_state(DevForm.GLOBAL_REWARDS)
        await callback.message.answer(
            "🎁 <b>Награды глобального сезона</b>\n\n"
            "Формат: <code>место=монеты/сапы</code> или <code>от-до=монеты/сапы</code>.\n\n"
            "Пример:\n<code>1=2000/200\n2=1500/150\n3=1000/100\n4-5=700/70\n6-10=500/50\n11-20=300/30\n21-50=150/15</code>\n\n"
            "Чтобы вернуть стандартные награды: <code>-</code>")
    elif action == "dev_add_sapy":
        await state.set_state(DevForm.SAPY_ACTION); await state.update_data(sapy_sign=1)
        await callback.message.answer("⚡ <b>Безлимитная выдача сапов</b>\nВведи: <code>ID количество</code>")
    elif action == "dev_remove_sapy":
        await state.set_state(DevForm.SAPY_ACTION); await state.update_data(sapy_sign=-1)
        await callback.message.answer("➖ Введи: <code>ID количество</code>")
    elif action == "dev_add_vip":
        await state.set_state(AdminForm.VIP_USER); await state.update_data(vip_action="add")
        await callback.message.answer("👑 Введи ID пользователя и количество дней: <code>ID дни</code>")
    elif action == "dev_remove_vip":
        await state.set_state(AdminForm.VIP_USER); await state.update_data(vip_action="remove")
        await callback.message.answer("❌ Введи Telegram ID пользователя:")
    elif action == "dev_payments":
        rows = database.admin_payment_history()
        if not rows:
            await callback.message.answer("💳 Платежей пока нет.")
        else:
            lines=["💳 <b>Последние платежи</b>",""]
            for uid, stars, sapy, payload, created in rows:
                dt=time.strftime("%d.%m.%Y %H:%M", time.localtime(created))
                lines.append(f"👤 <code>{uid}</code> — ⭐ {stars} → 💎 {sapy} — {dt}")
            await callback.message.answer("\n".join(lines))
    elif action == "dev_broadcast":
        await state.set_state(AdminForm.BROADCAST)
        await callback.message.answer("📢 Отправь текст рассылки. Для отмены: <code>отмена</code>")
@dp.message(DevForm.GLOBAL_NAME, F.chat.type == "private")
async def dev_global_name_action(message: types.Message, state: FSMContext):
    if not is_developer(message.from_user.id): await state.clear(); return
    value=(message.text or "").strip(); name="" if value=="-" else value[:64]
    database.set_global_season_config(season_name=name)
    database.add_dev_change(message.from_user.id, "изменил название глобального сезона", name or "сброшено")
    await state.clear(); await message.answer(f"✅ Название сохранено: <b>{html.escape(name or 'Глобальный сезон')}</b>")

@dp.message(DevForm.GLOBAL_REWARDS, F.chat.type == "private")
async def dev_global_rewards_action(message: types.Message, state: FSMContext):
    if not is_developer(message.from_user.id): await state.clear(); return
    raw=(message.text or "").strip()
    if raw=="-":
        database.set_global_season_config(rewards_json=""); database.add_dev_change(message.from_user.id, "сбросил награды глобального сезона"); await state.clear()
        await message.answer("✅ Кастомные награды сброшены. Используются стандартные."); return
    rows=[]
    try:
        for line in raw.splitlines():
            line=line.strip()
            if not line: continue
            left,right=line.split("=",1); coins_s,sapy_s=right.strip().split("/",1)
            if "-" in left:
                a,b=left.strip().split("-",1); start,end=int(a),int(b)
            else: start=end=int(left.strip())
            coins,sapy=int(coins_s),int(sapy_s)
            if start<1 or end<start or end>100 or coins<0 or sapy<0: raise ValueError
            rows.append([start,end,coins,sapy])
        rows.sort(key=lambda x:x[0])
        if not rows or rows[0][0]!=1 or rows[-1][1]<50: raise ValueError
        for a,b in zip(rows,rows[1:]):
            if b[0]<=a[1]: raise ValueError
    except Exception:
        await message.answer("❌ Формат неверный. Пример: <code>1=2000/200</code> или <code>4-5=700/70</code>."); return
    database.set_global_season_config(rewards_json=json.dumps(rows, ensure_ascii=False))
    database.add_dev_change(message.from_user.id, "изменил награды глобального сезона", raw[:500])
    await state.clear(); await message.answer("✅ Награды глобального сезона сохранены.")

@dp.message(DevForm.SAPY_ACTION, F.chat.type == "private")
async def dev_sapy_action(message: types.Message, state: FSMContext):
    if not is_developer(message.from_user.id): await state.clear(); return
    parts=(message.text or "").split()
    if len(parts)!=2 or not all(x.isdigit() for x in parts): await message.answer("❌ Формат: <code>ID количество</code>"); return
    uid,amount=map(int,parts); data=await state.get_data(); amount*=data.get("sapy_sign",1)
    balance=database.admin_add_sapy(uid,amount); await state.clear()
    await message.answer(f"⚡ Баланс <code>{uid}</code> изменён на <b>{amount:+d} 💎</b>.\nТеперь: <b>{balance} 💎</b>")


@dp.callback_query(F.data.startswith("admin_"))
async def admin_callbacks(callback: types.CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer("❌ Нет доступа.", show_alert=True)
        return
    action = callback.data
    await callback.answer()
    if action == "admin_stats":
        s = database.admin_stats()
        await callback.message.answer(
            "📊 <b>Статистика Sapronem</b>\n\n"
            f"👤 Пользователи: <b>{s['users']}</b>\n"
            f"📝 Профили: <b>{s['profiles']}</b>\n"
            f"👥 Группы: <b>{s['groups']}</b>\n"
            f"💬 Сообщения: <b>{s['messages']}</b>\n"
            f"🔥 Активных за 24ч: <b>{s['active_24h']}</b>\n"
            f"📅 Активных за 7д: <b>{s['active_7d']}</b>\n"
            f"💎 Сапов в кошельках: <b>{s['sapy']}</b>\n"
            f"👑 Активных VIP: <b>{s['vip']}</b>\n"
            f"💳 Платежей Stars: <b>{s['payments']}</b>\n"
            f"⭐ Получено Stars: <b>{s['stars']}</b>"
        )
    elif action == "admin_analytics":
        s = database.admin_stats()
        refs = database.admin_top_referrers(5)
        ref_lines = []
        for i, (uid, count) in enumerate(refs, 1):
            ref_lines.append(f"{i}. <code>{uid}</code> — {count} приглаш.")
        ref_text = "\n".join(ref_lines) if ref_lines else "Пока нет рефералов."
        conversion = (s['profiles'] / s['users'] * 100) if s['users'] else 0
        avg_msgs = (s['messages'] / s['memberships']) if s['memberships'] else 0
        await callback.message.answer(
            "📈 <b>Аналитика Sapronem</b>\n\n"
            f"🔥 DAU (24ч): <b>{s['active_24h']}</b>\n"
            f"📅 WAU (7д): <b>{s['active_7d']}</b>\n"
            f"👤 Всего пользователей: <b>{s['users']}</b>\n"
            f"📝 Создали профиль: <b>{s['profiles']}</b> ({conversion:.1f}%)\n"
            f"👥 Групп: <b>{s['groups']}</b>\n"
            f"💬 Всего сообщений: <b>{s['messages']}</b>\n"
            f"📊 В среднем сообщений на участника чатов: <b>{avg_msgs:.1f}</b>\n"
            f"🎯 Игроков в текущем сезоне: <b>{s['season_players']}</b>\n"
            f"📜 Заданий забрано сегодня: <b>{s['quests_today']}</b>\n"
            f"🌱 Посаженных культур сейчас: <b>{s['planted']}</b>\n"
            f"👥 Пришли по рефералам: <b>{s['referred_users']}</b>\n\n"
            "🏆 <b>Топ рефереров</b>\n" + ref_text + "\n\n"
            f"💎 Сапов в экономике: <b>{s['sapy']}</b>\n"
            f"👑 Активных VIP: <b>{s['vip']}</b>\n"
            f"⭐ Stars получено: <b>{s['stars']}</b>"
        )
    elif action in ("admin_global_season", "admin_add_sapy", "admin_remove_sapy", "admin_add_vip", "admin_remove_vip", "admin_payments", "admin_broadcast"):
        await callback.message.answer("🔒 Эта функция доступна только в <code>/dev</code>.")
    elif action == "admin_user":
        await state.set_state(AdminForm.USER_ID)
        await callback.message.answer("👤 Введи Telegram ID пользователя:")
    elif action == "admin_add_title":
        await state.set_state(AdminForm.TITLE_ACTION)
        await callback.message.answer("🏷️ Введи через |: <code>ID | Титул</code>\nНапример: <code>123456789 | 🐉 Дракон</code>\n\nВарианты: 👑 Легенда · 🐉 Дракон · 🔥 Огненный · ⚡ Молния · 🌙 Ночной · 💎 Богатей · 🐺 Волк · 🏆 Чемпион")
    elif action == "admin_nickname":
        await state.set_state(AdminForm.NICKNAME_ACTION)
        await callback.message.answer("✏️ Введи через |: <code>ID | Ник</code>\nЧтобы сбросить ник: <code>ID | -</code>")
    elif action == "admin_payments":
        rows = database.admin_payment_history()
        if not rows:
            await callback.message.answer("💳 Платежей пока нет.")
            return
        lines = ["💳 <b>Последние платежи</b>\n"]
        for uid, stars, sapy, payload, created in rows:
            dt = time.strftime("%d.%m.%Y %H:%M", time.localtime(created))
            lines.append(f"👤 <code>{uid}</code> — ⭐ {stars} → 💎 {sapy} — {dt}")
        await callback.message.answer("\n".join(lines))
    elif action == "admin_broadcast":
        await state.set_state(AdminForm.BROADCAST)
        await callback.message.answer("📢 Отправь текст рассылки одним сообщением.\n\nДля отмены: <code>отмена</code>")

@dp.message(AdminForm.USER_ID, F.chat.type == "private")
async def admin_find_user(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear(); return
    if not message.text or not message.text.strip().isdigit():
        await message.answer("❌ Нужен числовой Telegram ID.")
        return
    uid = int(message.text.strip())
    profile, premium, referrals = database.admin_user(uid)
    name = profile[0] if profile else "нет профиля"
    display_name = database.get_display_name(uid, name)
    title = database.get_user_title(uid)
    vip_until = premium[1]
    vip = time.strftime("%d.%m.%Y %H:%M", time.localtime(vip_until)) if vip_until > int(time.time()) else "нет"
    await state.clear()
    title_line = f"Титул: <b>{html.escape(title)}</b>\n" if title else "Титул: <i>нет</i>\n"
    lvl,cur,need,xp=database.get_level_progress(uid)
    tcount,acount,icount=database.get_collection_stats(uid)
    mastery=database.get_mastery(uid)
    mastery_line = ", ".join(f"{k}: {lv}" for k,_xp,lv in mastery[:4]) if mastery else "пока нет"
    await message.answer(
        "👤 <b>Пользователь</b>\n\n"
        f"ID: <code>{uid}</code>\n"
        f"Ник: <b>{html.escape(display_name)}</b>\n"
        f"{title_line}"
        f"💎 Сапы: <b>{premium[0]}</b>\n"
        f"👑 VIP до: <b>{vip}</b>\n"
        f"👥 Пригласил: <b>{referrals}</b>\n"
        f"⭐ Уровень: <b>{lvl}</b> · XP {cur}/{need}\n"
        f"🧩 Коллекция: <b>{tcount}</b> титулов · <b>{acount}</b> достижений · <b>{icount}</b> предметов\n"
        f"🏅 Мастерство: <b>{html.escape(mastery_line)}</b>"
    )

@dp.message(AdminForm.SAPY_ACTION, F.chat.type == "private")
async def admin_sapy_action(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear(); return
    parts = (message.text or "").split()
    if len(parts) != 2 or not all(x.isdigit() for x in parts):
        await message.answer("❌ Формат: <code>ID количество</code>")
        return
    uid, amount = map(int, parts)
    if amount <= 0:
        await message.answer("❌ Количество должно быть больше 0.")
        return
    remaining = database.admin_sapy_weekly_remaining(message.from_user.id)
    if amount > remaining:
        await message.answer(f"❌ Осталось выдать только <b>{remaining} 💎</b> на этой неделе. Лимит: <b>300 💎/нед.</b>")
        return
    ok, used, balance = database.admin_add_sapy_limited(message.from_user.id, uid, amount)
    if not ok:
        await message.answer("❌ Недельный лимит превышен.")
        return
    await state.clear()
    await message.answer(f"✅ Пользователю <code>{uid}</code> выдано <b>+{amount} 💎</b>.\n📊 Использовано: <b>{used}/300</b> за неделю.\nБаланс: <b>{balance} 💎</b>")

@dp.message(AdminForm.VIP_USER, F.chat.type == "private")
async def admin_vip_action(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear(); return
    data = await state.get_data()
    parts = (message.text or "").split()
    if data.get("vip_action") == "remove":
        if len(parts) != 1 or not parts[0].isdigit():
            await message.answer("❌ Нужен Telegram ID.")
            return
        uid = int(parts[0])
        database.admin_remove_vip(uid)
        await state.clear()
        await message.answer(f"❌ VIP снят с <code>{uid}</code>.")
        return
    if len(parts) != 2 or not all(x.isdigit() for x in parts):
        await message.answer("❌ Формат: <code>ID дни</code>")
        return
    uid, days = map(int, parts)
    until = database.admin_set_vip_days(uid, days)
    await state.clear()
    await message.answer(f"👑 VIP выдан пользователю <code>{uid}</code> на <b>{days} дней</b>.\nДо: <b>{time.strftime('%d.%m.%Y %H:%M', time.localtime(until))}</b>")

@dp.message(AdminForm.TITLE_ACTION, F.chat.type == "private")
async def admin_title_action(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear(); return
    parts = (message.text or "").split("|", 1)
    if len(parts) != 2 or not parts[0].strip().isdigit() or not parts[1].strip():
        await message.answer("❌ Формат: <code>ID | Титул</code>")
        return
    uid = int(parts[0].strip())
    title = parts[1].strip()
    database.admin_grant_title(uid, title, equip=True)
    database.log_admin_action(0, message.from_user.id, "выдал титул", uid, details=title)
    await state.clear()
    await message.answer(f"✅ Титул <b>{html.escape(title)}</b> выдан <code>{uid}</code> и установлен.")

@dp.message(AdminForm.NICKNAME_ACTION, F.chat.type == "private")
async def admin_nickname_action(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear(); return
    parts = (message.text or "").split("|", 1)
    if len(parts) != 2 or not parts[0].strip().isdigit():
        await message.answer("❌ Формат: <code>ID | Ник</code>")
        return
    uid = int(parts[0].strip())
    nickname = parts[1].strip()
    if nickname == "-":
        database.clear_custom_nickname(uid)
        database.log_admin_action(0, message.from_user.id, "сбросил ник", uid)
        result = "сброшен — снова используется имя Telegram"
    else:
        if len(nickname) > 32:
            await message.answer("❌ Ник максимум 32 символа.")
            return
        database.set_custom_nickname(uid, nickname)
        result = f"установлен: <b>{html.escape(nickname)}</b>"
    await state.clear()
    await message.answer(f"✏️ Ник пользователя <code>{uid}</code> {result}.")

@dp.message(AdminForm.BROADCAST, F.chat.type == "private")
async def admin_broadcast(message: types.Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        await state.clear(); return
    if (message.text or "").strip().lower() == "отмена":
        await state.clear()
        await message.answer("❌ Рассылка отменена.")
        return
    text = message.html_text
    user_ids = database.admin_all_user_ids()
    sent = failed = 0
    await message.answer(f"📢 Начинаю рассылку для <b>{len(user_ids)}</b> пользователей...")
    for uid in user_ids:
        try:
            await bot.send_message(uid, text)
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.04)
    await state.clear()
    await message.answer(f"✅ Рассылка завершена.\n\n📨 Отправлено: <b>{sent}</b>\n⚠️ Не доставлено: <b>{failed}</b>", reply_markup=admin_menu())

@dp.message(DevSearchForm.QUERY)
async def dev_search_query(message: types.Message, state: FSMContext):
    if not is_developer(message.from_user.id): return
    q=(message.text or "").strip()
    if not q:
        await message.answer("🔎 Введи ID админа, ID группы или слово из действия (или <code>отмена</code>).")
        return
    if q.lower()=="отмена": await state.clear(); await message.answer("❌ Поиск отменён.", reply_markup=dev_menu()); return
    rows=database.admin_recent_actions_all(100)
    lines=["🔎 <b>Результаты поиска</b>",""]
    for chat_id,admin_id,act,target,amount,details,created in rows:
        blob=f"{chat_id} {admin_id} {act} {target or ''} {details or ''}"
        if q.lower() in blob.lower():
            dt=time.strftime("%d.%m %H:%M",time.localtime(created)); lines.append(f"🕐 {dt} · 👮 <code>{admin_id}</code> · {html.escape(act)} · чат <code>{chat_id}</code>{' · '+html.escape(details) if details else ''}")
        if len(lines)>=31: break
    if len(lines)==2: lines.append("Ничего не найдено.")
    await state.clear(); await message.answer("\n".join(lines), reply_markup=dev_menu())

@dp.message(GroupAdminForm.ANNOUNCEMENT)
async def group_announcement_input(message: types.Message, state: FSMContext):
    data=await state.get_data(); chat_id=int(data.get("group_chat_id",0))
    if not chat_id or not await rights.is_admin(bot,chat_id,message.from_user.id): await state.clear(); return
    raw=(message.text or "").strip()
    if raw.lower()=="отмена": await state.clear(); await message.answer("❌ Отменено."); return
    if not raw:
        await message.answer("📢 Отправь текст объявления одним сообщением (или <code>отмена</code>).")
        return
    text=raw
    template_name=None
    if text.lower().startswith("шаблон:"):
        parts=text.split("\n",1); first=parts[0].split(":",1)[1].strip(); template_name=first or None; text=parts[1].strip() if len(parts)>1 else ""
    if template_name and text: database.save_group_template(chat_id,template_name,text)
    await bot.send_message(chat_id, f"📢 <b>Объявление</b>\n\n{html.escape(text)}")
    database.log_admin_action(chat_id,message.from_user.id,"опубликовал объявление",details=template_name or "без шаблона")
    await state.clear(); await message.answer("✅ Объявление опубликовано в группе.")

@dp.message(GroupAdminForm.TEMPLATE)
async def group_template_input(message: types.Message, state: FSMContext):
    data=await state.get_data(); chat_id=int(data.get("group_chat_id",0))
    if (message.text or "").strip().lower()=="отмена": await state.clear(); await message.answer("❌ Отменено."); return
    raw=(message.text or "").strip()
    if not raw:
        await message.answer("📋 Формат: <code>Название | Текст шаблона</code> (или <code>отмена</code>).")
        return
    if "|" not in raw:
        await message.answer("Формат: <code>Название | Текст шаблона</code>"); return
    name,text=map(str.strip,raw.split("|",1));
    if not name or not text: await message.answer("❌ Название и текст обязательны."); return
    database.save_group_template(chat_id,name,text); database.log_admin_action(chat_id,message.from_user.id,"создал шаблон",details=name)
    await state.clear(); await message.answer(f"✅ Шаблон <b>{html.escape(name)}</b> сохранён.")

@dp.pre_checkout_query()
async def pre_checkout_handler(query: types.PreCheckoutQuery):
    payload = query.invoice_payload or ""
    if not payload.startswith("sapy_"):
        await query.answer(ok=False, error_message="Неизвестный товар.")
        return
    key = payload.removeprefix("sapy_")
    pkg = STAR_PACKAGES.get(key)
    if not pkg or query.currency != "XTR" or query.total_amount != pkg["stars"]:
        await query.answer(ok=False, error_message="Параметры заказа не совпадают. Попробуй оформить покупку ещё раз.")
        return
    await query.answer(ok=True)


@dp.message(F.successful_payment)
async def successful_payment_handler(message: types.Message):
    payment = message.successful_payment
    payload = payment.invoice_payload or ""
    if not payload.startswith("sapy_") or payment.currency != "XTR":
        return
    key = payload.removeprefix("sapy_")
    pkg = STAR_PACKAGES.get(key)
    if not pkg or payment.total_amount != pkg["stars"]:
        logger.error("Invalid Stars payment payload/amount: user=%s payload=%s amount=%s", message.from_user.id, payload, payment.total_amount)
        await message.answer("❌ Платёж получен, но параметры заказа не совпали. Напиши администратору Sapronem.")
        return
    applied, balance = database.apply_star_payment(
        user_id=message.from_user.id,
        charge_id=payment.telegram_payment_charge_id,
        payload=payload,
        stars=payment.total_amount,
        sapy=pkg["sapy"],
    )
    if applied:
        await message.answer(
            f"✅ <b>Платёж успешно получен!</b>\n\n"
            f"Начислено: <b>+{pkg['sapy']} 💎</b>\n"
            f"Баланс: <b>{balance} 💎</b>\n\n"
            "Спасибо за поддержку Sapronem! 💎"
        )
    else:
        await message.answer(f"ℹ️ Этот платёж уже был обработан. Твой баланс: <b>{balance} 💎</b>.")


@dp.message(CommandStart(), F.chat.type == "private")
async def cmd_start_private(message: types.Message, state: FSMContext, command: CommandStart):
    await state.clear()
    referred_by = None
    args = (command.args or "").strip()
    if args.startswith("ref_"):
        try:
            referred_by = int(args[4:])
        except ValueError:
            referred_by = None

    existing_referrer = database.get_referral_inviter(message.from_user.id)
    database.touch_activity(message.from_user.id, message.chat.id)
    saved_referrer = database.register_user(message.from_user.id, referred_by)
    if saved_referrer and existing_referrer is None and saved_referrer != message.from_user.id:
        database.add_sapy(saved_referrer, 10)
        if database.get_referral_count(saved_referrer) >= 3 and not database.get_referral_reward_claimed(saved_referrer):
            database.add_sapy(saved_referrer, 50)
            database.claim_referral_reward(saved_referrer)
    database.ensure_premium_user(message.from_user.id)
    mention = (f'<a href="tg://user?id={message.from_user.id}">'
               f'{html.escape(message.from_user.full_name)}</a>')
    profile_exists = database.get_profile(message.from_user.id) is not None
    profile_line = "✅ Профиль уже создан." if profile_exists else "👤 Создай профиль — это займёт пару минут."

    text = (
        f"👋 <b>Добро пожаловать в Sapronem, {mention}!</b>\n\n"
        "🎮 <b>Игровой бот для Telegram-групп.</b>\n\n"
        "Здесь можно: \n"
        "⭐ прокачивать репутацию\n"
        "🏆 попадать в топ участников\n"
        "💍 создавать игровые отношения\n"
        "🎲 играть в кубы\n"
        "🌱 развивать свою ферму\n"
        "💬 использовать RP-команды\n\n"
        f"{profile_line}\n\n"
        "Добавь меня в свою группу — и начнём 🚀"
    )
    if saved_referrer and saved_referrer != message.from_user.id:
        text += "\n\n🎉 Ты пришёл по приглашению друга!"
    await message.answer(text, reply_markup=private_menu(profile_exists))


@dp.message(Command("help"), F.chat.type == "private")
async def cmd_help_private(message: types.Message):
    await message.answer(
        "🎮 <b>Sapronem — краткая справка</b>\n\n"
        "1️⃣ Создай профиль кнопкой ниже или командой <code>заполнить анкету</code>.\n"
        "2️⃣ Добавь бота в группу — там доступны ферма, задания, сезоны, кубы и RP.\n"
        "3️⃣ В ЛС доступны магазин, сапы, VIP, рефералы и профиль.\n\n"
        "Основные команды: <code>профиль</code>, <code>магазин</code>, <code>сапы</code>, "
        "<code>вип</code>, <code>достижения</code>, <code>лимит</code> (в группе).\n\n"
        "Поддержка: напиши боту поддержки Sapronem, если что-то пошло не так.",
        reply_markup=private_menu(database.get_profile(message.from_user.id) is not None),
    )


@dp.callback_query(F.data == "create_profile")
async def create_profile_callback(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.answer("📝 <b>Создаём профиль!</b>\n\nНапиши своё имя:")
    await state.set_state(ProfileForm.SET_NAME)
    await callback.answer()


COSMETIC_NAMES = {
    "frame_neon": "🟣 Неон", "frame_gold": "🟠 Золото",
    "badge_star": "⭐ Звезда", "badge_flame": "🔥 Огонь",
    "effect_spark": "✨ Искры",
}

def profile_actions_keyboard(user_id):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏅 Достижения", callback_data="profile_achievements"),
         InlineKeyboardButton(text="🏷️ Титулы", callback_data="profile_titles")],
        [InlineKeyboardButton(text="🎒 Инвентарь", callback_data="profile_inventory"),
         InlineKeyboardButton(text="🎨 Оформление", callback_data="profile_custom")],
        [InlineKeyboardButton(text="🏛️ Зал славы", callback_data="hall_fame"),
         InlineKeyboardButton(text="📚 Коллекция", callback_data="profile_collection")],
        [InlineKeyboardButton(text="🏆 История сезонов", callback_data="profile_season_history"),
         InlineKeyboardButton(text="🏅 Мастерство", callback_data="profile_mastery")],
        [InlineKeyboardButton(text="🔔 Уведомления", callback_data="profile_notifications")],
        [InlineKeyboardButton(text="🛍️ Магазин", callback_data="menu_shop")],
    ])

def profile_custom_keyboard(user_id):
    inv = database.get_inventory(user_id)
    rows = []
    for item_id, name, _desc, item_type, _rarity, qty in inv:
        if item_type in {"frame", "badge", "effect"}:
            rows.append([InlineKeyboardButton(text=f"{name} ×{qty}", callback_data=f"equip:{item_type}:{item_id}")])
    rows += [
        [InlineKeyboardButton(text="🎨 Снять оформление", callback_data="equip_clear")],
        [InlineKeyboardButton(text="⬅️ Профиль", callback_data="menu_profile")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def build_profile_actions_text(user_id):
    title, frame, badge, effect = database.get_equipped_cosmetics(user_id)
    parts = []
    if frame: parts.append(f"🖼️ Рамка: <b>{html.escape(COSMETIC_NAMES.get(frame, frame))}</b>")
    if badge: parts.append(f"🏅 Значок: <b>{html.escape(COSMETIC_NAMES.get(badge, badge))}</b>")
    if effect: parts.append(f"✨ Эффект: <b>{html.escape(COSMETIC_NAMES.get(effect, effect))}</b>")
    return "\n".join(parts) if parts else "Оформление пока не выбрано."

def build_profile_text(target_user, chat_id=0):
    uid = target_user.id
    profile = database.get_profile(uid)
    if not profile:
        return "❌ Профиль ещё не создан.\n\nНапиши <code>заполнить анкету</code> в ЛС боту."

    name, age, city, bio, _photo_id = profile
    username = f"@{target_user.username}" if target_user.username else target_user.full_name
    display_name = database.get_display_name(uid, target_user.full_name)
    vip_left = database.vip_seconds_left(uid)
    if vip_left:
        days = vip_left // 86400
        hours = (vip_left % 86400) // 3600
        vip_line = f"👑 VIP: <b>активен</b> — осталось <b>{days} дн. {hours} ч.</b>"
    else:
        vip_line = "👑 VIP: <b>нет</b>"

    title = database.get_user_title(uid)
    title_line = f"🏷️ Титул: <b>{html.escape(title)}</b>\n" if title else ""
    _equipped_title, frame, badge, effect = database.get_equipped_cosmetics(uid)
    cosmetic_lines = []
    if frame: cosmetic_lines.append(f"🖼️ Рамка: <b>{html.escape(COSMETIC_NAMES.get(frame, frame))}</b>")
    if badge: cosmetic_lines.append(f"🏅 Значок: <b>{html.escape(COSMETIC_NAMES.get(badge, badge))}</b>")
    if effect: cosmetic_lines.append(f"✨ Эффект: <b>{html.escape(COSMETIC_NAMES.get(effect, effect))}</b>")
    karma = database.get_karma(chat_id, uid) if chat_id else 0
    messages = database.get_user_messages(chat_id, uid) if chat_id else 0
    dice = database.get_user_dice_score(chat_id, uid) if chat_id else 0
    sapy = database.get_sapy(uid)
    level,level_cur,level_need,total_xp = database.get_level_progress(uid)
    refs = database.get_referral_count(uid)
    first_seen = database.get_first_seen(uid)
    days_in_game = max(1, (int(time.time()) - first_seen) // 86400 + 1) if first_seen else 0

    lines = [
        f"👤 <b>{html.escape(display_name)}</b>",
        f"🔹 {html.escape(username)}",
        f"🪪 Имя профиля: <b>{html.escape(name)}</b>",
        title_line.rstrip(),
        *(cosmetic_lines if cosmetic_lines else []),
        "",
        f"🎂 Возраст: <b>{age}</b>",
        f"🌆 Город: <b>{html.escape(city)}</b>",
        f"📝 {html.escape(bio)}",
        "",
        f"⭐ Карма: <b>{karma}</b>",
        f"💬 Сообщений: <b>{messages}</b>",
        f"🎲 Очки кубов: <b>{dice}</b>",
        f"🏆 Очки сезона: <b>{database.get_season_points(chat_id, uid) if chat_id else 0}</b>",
        "",
        f"💎 Сапы: <b>{sapy}</b>",
        f"⭐ Уровень: <b>{level}</b> · XP {level_cur}/{level_need}",
        vip_line,
        f"👥 Рефералов: <b>{refs}</b>",
    ]
    if chat_id:
        lines.insert(14, f"🪙 Монеты группы: <b>{database.get_coins(chat_id, uid)}</b>")
    else:
        lines.insert(14, "🪙 Монеты: <i>показываются в группе</i>")
    if days_in_game:
        lines.append(f"📅 В Sapronem: <b>{days_in_game} дн.</b>")
    return "\n".join(x for x in lines if x != "")

@dp.callback_query(F.data == "menu_profile")
async def menu_profile(callback: types.CallbackQuery):
    profile = database.get_profile(callback.from_user.id)
    if not profile:
        await callback.message.answer(
            "👤 <b>Профиль ещё не создан.</b>\n\n"
            "Нажми кнопку <b>✨ Создать профиль</b> в сообщении /start или напиши <code>заполнить анкету</code>."
        )
    else:
        _name, _age, _city, _bio, photo_id = profile
        caption = build_profile_text(callback.from_user, 0)
        if photo_id:
            await callback.message.answer_photo(photo_id, caption=caption, reply_markup=profile_actions_keyboard(callback.from_user.id))
        else:
            await callback.message.answer(caption, reply_markup=profile_actions_keyboard(callback.from_user.id))
    await callback.answer()

@dp.callback_query(F.data == "profile_notifications")
async def profile_notifications(callback: types.CallbackQuery):
    rows=database.get_notifications(callback.from_user.id,20)
    lines=["🔔 <b>Уведомления</b>",""]
    if not rows: lines.append("Уведомлений пока нет.")
    for _id,text,created,read in rows:
        dt=time.strftime("%d.%m %H:%M",time.localtime(created)); lines.append(f"{'▫️' if read else '🔔'} {dt} · {html.escape(text)}")
    database.mark_notifications_read(callback.from_user.id)
    await callback.message.answer("\n".join(lines), reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "profile_achievements")
async def profile_achievements(callback: types.CallbackQuery):
    rows = database.get_achievements(callback.from_user.id)
    lines=["🏅 <b>Достижения</b>", ""]
    if not rows: lines.append("Пока ничего нет — играй, общайся и выполняй задания! 🚀")
    for row in rows:
        _aid,title,desc,rarity,_at = row[:5]
        secret = bool(row[5]) if len(row)>5 else _aid.startswith("secret_")
        if secret: desc="Секрет раскрыт!"
        lines.append(f"{rarity_text(rarity)} <b>{html.escape(title)}</b>\n└ {html.escape(desc)}")
    await callback.message.answer("\n".join(lines), reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "profile_titles")
async def profile_titles(callback: types.CallbackQuery):
    titles=database.get_user_titles(callback.from_user.id)
    season_titles=database.get_season_achievements(callback.from_user.id)
    lines=[f"🏷️ <b>Коллекция титулов</b> · {len(titles)}", ""]
    if titles:
        lines += [f"• {html.escape(t)}" for t in titles]
    else: lines.append("Титулов пока нет.")
    if season_titles:
        lines += ["", "🏆 <b>Сезонные титулы</b>"]
        for season,place,title in season_titles[:10]: lines.append(f"• {html.escape(title)} · {season} · #{place}")
    await callback.message.answer("\n".join(lines), reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "profile_inventory")
async def profile_inventory(callback: types.CallbackQuery):
    inv=database.get_inventory(callback.from_user.id)
    lines=["🎒 <b>Инвентарь</b>", ""]
    if not inv: lines.append("Инвентарь пуст. Загляни в магазин 🛍️")
    else:
        for item_id,name,desc,item_type,rarity,qty in inv:
            lines.append(f"{rarity_text(rarity)} <b>{html.escape(name)}</b> ×{qty}")
    await callback.message.answer("\n".join(lines), reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "profile_custom")
async def profile_custom(callback: types.CallbackQuery):
    await callback.message.answer("🎨 <b>Оформление профиля</b>\n\nВыбери только то, что уже есть у тебя в инвентаре.\n\n"+build_profile_actions_text(callback.from_user.id), reply_markup=profile_custom_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data.startswith("equip:"))
async def equip_cosmetic(callback: types.CallbackQuery):
    _,kind,item_id=callback.data.split(":",2)
    ok=database.set_cosmetic(callback.from_user.id,kind,item_id)
    await callback.answer("✅ Оформление применено!" if ok else "❌ Этого предмета нет в инвентаре.", show_alert=True)
    if ok:
        await callback.message.edit_text("🎨 <b>Оформление профиля</b>\n\n"+build_profile_actions_text(callback.from_user.id), reply_markup=profile_custom_keyboard(callback.from_user.id))

@dp.callback_query(F.data == "equip_clear")
async def equip_clear(callback: types.CallbackQuery):
    for kind in ("frame","badge","effect"): database.clear_cosmetic(callback.from_user.id,kind)
    await callback.message.edit_text("🎨 <b>Оформление профиля</b>\n\nОформление снято.", reply_markup=profile_custom_keyboard(callback.from_user.id)); await callback.answer("Готово")

@dp.callback_query(F.data == "hall_fame")
async def hall_fame(callback: types.CallbackQuery):
    rows=database.get_hall_of_fame(30)
    lines=["🏛️ <b>Зал славы Sapronem</b>", ""]
    if not rows: lines.append("Пока история победителей пуста.")
    else:
        current=None
        for season,place,uid,title in rows:
            if season!=current:
                current=season; lines.append(f"\n🏆 <b>{season}</b>")
            display=database.get_display_name(uid,"Игрок")
            lines.append(f"#{place} · {html.escape(display)} · {html.escape(title)}")
    await callback.message.answer("\n".join(lines), reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "profile_collection")
async def profile_collection(callback: types.CallbackQuery):
    uid=callback.from_user.id; titles,ach,items=database.get_collection_stats(uid)
    inv=database.get_inventory(uid); equipped=database.get_equipped_cosmetics(uid)
    lines=["📚 <b>Коллекция</b>","",f"🏷️ Титулы: <b>{titles}</b>",f"🏅 Достижения: <b>{ach}</b>",f"🎨 Предметы: <b>{items}</b>",""]
    if inv:
        lines.append("🎨 <b>Косметика</b>")
        for iid,name,desc,typ,rarity,qty in inv:
            if typ in {"frame","badge","effect"}: lines.append(f"{rarity_text(rarity)} {html.escape(name)} ×{qty}")
    await callback.message.answer("\n".join(lines),reply_markup=profile_actions_keyboard(uid)); await callback.answer()

@dp.callback_query(F.data == "profile_season_history")
async def profile_season_history(callback: types.CallbackQuery):
    rows=database.get_season_history(callback.from_user.id); lines=["🏆 <b>История сезонов</b>",""]
    if not rows: lines.append("Ты ещё не занимал призовых мест в сезонах.")
    for season,place,title in rows:
        lines.append(f"🏆 <b>{season}</b> · #{place} · {html.escape(title)}")
    await callback.message.answer("\n".join(lines),reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "profile_mastery")
async def profile_mastery(callback: types.CallbackQuery):
    rows=database.get_mastery(callback.from_user.id); lines=["🏅 <b>Мастерство</b>",""]
    if not rows: lines.append("Пока нет уровней мастерства. Играй, выполняй задания и развивай ферму!")
    for skill,xp,level in rows:
        lines.append(f"• <b>{html.escape(skill)}</b> — уровень {level} · {xp} XP")
    await callback.message.answer("\n".join(lines),reply_markup=profile_actions_keyboard(callback.from_user.id)); await callback.answer()

@dp.callback_query(F.data == "menu_help")
async def menu_help(callback: types.CallbackQuery):
    await callback.message.answer(
        "🎮 <b>Как играть в Sapronem</b>\n\n"
        "1️⃣ Создай профиль.\n"
        "2️⃣ Добавь бота в Telegram-группу.\n"
        "3️⃣ Общайся — бот считает сообщения и репутацию.\n"
        "4️⃣ Играй в кубы, используй RP-команды и создавай отношения.\n"
        "5️⃣ Открой <b>ферму</b>, получай 🪙 монеты и выращивай культуры.\n\n"
        "💡 Чем активнее ваше сообщество, тем интереснее игра."
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_shop")
async def menu_shop(callback: types.CallbackQuery):
    database.ensure_premium_user(callback.from_user.id)
    items = database.get_shop_items()
    lines = ["🛍️ <b>Магазин Sapronem</b>", f"\nТвой баланс: <b>{database.get_sapy(callback.from_user.id)} 💎</b>\n"]
    for item_id, name, description, price, item_type in items:
        lines.append(f"<b>{name}</b> — {price} 💎\n{description}")
    lines.append("\nПокупка: <code>купить ID</code>, например <code>купить title_star</code>.")
    lines.append("🎁 Подарочный набор можно использовать ответом на сообщение друга командой <code>подарить набор</code>.")
    lines.append("\n💳 <b>Пополнить сапы за Telegram Stars:</b>")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{pkg['title']} — {pkg['stars']} ⭐", callback_data=f"buy_stars_{key}")]
        for key, pkg in STAR_PACKAGES.items()
    ])
    await callback.message.answer("\n\n".join(lines), reply_markup=keyboard)
    await callback.answer()

@dp.callback_query(F.data.startswith("buy_stars_"))
async def buy_stars_callback(callback: types.CallbackQuery):
    if callback.message.chat.type != "private":
        await callback.answer("Покупки сапов доступны в ЛС с ботом.", show_alert=True)
        return
    key = callback.data.removeprefix("buy_stars_")
    pkg = STAR_PACKAGES.get(key)
    if not pkg:
        await callback.answer("Пакет не найден.", show_alert=True)
        return
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=pkg["title"],
        description=f"Пополнение баланса Sapronem на {pkg['sapy']} 💎 сапов.",
        payload=f"sapy_{key}",
        currency="XTR",
        prices=[LabeledPrice(label=pkg["title"], amount=pkg["stars"])],
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_vip")
async def menu_vip(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    database.ensure_premium_user(user_id)
    sapy = database.get_sapy(user_id)
    vip_left = database.vip_seconds_left(user_id)
    if vip_left:
        days = vip_left // 86400
        hours = (vip_left % 86400) // 3600
        status = f"✅ VIP активен ещё <b>{days} дн. {hours} ч.</b>"
    else:
        status = "❌ VIP не активен"
    await callback.message.answer(
        "💎 <b>Sapronem VIP</b>\n\n"
        f"Баланс: <b>{sapy} 💎</b>\n"
        f"{status}\n\n"
        "Что даёт VIP:\n"
        "🌱 +1 дополнительная грядка\n"
        "🎁 +100 🪙 к ежедневному бонусу\n"
        "✨ VIP-статус в профиле\n\n"
        "💎 <b>100 сапов = 30 дней VIP</b>\n"
        "Покупка: <code>купить вип</code>\n"
        "Баланс: <code>сапы</code>"
    )
    await callback.answer()


@dp.callback_query(F.data == "menu_ref")
async def menu_ref_callback(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    database.register_user(user_id)
    database.ensure_premium_user(user_id)
    count = database.get_referral_count(user_id)
    link = f"https://t.me/Sapronem_Bot?start=ref_{user_id}"
    await callback.message.answer(
        f"👥 <b>Приглашай друзей</b>\n\n"
        f"Приглашено: <b>{count}</b>\n\n"
        f"🔗 <code>{link}</code>\n\n"
        "🎁 За каждого нового пользователя: <b>+10 💎</b>\n"
        "🔥 За 3 приглашённых: ещё <b>+50 💎</b>."
    )
    await callback.answer()


@dp.callback_query(F.data == "group_farm")
async def group_farm_callback(callback: types.CallbackQuery):
    if callback.message.chat.type not in ["group", "supergroup"]:
        await callback.answer("Ферма работает в группах", show_alert=True)
        return
    if not group_feature_enabled(callback.message.chat.id, "farm"):
        await callback.answer("🌱 Ферма отключена администратором.", show_alert=True); return
    database.ensure_economy_user(callback.message.chat.id, callback.from_user.id)
    await callback.message.answer(farm.build_farm_text(callback.message.chat.id, callback.from_user.id))
    await callback.answer()


@dp.callback_query(F.data == "group_bonus")
async def group_bonus_callback(callback: types.CallbackQuery):
    if callback.message.chat.type not in ["group", "supergroup"]:
        await callback.answer("Бонус работает в группах", show_alert=True)
        return
    if not group_feature_enabled(callback.message.chat.id, "economy"):
        await callback.answer("💎 Экономика отключена администратором.", show_alert=True); return
    await send_daily_bonus(callback.message, callback.from_user)
    await callback.answer()


@dp.callback_query(F.data == "group_top")
async def group_top_callback(callback: types.CallbackQuery):
    if callback.message.chat.type not in ["group", "supergroup"]:
        await callback.answer("Топ работает в группах", show_alert=True)
        return
    await callback.message.answer(top.build_top_messages_text(callback.message.chat.id))
    await callback.answer()


@dp.callback_query(F.data == "group_quest")
async def group_quest_callback(callback: types.CallbackQuery):
    if callback.message.chat.type not in ["group", "supergroup"]:
        await callback.answer("Задания работают в группах", show_alert=True); return
    if not group_feature_enabled(callback.message.chat.id, "quests"):
        await callback.answer("📜 Задания отключены администратором.", show_alert=True); return
    await callback.message.answer(build_daily_quest_text(callback.message.chat.id, callback.from_user.id))
    await callback.answer()

@dp.callback_query(F.data == "group_season")
async def group_season_callback(callback: types.CallbackQuery):
    if callback.message.chat.type not in ["group", "supergroup"]:
        await callback.answer("Сезоны работают в группах", show_alert=True); return
    if not group_feature_enabled(callback.message.chat.id, "seasons"):
        await callback.answer("🏆 Сезоны отключены администратором.", show_alert=True); return
    await callback.message.answer(build_season_text(callback.message.chat.id, callback.from_user.id))
    await callback.answer()

@dp.callback_query(F.data == "group_event")
async def group_event_callback(callback: types.CallbackQuery):
    if callback.message.chat.type in ["group", "supergroup"] and not group_feature_enabled(callback.message.chat.id, "events"):
        await callback.answer("🎉 События отключены администратором.", show_alert=True); return
    event_id, title, desc = database.current_event()
    await callback.message.answer(f"🎉 <b>{html.escape(title)}</b>\n\n{html.escape(desc)}\n\nСобытие меняется каждую неделю.")
    await callback.answer()

@dp.callback_query(F.data == "group_help")
async def group_help_callback(callback: types.CallbackQuery):
    await callback.message.answer(
        "📚 <b>Основные команды Sapronem</b>\n\n"
        "🌱 <code>ферма</code> — твоя ферма\n"
        "🎁 <code>бонус</code> — ежедневные монеты\n"
        "🏆 <code>топ весь</code> — топ сообщений\n"
        "📜 <code>задание</code> — ежедневное задание\n"
        "👑 <code>сезон</code> — недельный сезон и награды\n"
        "🎉 <code>событие</code> — текущее событие\n"
        "🎲 <code>кубы</code> / <code>топ кубы</code>\n"
        "👤 <code>профиль</code> — твой профиль (или ответом на сообщение)\n"
        "🏷️ <code>титулы</code> — коллекция титулов\n"
        "🏅 <code>достижения</code> — твои достижения\n"
        "🎁 <code>награды</code> — награды от администрации\n"
        "✏️ <code>+ник Имя</code> / <code>-ник</code> — изменить ник\n"
        "⭐ <code>карма</code> — репутация\n"
        "💍 <code>брак</code> — предложить брак ответом на сообщение\n"
        "🎭 RP-команды — ответом на сообщение.\n"
        "💎 <code>сапы</code> — глобальная валюта Sapronem\n"
        "🛍️ <code>магазин</code> — магазин за 💎 сапы\n"
        "👑 <code>вип</code> — преимущества VIP"
    )
    await callback.answer()

def build_daily_quest_text(chat_id, user_id):
    q = database.get_daily_quest(chat_id, user_id)
    if q["claimed"]:
        status = "🎁 Награда уже получена сегодня."
    elif q["progress"] >= q["target"]:
        status = "✅ Задание выполнено! Напиши <code>задание забрать</code>."
    else:
        status = f"Прогресс: <b>{q['progress']}/{q['target']}</b>"
    return f"📜 <b>Ежедневное задание</b>\n\n{q['title']}\n{status}\n\n🎁 Награда: <b>75 🪙 + 8 💎</b>"

def build_season_text(chat_id, user_id):
    # Показываем только номер сезона, без технического идентификатора вроде 2026-W34.
    season = database.current_season_id()
    try:
        season_number = int(season.split("-W")[-1])
    except (ValueError, IndexError):
        season_number = season

    top_rows = database.get_season_top_named(chat_id, season, 10)
    global_mode = database.is_global_season_enabled()
    global_name, _ = database.get_global_season_settings(season) if global_mode else ("", "")
    season_header = (f"🌐 <b>{html.escape(global_name)}</b>" if global_mode and global_name else
                     (f"🌐 <b>Глобальный сезон #{season_number}</b>" if global_mode else f"👑 <b>Сезон #{season_number}</b>"))
    lines = [
        season_header,
        "",
        ("📈 Очки сезона суммируются из активности во всех группах Sapronem." if global_mode
         else "📈 Очки сезона получаются за активность в группе."),
        "",
    ]

    if not top_rows:
        lines.append("Пока очков нет — стань первым! 🚀")
    else:
        lines.append("🏆 <b>Топ сезона</b>")
        medals = ["🥇", "🥈", "🥉"]
        for i, (_uid, user_name, points) in enumerate(top_rows, 1):
            medal = medals[i - 1] if i <= 3 else f"{i}."
            # Обычный текст: никакой tg://user ссылки и никакой кликабельности.
            display_name = html.escape(str(database.get_display_name(_uid, user_name or "Игрок")))
            title = database.get_user_title(_uid)
            label = f"{html.escape(title)} · {display_name}" if title else display_name
            lines.append(f"{medal} {label} — <b>{points}</b> очк.")

    my_points = database.get_season_points(chat_id, user_id)
    claimed, place, coins, sapy = database.claim_previous_season_rewards(chat_id, user_id)
    if claimed:
        lines.extend(["", f"🎉 Ты занял <b>{place}</b>-е место в прошлом сезоне и получил награду!"])

    lines.extend(["", f"🎯 <b>Твои очки:</b> {my_points}", "", "🎁 <b>Награды топ-50 прошлого сезона</b>", ""])
    previous_custom = database.get_global_reward_rows(database.previous_season_id()) if global_mode else []
    if previous_custom:
        for start, end, coins, sapy in previous_custom:
            place_text = f"{start} место" if start == end else f"{start}–{end} места"
            lines.append(f"🏅 <b>{place_text}</b> — {coins} 🪙 + {sapy} 💎")
    else:
        lines.extend([
            "🥇 <b>1 место</b> — 1000 🪙 + 100 💎",
            "🥈 <b>2 место</b> — 750 🪙 + 75 💎",
            "🥉 <b>3 место</b> — 500 🪙 + 50 💎",
            "🏅 <b>4–5 места</b> — 350 🪙 + 35 💎",
            "🏅 <b>6–10 места</b> — 250 🪙 + 25 💎",
            "🎖 <b>11–20 места</b> — 175 🪙 + 15 💎",
            "🎖 <b>21–30 места</b> — 125 🪙 + 10 💎",
            "🎖 <b>31–40 места</b> — 75 🪙 + 7 💎",
            "🎖 <b>41–50 места</b> — 50 🪙 + 5 💎",
        ])
    return "\n".join(lines)

async def send_daily_bonus(message: types.Message, user: types.User):
    chat_id = message.chat.id
    user_id = user.id
    first = database.ensure_economy_user(chat_id, user_id)
    daily_amount = 200 if database.is_vip(user.id) else 100
    event_id, _, _ = database.current_event()
    if event_id == "bonus":
        daily_amount += 50
    claimed, seconds_left = database.claim_daily_bonus(chat_id, user_id, amount=daily_amount)
    if claimed:
        database.progress_daily_quest(chat_id, user_id, "bonus", 1)
        database.progress_weekly_quest(chat_id, user_id, "bonus", 1)

    extra = ""

    if first:
        await message.answer("🎉 <b>Стартовый бонус: +100 🪙</b>\n\nТеперь можно открыть <code>ферма</code> и посадить первую культуру!")
        if claimed:
            await message.answer(f"🎁 <b>Ежедневный бонус: +{daily_amount} 🪙</b>" + extra)
        return

    if claimed:
        await message.answer(f"🎁 <b>Ежедневный бонус: +{daily_amount} 🪙</b>" + extra)
        return

    hours = seconds_left // 3600
    minutes = (seconds_left % 3600) // 60
    await message.answer(f"⏳ Бонус уже получен. Следующий будет через <b>{hours} ч {minutes} мин</b>.")


@dp.message(F.text.lower().strip().in_(["пинг", "ping", "/ping"]))
async def cmd_ping(message: types.Message):
    t1 = time.time()
    temp_msg = await message.answer("⏱ <i>Замеряю скорость...</i>")
    ping_ms = round((time.time() - t1) * 1000)
    await temp_msg.edit_text(f"<b>🏓 Понг!</b>\n⏱ Скорость: <code>{ping_ms} мс</code>\n📊 Система: <code>Стабильна</code>")

@dp.message(F.new_chat_members)
async def welcome_new_member(message: types.Message):
    for member in message.new_chat_members:
        if member.id == bot.id:
            await message.answer(
                "🚀 <b>Sapronem подключён!</b>\n\n"
                "🎮 Теперь в этой группе можно играть, соревноваться и развивать свою ферму.\n"
                "🏆 Сезоны • 🌱 ферма • 🎁 задания • 💎 сапы • 🏅 достижения\n\n"
                "🌱 Напиши <code>ферма</code>\n"
                "🏆 <code>топ весь</code>\n"
                "🎁 <code>бонус</code>\n"
                "❓ Или нажми кнопку ниже.",
                reply_markup=group_onboarding_menu(),
            )
            continue
        user_mention = (f'<a href="tg://user?id={member.id}">'
                        f'{html.escape(member.full_name)}</a>')
        await message.answer(f"👋 Добро пожаловать, {user_mention}! 🚀")

@dp.message(F.text.lower().strip() == "заполнить анкету")
async def start_profile_form(message: types.Message, state: FSMContext):
    await message.answer("📝 Напишите свое имя:")
    await state.set_state(ProfileForm.SET_NAME)

@dp.message(ProfileForm.SET_NAME)
async def process_name(message: types.Message, state: FSMContext):
    name = (message.text or "").strip()
    if not name:
        await message.answer("📝 Напиши своё имя текстом:")
        return
    await state.update_data(name=name[:64])
    await message.answer("⏳ Введите возраст (цифрами):")
    await state.set_state(ProfileForm.SET_AGE)

@dp.message(ProfileForm.SET_AGE)
async def process_age(message: types.Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("❌ Введите возраст только цифрами!")
        return
    age = int(raw)
    if age < 1 or age > 120:
        await message.answer("❌ Укажи реальный возраст от 1 до 120.")
        return
    await state.update_data(age=age)
    await message.answer("🌆 Ваш город? (Или напишите <code>0</code> для пропуска):")
    await state.set_state(ProfileForm.SET_CITY)

@dp.message(ProfileForm.SET_CITY)
async def process_city(message: types.Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw:
        await message.answer("🌆 Напиши город или <code>0</code> для пропуска:")
        return
    city_text = "Не указан" if raw == "0" else raw[:64]
    await state.update_data(city=city_text)
    await message.answer("✍️ Расскажите немного о себе:")
    await state.set_state(ProfileForm.SET_BIO)

@dp.message(ProfileForm.SET_BIO)
async def process_bio(message: types.Message, state: FSMContext):
    bio = (message.text or "").strip()
    if not bio:
        await message.answer("✍️ Напиши пару слов о себе или <code>0</code> для пропуска:")
        return
    if bio == "0":
        bio = "Не указано"
    await state.update_data(bio=bio[:500])
    await message.answer("📸 Отправьте одно фото для анкеты или напишите <code>пропустить</code>:")
    await state.set_state(ProfileForm.SET_PHOTO)

@dp.message(ProfileForm.SET_PHOTO, F.photo)
async def process_photo(message: types.Message, state: FSMContext):
    photo_id = message.photo[-1].file_id
    user_data = await state.get_data()
    database.save_profile(message.from_user.id, user_data['name'], user_data['age'], user_data['city'], user_data['bio'], photo_id)
    await state.clear()
    await message.answer("🎉 Анкета сохранена! Напишите слово <code>анкета</code>.")

@dp.message(ProfileForm.SET_PHOTO)
async def process_photo_invalid(message: types.Message, state: FSMContext):
    if message.text and message.text.lower().strip() in ["пропустить", "0"]:
        user_data = await state.get_data()
        database.save_profile(message.from_user.id, user_data['name'], user_data['age'], user_data['city'], user_data['bio'], None)
        await state.clear()
        await message.answer("🎉 <b>Профиль создан!</b>\n\nФото можно добавить позже, обновив анкету.")
        return
    await message.answer("❌ Пожалуйста, отправь фото или напиши <code>пропустить</code>:")

@dp.message(F.text.lower().strip().in_(["путь","/путь"]))
async def player_path(message: types.Message):
    uid=message.from_user.id; branch,progress=database.get_player_path(uid)
    names={'farmer':'🌱 Фермер','champion':'🏆 Чемпион','collector':'🎨 Коллекционер','gamer':'🎮 Игрок','balanced':'⚖️ Универсал'}
    await message.answer(f"🌟 <b>Путь Sapronem</b>\n\nТекущий путь: <b>{names.get(branch,branch)}</b>\nПрогресс: <b>{progress}%</b>\n\nВыбрать путь: <code>путь фермер</code>, <code>путь чемпион</code>, <code>путь коллекционер</code> или <code>путь игрок</code>.\n\nПуть влияет на будущие косметические награды и мастерство, а не даёт прямого преимущества в экономике.")

@dp.message(F.text.lower().strip().startswith("путь "))
async def player_path_choose(message: types.Message):
    parts=(message.text or '').lower().split(maxsplit=1); key=parts[1].strip() if len(parts)>1 else ''
    mapping={'фермер':'farmer','чемпион':'champion','коллекционер':'collector','игрок':'gamer','универсал':'balanced'}
    if key not in mapping:
        await message.answer("❌ Выбери: фермер, чемпион, коллекционер или игрок."); return
    database.set_player_path(message.from_user.id,mapping[key])
    await message.answer("✅ Путь выбран. Его прогресс будет расти за соответствующие действия.")

@dp.message(F.text.lower().strip().in_(["репутация","реп","репутация игрока"]))
async def reputation_cmd(message: types.Message):
    target=message.reply_to_message.from_user if message.reply_to_message else message.from_user
    val=database.get_reputation(target.id)
    await message.answer(f"⭐ <b>Репутация</b> {html.escape(database.get_display_name(target.id,target.full_name))}: <b>{val}</b>")

@dp.message(F.text.lower().strip().in_(["+реп","-реп"]))
async def reputation_vote(message: types.Message):
    if not message.reply_to_message: await message.answer("Ответь на сообщение игрока: +реп или -реп."); return
    target=message.reply_to_message.from_user
    if target.id==message.from_user.id: await message.answer("😄 Сам себе репутацию выдавать нельзя."); return
    delta=1 if message.text.lower().strip()=='+реп' else -1
    # антиспам: лайки ограничены одной записью на пару пользователей,
    # а минусы — кулдауном, иначе репутацию можно обнулить за минуту.
    if delta>0:
        ok,_=database.like_player(message.chat.id,message.from_user.id,target.id)
        if not ok: await message.answer("Ты уже оставлял этому игроку положительную репутацию здесь."); return
    else:
        left=rate_limit("rep_down", message.from_user.id, message.chat.id, 60)
        if left:
            await message.answer(f"⏳ Не так быстро. Попробуй минус репутацию через {left} сек.")
            return
    val=database.add_reputation(target.id,delta)
    await message.answer(f"⭐ Репутация {html.escape(database.get_display_name(target.id,target.full_name))}: <b>{val}</b> ({delta:+d})")

@dp.message(F.text.lower().strip().startswith("клан"))
async def clan_commands(message: types.Message):
    text=(message.text or '').strip(); parts=text.split(maxsplit=2); uid=message.from_user.id
    if len(parts)==1:
        info=database.clan_info(uid); rows=database.clan_list()
        lines=["🏰 <b>Кланы Sapronem</b>",""]
        if info: lines.append(f"Твой клан: <b>{html.escape(info[1])}</b> · 👥 {info[4]}")
        else: lines.append("Ты пока без клана.")
        if rows:
            lines.append("\n🏆 Популярные кланы:"); lines += [f"• <b>{html.escape(n)}</b> · 👥 {c}" for n,o,c in rows]
        lines.append("\nКоманды: <code>клан создать Название</code> · <code>клан вступить Название</code>")
        await message.answer("\n".join(lines)); return
    action=parts[1].lower(); name=parts[2].strip() if len(parts)>2 else ''
    if action=='создать': ok,res=database.clan_create(uid,name); await message.answer((f"🏰 Клан <b>{html.escape(name)}</b> создан!" if ok else '❌ '+str(res))); return
    if action in ('вступить','join'):
        ok,res=database.clan_join(uid,name); await message.answer(("✅ Ты вступил в клан." if ok else '❌ '+str(res))); return
    await message.answer("Команды: <code>клан создать Название</code> или <code>клан вступить Название</code>.")

@dp.message(F.text.lower().strip().startswith("очистить "), F.chat.type == "private")
async def dev_cleanup_cmd(message: types.Message):
    if not is_developer(message.from_user.id): return
    try: days=max(30,min(3650,int(message.text.split()[1])))
    except Exception: await message.answer("Формат: <code>очистить 180</code>"); return
    preview=database.cleanup_preview(); database.cleanup_old_data(days)
    database.add_dev_change(message.from_user.id,'очистка БД',f'{days} дней; до удаления: {preview}')
    await message.answer(f"🧹 Удалены старые записи старше <b>{days}</b> дней.")

@dp.message(F.text.lower().strip().startswith("функция "), F.chat.type == "private")
async def dev_feature_cmd(message: types.Message):
    if not is_developer(message.from_user.id): return
    parts=message.text.split()
    if len(parts)<3 or parts[2].lower() not in ('on','off'): await message.answer("Формат: <code>функция clans on [процент]</code>"); return
    key=parts[1].lower(); en=parts[2].lower()=='on'
    rollout=100
    if len(parts)>=4:
        try: rollout=max(0,min(100,int(parts[3])))
        except Exception: await message.answer("Процент должен быть от 0 до 100."); return
    database.set_feature_flag(key,en,rollout); database.add_dev_change(message.from_user.id,'feature flag',f'{key}={en}')
    await message.answer(f"🧪 <code>{html.escape(key)}</code>: {'🟢 ВКЛ' if en else '🔴 ВЫКЛ'}")

@dp.message(F.text)
async def handle_messages(message: types.Message):
    text = message.text.lower().strip()
    chat_id, user_id = message.chat.id, message.from_user.id
    user_name = database.get_display_name(message.from_user.id, message.from_user.full_name)
    database.touch_activity(user_id, chat_id, count_message=(message.chat.type in ["group", "supergroup"]))

    if message.chat.type in ["group", "supergroup"]:
        database.log_message(chat_id, user_id, user_name)
        event_id, _, _ = database.current_event()
        season_gain = 2 if event_id == "social" else 1
        database.add_season_points(chat_id, user_id, season_gain)
        database.add_player_xp(user_id, 3 if event_id != "social" else 5)
        database.add_mastery_xp(user_id, "Общение", 3)
        database.progress_daily_quest(chat_id, user_id, "messages", 1)
        database.progress_weekly_quest(chat_id, user_id, "messages", 1)
        newly_achievements = database.evaluate_achievements(user_id, chat_id)
        if newly_achievements:
            for _aid, ach_title, ach_desc, rarity in newly_achievements:
                await message.answer(f"🏅 <b>Новое достижение!</b>\n{'⭐'*rarity} {html.escape(ach_title)}\n└ {html.escape(ach_desc)}")

    # ВНИМАНИЕ: ниже независимые блоки "if ... return", а не одна большая
    # elif-цепочка. Раньше в середине файла был отдельный блок проверки
    # триггеров, который случайно склеивал все следующие команды в свою
    # elif-цепочку — из-за этого "топ весь", "варны" и "карма" могли
    # перестать нормально проверяться. Независимые if-блоки от этой
    # проблемы не зависят.

    # 1. ИНФА
    if text.startswith(("saproem инфа ", "сапр инфа ", "инфа ")):
        percent = random.randint(0, 100)
        await message.reply(f"🔮 Вероятность составляет: <b>{percent}%</b>")
        return

    # 2. БРАК
    if text == "брак":
        if message.chat.type in ["private"]:
            return
        if not message.reply_to_message:
            await message.reply("Ответь этой командой на сообщение того, с кем хочешь брак! 💍")
            return
        target = message.reply_to_message.from_user
        if target.id == user_id:
            await message.reply("Нельзя жениться на самом себе! К сожалению ❌")
            return
        if database.check_marriage(chat_id, user_id) or database.check_marriage(chat_id, target.id):
            await message.reply("Кто-то из вас уже состоит в браке! 💔")
            return
        target_display = database.get_display_name(target.id, target.full_name)
        target_title = database.get_user_title(target.id)
        target_label = f"{target_title} · {target_display}" if target_title else target_display
        PROPOSED_MARRIAGES[chat_id] = (user_id, user_name, target.id, target_display)
        t_men = f'<a href="tg://user?id={target.id}">{html.escape(target_label)}</a>'
        my_title = database.get_user_title(user_id)
        my_label = f"{my_title} · {user_name}" if my_title else user_name
        f_men = f'<a href="tg://user?id={user_id}">{html.escape(my_label)}</a>'
        await message.answer(f"💍 {t_men}, пользователь {f_men} предлагает вам брак!\nВы должны ответить <code>согласен</code> или <code>отказ</code>.")
        return

    # 3. СОГЛАСИЕ НА БРАК
    if text in ["согласен", "согласна"]:
        if chat_id in PROPOSED_MARRIAGES and PROPOSED_MARRIAGES[chat_id][2] == user_id:
            u1_id, u1_name, u2_id, u2_name = PROPOSED_MARRIAGES[chat_id]
            database.create_marriage(chat_id, u1_id, u1_name, u2_id, u2_name)
            del PROPOSED_MARRIAGES[chat_id]
            u1_display = database.get_display_name(u1_id, u1_name)
            u2_display = database.get_display_name(u2_id, u2_name)
            u1_title = database.get_user_title(u1_id)
            u2_title = database.get_user_title(u2_id)
            u1_label = f"{u1_title} · {u1_display}" if u1_title else u1_display
            u2_label = f"{u2_title} · {u2_display}" if u2_title else u2_display
            u1_men = f'<a href="tg://user?id={u1_id}">{html.escape(u1_label)}</a>'
            u2_men = f'<a href="tg://user?id={u2_id}">{html.escape(u2_label)}</a>'
            await message.answer(f"🎉 Поздравляем! {u2_men} принял предложение о браке!. 👨‍⚖️ С сегодняшнего дня {u1_men} и {u2_men} теперь официально состоят в браке! 🍾❤️")
            return

    # 4. ОТКАЗ ОТ БРАКА
    if text == "отказ":
        if chat_id in PROPOSED_MARRIAGES and PROPOSED_MARRIAGES[chat_id][2] == user_id:
            del PROPOSED_MARRIAGES[chat_id]
            await message.reply("Разбитое сердце... Предложение брака отклонено. 💔")
            return

    # 5. ПРОВЕРКА БРАКА
    if text in ["браки", "мой брак"]:
        pair = database.check_marriage(chat_id, user_id)
        if not pair:
            await message.reply("Ты еще одинок. Напиши <code>брак</code> в ответ кому-то! 📭")
            return
        await message.reply(f"❤️ Твой official брак в этом чате:\n💍 <b>{pair[0]}</b> и <b>{pair[1]}</b>")
        return

    # 6. РАЗВОД
    if text == "развод":
        pair = database.check_marriage(chat_id, user_id)
        if not pair:
            await message.reply("Тебе не с кем разводиться!")
            return
        database.delete_marriage(chat_id, user_id)
        await message.reply(f"💔 Брак между <b>{pair[0]}</b> и <b>{pair[1]}</b> официально расторгнут.")
        return

    # 7. СОЗДАТЬ ТРИГГЕР
    if text.startswith("создать триггер"):
        is_user_admin = await rights.is_admin(bot, chat_id, user_id)
        if not is_user_admin:
            await message.reply("❌ Ошибка!: Создавать или изменять триггеры могут только администраторы группы!")
            return
        parts = message.text.split(maxsplit=3)
        if len(parts) < 4:
            await message.reply("📝 Формат: <code>создать триггер [слово] [текст ответа]</code>")
            return
        keyword = parts[2].lower().strip()
        reply_text = parts[3]
        database.add_trigger(chat_id, keyword, reply_text)
        await message.reply(f"✅ Триггер на слово <b>«{keyword}»</b> успешно создан!")
        return

    # 8. УДАЛИТЬ ТРИГГЕР
    if text.startswith("удалить триггер"):
        is_user_admin = await rights.is_admin(bot, chat_id, user_id)
        if not is_user_admin:
            await message.reply("❌ Отклонено: Вы не являетесь администратором!")
            return
        parts = message.text.split(maxsplit=2)
        if len(parts) < 3:
            await message.reply("📝 Формат: <code>удалить триггер [слово]</code>")
            return
        keyword = parts[2].lower().strip()
        database.delete_trigger(chat_id, keyword)
        await message.reply(f"🗑 Триггер на слово <b>«{keyword}»</b> удален!")
        return

    # 9. КУБЫ / КУБИК
    if text in ["кубы", "кубик", "куб"]:
        if message.chat.type in ["private"]:
            await message.answer("🎲 Кубы доступны только в группах!")
            return
        left = rate_limit("dice", user_id, chat_id, 30)
        if left:
            await message.reply(f"⏳ Подожди еще {left} секунд.")
            return
        dice_msg = await message.answer_dice(emoji="🎲")
        score = dice_msg.dice.value
        await asyncio.sleep(2)
        database.update_dice(chat_id, user_id, user_name, score)
        database.add_season_points(chat_id, user_id, 5)
        database.progress_daily_quest(chat_id, user_id, "dice", 1)
        database.progress_weekly_quest(chat_id, user_id, "dice", 1)
        mention = f'<a href="tg://user?id={user_id}">{user_name}</a>'
        await message.reply(f"🎲 {mention}, выпало число <b>{score}</b>!\nСтатистика обновлена.")
        return

    # 10. ТОП КУБЫ
    if text == "топ кубы":
        if message.chat.type in ["private"]:
            return
        await message.answer(top.build_top_dice_text(chat_id))
        return

    # 10.5. ПРОФИЛЬ / ИНВЕНТАРЬ / ОФОРМЛЕНИЕ / ЗАЛ СЛАВЫ
    if text in ["инвентарь", "инвентарь", "рюкзак"]:
        inv=database.get_inventory(user_id)
        lines=["🎒 <b>Твой инвентарь</b>", ""]
        if not inv: lines.append("Пока пусто. Загляни в магазин 🛍️")
        for item_id,name,desc,item_type,rarity,qty in inv:
            lines.append(f"{rarity_text(rarity)} <b>{html.escape(name)}</b> ×{qty}")
        await message.answer("\n".join(lines)); return

    if text in ["титулы", "мои титулы"]:
        titles=database.get_user_titles(user_id); lines=[f"🏷️ <b>Твои титулы</b> · {len(titles)}", ""]
        lines += [f"• {html.escape(t)}" for t in titles] or ["Титулов пока нет."]
        await message.answer("\n".join(lines)); return

    if text in ["оформление", "оформление профиля"]:
        await message.answer("🎨 <b>Оформление профиля</b>\n\n"+build_profile_actions_text(user_id), reply_markup=profile_custom_keyboard(user_id)); return

    if text in ["зал славы", "слава"]:
        rows=database.get_hall_of_fame(30); lines=["🏛️ <b>Зал славы Sapronem</b>", ""]
        if not rows: lines.append("Пока история победителей пуста.")
        current=None
        for season,place,uid,title in rows:
            if season!=current: current=season; lines.append(f"\n🏆 <b>{season}</b>")
            lines.append(f"#{place} · {html.escape(database.get_display_name(uid,'Игрок'))} · {html.escape(title)}")
        await message.answer("\n".join(lines)); return

    if text in ["профиль", "мой профиль", "анкета"] and message.chat.type == "private":
        profile=database.get_profile(user_id)
        if profile:
            caption=build_profile_text(message.from_user,0); photo_id=profile[4]
            if photo_id: await message.answer_photo(photo_id,caption=caption,reply_markup=profile_actions_keyboard(user_id))
            else: await message.answer(caption,reply_markup=profile_actions_keyboard(user_id))
        else: await message.answer("❌ Профиль ещё не создан. Напиши <code>заполнить анкету</code>.")
        return

    # 10.6. УЛУЧШЕННЫЕ ЗАДАНИЯ
    if text in ["задание", "задания"] and message.chat.type in ["group","supergroup"]:
        q=database.get_daily_quest(chat_id,user_id); w=database.get_weekly_quest(chat_id,user_id)
        await message.answer(f"📜 <b>Задания</b>\n\n☀️ <b>Сегодня</b>\n{q['title']}\nПрогресс: <b>{q['progress']}/{q['target']}</b>\n🎁 75 🪙 + 8 💎\n\n📅 <b>На неделю</b>\n{w['title']}\nПрогресс: <b>{w['progress']}/{w['target']}</b>\n🎁 300 🪙 + 25 💎\n\nЗабрать: <code>задание забрать</code> или <code>недельное задание забрать</code>"); return

    if text == "недельное задание забрать" and message.chat.type in ["group","supergroup"]:
        ok,q,coins,sapy=database.claim_weekly_quest(chat_id,user_id)
        if not ok: await message.answer("⏳ Недельное задание ещё не выполнено или награда уже забрана.")
        else: await message.answer(f"🎉 <b>Недельное задание выполнено!</b>\n\n+300 🪙\n+25 💎\n\nБаланс: <b>{sapy} 💎</b>")
        return

    if text in ["сундук", "сундуки"]:
        inv=[x for x in database.get_inventory(user_id) if x[3]=="chest"]
        if not inv: await message.answer("🎁 У тебя нет сундуков. Загляни в магазин."); return
        lines=["🎁 <b>Твои сундуки</b>", ""]
        for item_id,name,desc,typ,rarity,qty in inv: lines.append(f"{rarity_text(rarity)} {html.escape(name)} ×{qty} — <code>открыть {item_id}</code>")
        await message.answer("\n".join(lines)); return

    if text.startswith("открыть "):
        item_id=text.split(maxsplit=1)[1].strip(); ok,result,_=database.open_chest(user_id,item_id)
        await message.answer(("🎁 <b>Сундук открыт!</b>\n\n"+result) if ok else "❌ "+result); return

    # 11. ДОСТИЖЕНИЯ И НАГРАДЫ
    if text in ["достижения", "ачивки", "ачивки"]:
        rows = database.get_achievements(user_id)
        lines = ["🏅 <b>Твои достижения</b>", ""]
        if not rows:
            lines.append("Пока нет достижений. Играй, общайся и развивайся! 🚀")
        else:
            for _aid, title, desc, rarity, _at in rows:
                lines.append(f"{rarity_text(rarity)} <b>{html.escape(title)}</b>")
                lines.append(f"└ {html.escape(desc)}")
            lines += ["", f"🏅 Получено: <b>{len(rows)}</b>"]
        await message.answer("\n".join(lines))
        return

    if text == "награды":
        if message.chat.type not in ["group", "supergroup"]:
            await message.answer("🎁 Награды выдаются администрацией групп.")
            return
        rows = database.get_group_awards(chat_id, user_id)
        lines = ["🎁 <b>Твои награды</b>", ""]
        if not rows:
            lines.append("Пока наград нет.")
        else:
            for _aid, from_uid, name, desc, rarity, _at in rows:
                giver = database.get_display_name(from_uid, "Админ")
                lines.append(f"{'⭐' * rarity} <b>{html.escape(name)}</b> — от {html.escape(giver)}")
                lines.append(f"└ {html.escape(desc)}")
        await message.answer("\n".join(lines))
        return

    if text == "награда" or text.startswith("награда "):
        if message.chat.type not in ["group", "supergroup"]:
            return
        if not await rights.is_admin(bot, chat_id, user_id):
            await message.reply("❌ Только администратор группы может выдавать награды.")
            return
        if not message.reply_to_message:
            await message.reply("Ответь командой <code>награда 1</code> на сообщение пользователя.\n\n<code>награда</code> — список наград.")
            return
        target = message.reply_to_message.from_user
        if target.id == user_id:
            await message.reply("❌ Нельзя награждать самого себя.")
            return
        arg = text.removeprefix("награда").strip()
        if not arg:
            lines=["🎁 <b>Награды группы</b>", "", "Формат: <code>награда НОМЕР</code>", ""]
            for i,(rarity,name,desc) in enumerate(AWARD_DEFS,1):
                lines.append(f"<code>{i}</code>. {rarity_text(rarity)} · <b>{html.escape(name)}</b> — {html.escape(desc)}")
            await message.reply("\n".join(lines))
            return
        if not arg.isdigit() or not (1 <= int(arg) <= len(AWARD_DEFS)):
            await message.reply(f"❌ Выбери номер от 1 до {len(AWARD_DEFS)}.")
            return
        rarity,name,desc=AWARD_DEFS[int(arg)-1]
        database.add_group_award(chat_id,user_id,target.id,name,desc,rarity)
        database.log_admin_action(chat_id,user_id,"выдал награду",target.id,details=f"{name} · редкость {rarity}/5")
        label=database.get_display_name(target.id,target.full_name)
        title=database.get_user_title(target.id)
        if title: label=f"{title} · {label}"
        mention=f'<a href="tg://user?id={target.id}">{html.escape(label)}</a>'
        await message.reply(f"🎁 {mention} получил награду <b>{html.escape(name)}</b>!\n{'⭐'*rarity} Редкость: <b>{rarity}/5</b>")
        return

    # 11. ТИТУЛЫ
    if text in ["титулы", "титул"] or text.startswith("титул "):
        titles = database.get_user_titles(user_id)
        current = database.get_user_title(user_id)
        if text == "титулы" or text == "титул":
            lines = ["🏷️ <b>Твои титулы</b>", ""]
            if current:
                lines.append(f"✨ Сейчас: <b>{html.escape(current)}</b>")
                lines.append("")
            if titles:
                for i, title in enumerate(titles, 1):
                    mark = "✅" if title == current else "▫️"
                    lines.append(f"{mark} <code>{i}</code>. {html.escape(title)}")
                lines.append("")
                lines.append("Чтобы установить: <code>титул 1</code>")
            else:
                lines.append("У тебя пока нет титулов.")
            await message.answer("\n".join(lines))
            return
        arg = text.removeprefix("титул ").strip()
        chosen = None
        if arg.isdigit():
            idx = int(arg) - 1
            if 0 <= idx < len(titles):
                chosen = titles[idx]
        else:
            chosen = next((t for t in titles if t.lower() == arg.lower()), None)
        if not chosen:
            await message.answer("❌ Такого титула нет в твоей коллекции. Напиши <code>титулы</code>.")
            return
        database.set_user_title(user_id, chosen)
        await message.answer(f"🏷️ Титул установлен: <b>{html.escape(chosen)}</b>")
        return

    # 11. НИК
    if text.startswith("+ник"):
        nickname = message.text[4:].strip()
        if not nickname:
            await message.answer("✏️ Напиши так: <code>+ник ТвойНик</code>")
            return
        if len(nickname) > 32:
            await message.answer("❌ Ник максимум 32 символа.")
            return
        database.set_custom_nickname(user_id, nickname)
        await message.answer(f"✅ Ник установлен: <b>{html.escape(nickname)}</b>")
        return
    if text == "-ник":
        database.clear_custom_nickname(user_id)
        await message.answer(f"✅ Ник сброшен. Теперь используется имя Telegram: <b>{html.escape(message.from_user.full_name)}</b>")
        return

    # 12. ПРОФИЛЬ
    if text in ["профиль", "мой профиль", "мой профайл", "анкета"]:
        is_reply = bool(message.reply_to_message)
        target = message.reply_to_message.from_user if is_reply else message.from_user
        profile = database.get_profile(target.id)
        if not profile:
            await message.answer("❌ У данного пользователя ещё нет профиля!" if is_reply else "❌ У вас ещё нет профиля! Пропишите <code>заполнить анкету</code> в ЛС.")
            return
        _p_name, _p_age, _p_city, _p_bio, photo_id = profile
        caption = build_profile_text(target, chat_id if message.chat.type != "private" else 0)
        if photo_id:
            try:
                await bot.send_photo(chat_id=chat_id, photo=photo_id, caption=caption)
            except Exception as e:
                logger.exception(f"Ошибка отправки фото профиля (user_id: {target.id}): {e}")
                await message.answer(caption)
        else:
            await message.answer(caption)
        return

    # 12. SAPRONEM: глобальная валюта и VIP
    # 💎 Сапы и VIP общие для пользователя во всех группах.
    if text in ["сапы", "сап", "баланс", "кошелек", "кошелёк", "рюкзак", "инвентарь", "мешок"]:
        database.ensure_premium_user(user_id)
        sapy = database.get_sapy(user_id)
        vip_left = database.vip_seconds_left(user_id)
        vip_status = "👑 VIP активен" if vip_left else "▫️ VIP не активен"
        group_lines = ""
        if message.chat.type != "private":
            coins = database.get_coins(chat_id, user_id)
            season_points = database.get_season_points(chat_id, user_id)
            group_lines = (
                f"🪙 Монеты группы: <b>{coins}</b>\n"
                f"🏆 Очки сезона: <b>{season_points}</b>\n"
            )
        else:
            group_lines = "🪙 Монеты: <i>зависят от группы</i>\n"
        vip_full = (
            f"👑 VIP: <b>активен</b> — {vip_left // 86400} дн. {(vip_left % 86400) // 3600} ч. осталось"
            if vip_left else "👑 VIP: <b>нет</b>"
        )
        await message.answer(
            "🎒 <b>Рюкзак Sapronem</b>\n\n"
            f"💎 Сапы: <b>{sapy}</b>\n"
            f"{group_lines}"
            f"{vip_full}\n\n"
            "🛍️ <code>магазин</code> — предметы и VIP\n"
            "⭐ <code>пополнить сапы</code> — Telegram Stars"
        )
        return

    if text in ["вип", "vip", "магазин", "премиум"]:
        database.ensure_premium_user(user_id)
        sapy = database.get_sapy(user_id)
        vip_left = database.vip_seconds_left(user_id)
        if vip_left:
            days = vip_left // 86400
            hours = (vip_left % 86400) // 3600
            status = f"✅ активен ещё <b>{days} дн. {hours} ч.</b>"
        else:
            status = "❌ не активен"
        await message.answer(
            "💎 <b>Sapronem VIP</b>\n\n"
            f"Твой баланс: <b>{sapy} 💎</b>\n"
            f"Статус: {status}\n\n"
            "VIP на 30 дней — <b>100 💎</b>\n\n"
            "🌱 +1 грядка\n"
            "🎁 +100 🪙 к ежедневному бонусу\n"
            "✨ VIP-статус в профиле\n\n"
            "Купить: <code>купить вип</code>"
        )
        return

    if text in ["купить вип", "купить vip", "вип купить"]:
        ok, balance, until = database.buy_vip(user_id, price=100, days=30)
        if not ok:
            await message.answer(
                f"❌ Не хватает 💎 сапов. Нужно <b>100</b>, у тебя <b>{balance}</b>.\n\n"
                "Приглашай друзей — за каждого нового пользователя начисляется 💎."
            )
            return
        await message.answer(
            "👑 <b>VIP активирован на 30 дней!</b>\n\n"
            "🌱 +1 грядка\n"
            "🎁 +100 🪙 к ежедневному бонусу\n"
            "✨ VIP-статус в профиле\n\n"
            "Спасибо, что развиваешь Sapronem 💎"
        )
        return

    # 12.5. МАГАЗИН И ПРЕМИАЛЬНЫЕ ПРЕДМЕТЫ
    if text in ["магазин", "шоп", "shop"]:
        items = database.get_shop_items()
        lines = ["🛍️ <b>Магазин Sapronem</b>", f"\nБаланс: <b>{database.get_sapy(user_id)} 💎</b>\n"]
        for item_id, name, description, price, item_type in items:
            lines.append(f"<b>{html.escape(name)}</b> — {price} 💎\n{html.escape(description)}\nID: <code>{html.escape(item_id)}</code>")
        lines.append("\nКупить: <code>купить ID</code>")
        lines.append("\n💳 <b>Пополнить сапы за Telegram Stars:</b>")
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"{pkg['title']} — {pkg['stars']} ⭐", callback_data=f"buy_stars_{key}")]
            for key, pkg in STAR_PACKAGES.items()
        ])
        await message.answer("\n\n".join(lines), reply_markup=keyboard)
        return

    if text.startswith("купить "):
        item_id = text.split(maxsplit=1)[1].strip()
        ok, result, balance = database.buy_shop_item(user_id, item_id)
        if not ok:
            await message.answer(f"❌ {html.escape(str(result))}")
            return
        await message.answer(f"🛍️ <b>Покупка успешна!</b>\n\n{html.escape(str(result))}\n\nБаланс: <b>{balance} 💎</b>")
        return

    if text in ["подарить набор", "подарок"]:
        if not message.reply_to_message:
            await message.answer("🎁 Ответь этой командой на сообщение друга, которому хочешь подарить набор.")
            return
        target_id = message.reply_to_message.from_user.id
        ok, result = database.use_gift_pack(user_id, target_id)
        if not ok:
            await message.answer(f"❌ {html.escape(str(result))}")
            return
        target_name = html.escape(message.reply_to_message.from_user.full_name)
        await message.answer(f"{html.escape(str(result))}\n\n🎁 Подарок отправлен: <b>{target_name}</b>")
        return

    # 12.9. УРОВЕНЬ / КОЛЛЕКЦИЯ / МАСТЕРСТВО
    if text in ["уровень", "уровень игрока", "xp"]:
        level,cur,need,total=database.get_level_progress(user_id)
        filled=min(10, int(cur/need*10)) if need else 10
        await message.answer(f"⭐ <b>Уровень {level}</b>\n\n{'▰'*filled}{'▱'*(10-filled)}\n<b>{cur}/{need} XP</b>\n\nXP даётся за сообщения, задания, события, ферму и достижения.")
        return
    if text in ["мастерство", "навыки"]:
        rows=database.get_mastery(user_id); lines=["🏅 <b>Мастерство</b>",""]
        for skill,xp,level in rows: lines.append(f"• <b>{html.escape(skill)}</b> — {level} ур. · {xp} XP")
        if len(lines)==2: lines.append("Пока нет навыков. Начни играть!")
        await message.answer("\n".join(lines)); return
    if text in ["коллекция", "моя коллекция"]:
        t,a,i=database.get_collection_stats(user_id); await message.answer(f"📚 <b>Коллекция</b>\n\n🏷️ Титулы: <b>{t}</b>\n🏅 Достижения: <b>{a}</b>\n🎨 Предметы: <b>{i}</b>"); return
    if text in ["история сезонов", "история сезона"]:
        rows=database.get_season_history(user_id); lines=["🏆 <b>История сезонов</b>",""]
        if not rows: lines.append("Пока нет призовых мест.")
        for season,place,title in rows: lines.append(f"🏆 {season} · #{place} · {html.escape(title)}")
        await message.answer("\n".join(lines)); return

    # 12.95. ВЗАИМОДЕЙСТВИЯ
    if text in ["лайк", "+лайк"]:
        if message.chat.type not in ["group","supergroup"] or not message.reply_to_message:
            await message.answer("❤️ Ответь командой <code>лайк</code> на сообщение игрока."); return
        target=message.reply_to_message.from_user
        ok,count=database.like_player(chat_id,user_id,target.id)
        await message.answer(("❤️ Лайк поставлен!" if ok else "❤️ Ты уже ставил этому игроку лайк.")+f"\nВсего лайков: <b>{count}</b>"); return
    if text in ["лайки", "мои лайки"]:
        count=database.get_like_count(chat_id,user_id) if message.chat.type in ["group","supergroup"] else 0
        await message.answer(f"❤️ У тебя <b>{count}</b> лайков в этой группе."); return

    # 12.96. ПОДАРОК ПРЕДМЕТА
    if text.startswith("подарить ") and message.chat.type in ["group","supergroup"]:
        if not message.reply_to_message:
            await message.answer("🎁 Ответь на сообщение игрока: <code>подарить frame_neon</code>"); return
        item_id=text.split(maxsplit=1)[1].strip(); target=message.reply_to_message.from_user
        ok,result=database.gift_inventory_item(user_id,target.id,item_id)
        await message.answer((f"🎁 Подарок отправлен: <b>{html.escape(result)}</b>" if ok else f"❌ {html.escape(result)}")); return

    # 12.97. МИНИ-ИГРЫ
    if text in ["лимит", "лимит мини-игр", "мой лимит"]:
        if message.chat.type not in ["group","supergroup"]:
            await message.answer("🎯 Лимит мини-игр можно посмотреть в группе.")
            return
        left = database.get_minigame_limit_left(chat_id, user_id)
        await message.answer(f"🎯 Сегодня в мини-играх можно заработать ещё <b>{left} 🪙</b>.\nЛимит обновится в полночь.")
        return
    if text.startswith("реакция"):
        if message.chat.type not in ["group","supergroup"]: return
        left=rate_limit("reaction", user_id, chat_id, 15)
        if left:
            await message.answer(f"⚡ Подожди {left} сек. перед новой реакцией.")
            return
        await asyncio.sleep(random.uniform(0.25,0.8))
        await message.answer("⚡ ЖМИ: <code>жми</code>")
        return
    if text in ["жми", "мишень"]:
        if message.chat.type not in ["group","supergroup"]: return
        left=rate_limit("click", user_id, chat_id, 10)
        if left:
            await message.answer(f"🎯 Подожди {left} сек.")
            return
        database.ensure_economy_user(chat_id,user_id)
        coins,xp,remaining=database.minigame_claim(chat_id,user_id,random.randint(5,15),10)
        if not coins:
            await message.answer("🎯 Дневной лимит мини-игр исчерпан. Возвращайся завтра!")
            return
        database.add_mastery_xp(user_id,"Мини-игры",10)
        await message.answer(f"🎯 Попадание! +{coins} 🪙 и +{xp} XP.\nДо дневного лимита осталось: <b>{remaining} 🪙</b>.")
        return
    if text.startswith("викторина"):
        if message.chat.type not in ["group","supergroup"]: return
        left=rate_limit("quiz", user_id, chat_id, 30)
        if left:
            await message.answer(f"🧠 Подожди {left} сек. перед новой викториной.")
            return
        questions=[("Столица Франции?","париж"),("Сколько дней в неделе?","7"),("Какой символ у сапов?","💎")]
        q,a=random.choice(questions)
        pending_quizzes[(chat_id,user_id)]=(a,time.time()+20)
        await message.answer(f"🧠 <b>Викторина</b>\n\n{q}\nОтветь в течение 20 секунд!")
        return
    quiz=pending_quizzes.get((chat_id,user_id))
    if quiz and message.chat.type in ["group","supergroup"]:
        answer,expires_at=quiz
        pending_quizzes.pop((chat_id,user_id),None)
        # Просроченный вопрос не должен «съедать» следующую команду —
        # в этом случае сообщение продолжает обрабатываться обычными хендлерами.
        if time.time()<=expires_at:
            if text==answer.lower():
                database.ensure_economy_user(chat_id,user_id)
                coins,xp,remaining=database.minigame_claim(chat_id,user_id,25,20)
                if coins:
                    database.add_mastery_xp(user_id,"Мини-игры",20)
                    await message.answer(f"🧠 <b>Правильно!</b> +{coins} 🪙 и +{xp} XP.\nДо дневного лимита: <b>{remaining} 🪙</b>.")
                else:
                    await message.answer("🧠 <b>Правильно!</b> Но дневной лимит мини-игр уже исчерпан — награды нет.")
            else:
                await message.answer("❌ Неправильно. Повезёт в следующий раз!")
            return

    # 12.98. 1.19: квест-путь, рекорды, наборы коллекции
    if text in ["путь", "квест-путь", "путь новичка"]:
        current,done,checks,titles,claimed=database.get_quest_path_status(user_id)
        lines=["🗺️ <b>Путь Sapronem</b>","",f"Прогресс: <b>{done}/5</b>",""]
        for i,(title,ok) in enumerate(zip(titles,checks),1): lines.append(("✅ " if ok else ("🔒 " if i>current else "🎯 "))+f"{i}. {title}")
        if done>=5 and not claimed: lines.append("\n🎁 Готово! Напиши <code>забрать путь</code>.")
        elif claimed: lines.append("\n🏁 Путь завершён.")
        await message.answer("\n".join(lines)); return
    if text in ["забрать путь", "награда пути"]:
        ok,result,_=database.claim_quest_path(user_id); await message.answer(("🎉 <b>Путь завершён!</b>\n"+result) if ok else "❌ "+result); return
    if text in ["уведомления", "уведомление"]:
        rows=database.get_notifications(user_id,20); lines=["🔔 <b>Уведомления</b>",""]
        if not rows: lines.append("Уведомлений пока нет.")
        for _id,ntext,created,read in rows:
            dt=time.strftime("%d.%m %H:%M",time.localtime(created)); lines.append(f"{'▫️' if read else '🔔'} {dt} · {html.escape(ntext)}")
        database.mark_notifications_read(user_id); await message.answer("\n".join(lines)); return
    if text.startswith("сравнить"):
        if message.chat.type not in ["group","supergroup"] or not message.reply_to_message:
            await message.answer("⚔️ Ответь командой <code>сравнить</code> на сообщение игрока."); return
        target=message.reply_to_message.from_user
        a=database.get_level_progress(user_id); b=database.get_level_progress(target.id)
        ar=database.get_personal_records(user_id,chat_id); br=database.get_personal_records(target.id,chat_id)
        ac=database.get_collection_stats(user_id); bc=database.get_collection_stats(target.id)
        lines=["⚔️ <b>Сравнение игроков</b>","",f"👤 <b>{html.escape(message.from_user.full_name)}</b> vs <b>{html.escape(target.full_name)}</b>","",f"⭐ Уровень: <b>{a[0]}</b> — <b>{b[0]}</b>",f"🏆 Сезон: <b>{ar['season']}</b> — <b>{br['season']}</b>",f"💬 Сообщения: <b>{ar['messages']}</b> — <b>{br['messages']}</b>",f"🏅 Достижения: <b>{ac[1]}</b> — <b>{bc[1]}</b>",f"🧩 Предметы: <b>{ac[2]}</b> — <b>{bc[2]}</b>",f"❤️ Лайки: <b>{ar['likes']}</b> — <b>{br['likes']}</b>"]
        await message.answer("\n".join(lines)); return

    if text in ["рекорды", "мои рекорды"]:
        r=database.get_personal_records(user_id, chat_id if message.chat.type in ["group","supergroup"] else 0)
        await message.answer("📈 <b>Мои рекорды</b>\n\n" f"🏆 Лучшие очки сезона: <b>{r['season']}</b>\n💬 Сообщений: <b>{r['messages']}</b>\n🎲 Очки кубов: <b>{r['dice']}</b>\n⭐ Уровень: <b>{r['level']}</b> · XP <b>{r['xp']}</b>\n🎁 Подарков отправлено: <b>{r['gifts']}</b>\n❤️ Получено лайков: <b>{r['likes']}</b>"); return
    if text in ["наборы", "наборы коллекции"]:
        rows=database.collection_sets_status(user_id); lines=["🧩 <b>Наборы коллекции</b>",""]
        for sid,name,owned,total,reward,complete in rows: lines.append(("✅" if complete else "🔒")+f" <b>{html.escape(name)}</b> — {owned}/{total}\n🎁 {html.escape(reward)}")
        await message.answer("\n".join(lines)); return
    if text.startswith("забрать набор "):
        sid=text.split(maxsplit=2)[2].strip(); ok,result=database.claim_collection_set(user_id,sid); await message.answer(("🎉 Набор собран! "+result) if ok else "❌ "+result); return
    if text.startswith("угадать") or text.startswith("число"):
        if message.chat.type not in ["group","supergroup"]: return
        left=rate_limit("guess", user_id, chat_id, 30)
        if left:
            await message.answer(f"🎯 Подожди {left} сек.")
            return
        n=random.randint(1,20)
        pending_quizzes[(chat_id,user_id)]=(str(n),time.time()+20)
        await message.answer("🎯 Я загадал число от 1 до 20. Напиши число в течение 20 секунд!"); return

    # 13. ОГРАНИЧЕНИЕ ЛС
    # Всё, что ниже (топ, ферма, варны, модерация, карма, РП, триггеры) —
    # только для групп. Этот блок обязательно должен идти отдельным
    # верхнеуровневым "if" (не elif), иначе он может случайно перехватить
    # часть команд, написанных в группе.
    if message.chat.type in ["private"]:
        await message.answer("🤖 В ЛС пока ограниченный выбор команд. Есть только команды ПИНГ и Заполнить анкету. Добавьте меня в группу для полного функционала бота!")
        return

    # 13. ЕЖЕДНЕВНЫЙ БОНУС
    if text in ["бонус", "ежедневный бонус", "дейлик"]:
        if message.chat.type in ["group", "supergroup"] and not group_feature_enabled(chat_id, "economy"):
            await message.answer("💎 Экономика отключена администратором этой группы."); return
        await send_daily_bonus(message, message.from_user)
        return

    if text in ["задание", "задания", "дейлик задание"]:
        if not group_feature_enabled(chat_id, "quests"):
            await message.answer("📜 Задания отключены администратором этой группы."); return
        await message.answer(build_daily_quest_text(chat_id, user_id))
        return

    if text in ["задание забрать", "забрать задание"]:
        if not group_feature_enabled(chat_id, "quests"):
            await message.answer("📜 Задания отключены администратором этой группы."); return
        ok, q, coins_total, sapy_total = database.claim_daily_quest(chat_id, user_id)
        if not ok:
            if q["claimed"]:
                await message.answer("🎁 Награда за сегодняшнее задание уже получена.")
            else:
                await message.answer(f"⏳ Задание ещё не выполнено: <b>{q['progress']}/{q['target']}</b>.")
            return
        database.add_player_xp(user_id, 20)
        database.add_mastery_xp(user_id, "Задания", 15)
        await message.answer(f"🎉 <b>Ежедневное задание выполнено!</b>\n\n+75 🪙\n+8 💎\n\nБаланс: <b>{sapy_total} 💎</b>")
        return

    if text in ["сезон", "сезоны", "рейтинг сезона"]:
        if not group_feature_enabled(chat_id, "seasons"):
            await message.answer("🏆 Сезоны отключены администратором этой группы."); return
        await message.answer(build_season_text(chat_id, user_id))
        return

    if text in ["событие", "ивент"]:
        if not group_feature_enabled(chat_id, "events"):
            await message.answer("🎉 События отключены администратором этой группы."); return
        event_id, title, desc = database.current_event()
        await message.answer(f"🎉 <b>{html.escape(title)}</b>\n\n{html.escape(desc)}\n\nСобытие меняется каждую неделю.")
        return

    # 13. ТОП ВСЕХ (СООБЩЕНИЯ)
    if text in ["топ весь", "топ вся", "топ соо", "топ сообщений"]:
        await message.answer(top.build_top_messages_text(chat_id))
        return

    # 14. ФЕРМА
    if text == "ферма":
        if not group_feature_enabled(chat_id, "farm"):
            await message.answer("🌱 Ферма отключена администратором этой группы."); return
        first = database.ensure_economy_user(chat_id, user_id)
        if first:
            await message.answer(
                "🎉 <b>Добро пожаловать на ферму!</b>\n\n"
                "Тебе начислено <b>100 🪙</b> стартовых монет.\n"
                "Посади первую культуру командой <code>посадить морковь</code>."
            )
        await message.answer(farm.build_farm_text(chat_id, user_id), reply_markup=group_menu())
        return

    # 15. ПОСАДИТЬ
    if text.startswith("посадить"):
        database.ensure_economy_user(chat_id, user_id)
        parts = message.text.split(maxsplit=1)
        if len(parts) < 2:
            await message.reply(
                "Укажи культуру: <code>посадить морковь</code>\n"
                "Доступно: " + ", ".join(farm.CROPS.keys())
            )
            return
        success, reply_text = farm.plant(chat_id, user_id, parts[1])
        await message.reply(reply_text)
        return

    # 16. СОБРАТЬ
    if text == "собрать":
        database.ensure_economy_user(chat_id, user_id)
        event_id, _, _ = database.current_event()
        multiplier = 1.25 if event_id == "harvest" else 1.0
        success, reply_text = farm.harvest(chat_id, user_id, reward_multiplier=multiplier)
        if success:
            database.progress_daily_quest(chat_id, user_id, "harvest", 1)
            database.progress_weekly_quest(chat_id, user_id, "harvest", 1)
            database.add_season_points(chat_id, user_id, 10)
            database.add_player_xp(user_id, 12)
            database.add_mastery_xp(user_id, "Ферма", 10)
        await message.reply(reply_text)
        return

    # 17. ПРОСМОТР ВАРНОВ
    if text in ["варны", "мои варны", "предупреждения"]:
        is_reply = bool(message.reply_to_message)
        target = message.reply_to_message.from_user if is_reply else message.from_user
        cursor = database.conn.cursor()
        cursor.execute("SELECT warns FROM reputation WHERE chat_id = ? AND user_id = ?", (chat_id, target.id))
        res = cursor.fetchone()
        user_warns = res[0] if res else 0
        target_display = database.get_display_name(target.id, target.full_name)
        target_title = database.get_user_title(target.id)
        target_label = f"{target_title} · {target_display}" if target_title else target_display
        mention = f'<a href="tg://user?id={target.id}">{html.escape(target_label)}</a>'
        await message.answer(f"⚠️ Предупреждения {mention}: <b>{user_warns}/3</b>")
        return

    # 18. БЛОК МОДЕРАЦИИ (БАН, КИК, МУТ)
    cmd_prefixes = ("бан", "/ban", "кик", "/kick", "мут", "размут", "разбан", "варн", "пред", "снять варны")
    if text.startswith(cmd_prefixes):
        is_user_admin = await rights.is_admin(bot, chat_id, user_id)
        if not is_user_admin:
            await message.reply("❌ Отклонено: Вы не админ!")
            return
        if not message.reply_to_message:
            await message.answer("Ответите этой командой на сообщение!")
            return
        target = message.reply_to_message.from_user
        target_display = database.get_display_name(target.id, target.full_name)
        target_title = database.get_user_title(target.id)
        target_label = f"{target_title} · {target_display}" if target_title else target_display
        t_mention = f'<a href="tg://user?id={target.id}">{html.escape(target_label)}</a>'
        log_action = None
        log_details = ""
        try:
            if text.startswith(("бан", "/ban")):
                await bot.ban_chat_member(chat_id, target.id)
                await message.answer(f"🔨 Пользователь {t_mention} был забанен!")
                log_action = "забанил"
            elif text.startswith("разбан"):
                await bot.unban_chat_member(chat_id, target.id, only_if_banned=True)
                await message.answer(f"🔓 Пользователь {t_mention} был разбанен!")
                log_action = "разбанил"
            elif text.startswith(("кик", "/kick")):
                await bot.ban_chat_member(chat_id, target.id)
                await bot.unban_chat_member(chat_id, target.id)
                await message.answer(f"🏃 Пользователь {t_mention} был кикнут!")
                log_action = "кикнул"
            elif text.startswith(("варн", "пред")):
                current_warns = database.add_warn(chat_id, target.id)
                log_action = "варн"
                log_details = f"{current_warns}/3"
                if current_warns >= 3:
                    await bot.ban_chat_member(chat_id, target.id)
                    database.reset_warns(chat_id, target.id)
                    await message.answer(f"🔨 {t_mention} получил 3/3 Предупреждений и был забанен!")
                    log_action = "варн → бан"
                else:
                    await message.answer(f"⚠️ Варн {t_mention}! Всего: <b>{current_warns}/3</b>")
            elif text.startswith("снять варны"):
                database.reset_warns(chat_id, target.id)
                await message.answer(f"✅ С пользователя {t_mention} сняты все варны!")
                log_action = "снял варны"
            elif text.startswith("размут"):
                await bot.restrict_chat_member(
                    chat_id=chat_id, user_id=target.id,
                    permissions=types.ChatPermissions(
                        can_send_messages=True, can_send_audios=True, can_send_documents=True,
                        can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                        can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                        can_add_web_page_previews=True
                    )
                )
                await message.answer(f"🔊 Пользователь {t_mention} размучен!")
                log_action = "размутил"
            elif text.startswith("мут"):
                parts = (message.text or "").split(maxsplit=2)
                duration_str = "5м"
                reason = ""
                if len(parts) > 1: duration_str = parts[1].lower()
                if len(parts) > 2: reason = parts[2]
                seconds = 300
                try:
                    if duration_str.endswith(("м", "m")): seconds = int(duration_str[:-1]) * 60
                    elif duration_str.endswith(("ч", "h")): seconds = int(duration_str[:-1]) * 3600
                    elif duration_str.endswith(("д", "d")): seconds = int(duration_str[:-1]) * 86400
                    elif duration_str.isdigit(): seconds = int(duration_str) * 60
                    elif len(parts) > 1:
                        raise ValueError("неверный формат длительности")
                except ValueError:
                    await message.answer("⏳ Формат: <code>мут 10м причина</code>, <code>мут 2ч</code> или <code>мут 1д</code>.")
                    return
                seconds = max(60, min(30 * 86400, seconds))
                until_date = int(time.time() + seconds)
                await bot.restrict_chat_member(chat_id=chat_id, user_id=target.id, permissions=types.ChatPermissions(can_send_messages=False), until_date=until_date)
                reply_msg = f"🔇 Пользователь {t_mention} замучен на <b>{html.escape(duration_str)}</b>."
                if reason: reply_msg += f"\n📄 Причина: {html.escape(reason)}"
                await message.answer(reply_msg)
                log_action = "замутил"
                log_details = f"{duration_str}" + (f" · {reason[:200]}" if reason else "")
            if log_action:
                database.log_admin_action(chat_id, user_id, log_action, target.id, details=log_details)
        except Exception as e:
            logger.exception(f"Ошибка модерации (команда: {text!r}, chat_id: {chat_id}): {e}")
            await message.answer(f"❌ Ошибка. Проверьте права админа у бота.")
        return

    # 19. СТАТИСТИКА РЕПУТАЦИИ
    if text in ["+", "плюс", "спасибо", "-", "минус", "карма", "стата"]:
        if text in ["карма", "стата"]:
            target = message.reply_to_message.from_user if message.reply_to_message else message.from_user
            val = database.get_karma(chat_id, target.id)
            await message.answer(f"Репутация {html.escape(database.get_display_name(target.id, target.full_name))}: <b>{val}</b> очков. 🏆")
            return
        if not message.reply_to_message: return
        target = message.reply_to_message.from_user
        if target.id == user_id:
            await message.answer("Нельзя изменять карму самому себе! ❌")
            return
        change = 1 if text in ["+", "плюс", "спасибо"] else -1
        left = rate_limit(f"karma_{change:+d}", user_id, chat_id, 30)
        if left:
            await message.answer(f"⏳ Подожди {left} сек. перед следующей оценкой кармы.")
            return
        new_val = database.update_karma(chat_id, target.id, change)
        await message.answer(f"📊 Карма пользователя {html.escape(database.get_display_name(target.id, target.full_name))} изменена!\nТекущая карма: <b>{new_val}</b>")
        return

    # 20. РП КОМАНДЫ
    rp_action = rp.check_rp(message.text)
    if rp_action:
        if not message.reply_to_message:
            await message.answer("РП-команды пишутся в ответ на сообщение! 📋")
            return
        target = message.reply_to_message.from_user
        emoji, act = rp_action
        my_title = database.get_user_title(user_id)
        my_label = f"{my_title} · {user_name}" if my_title else user_name
        target_display = database.get_display_name(target.id, target.full_name)
        target_title = database.get_user_title(target.id)
        target_label = f"{target_title} · {target_display}" if target_title else target_display
        f_men = f'<a href="tg://user?id={user_id}">{html.escape(my_label)}</a>'
        t_men = f'<a href="tg://user?id={target.id}">{html.escape(target_label)}</a>'
        await message.answer(f"{emoji} {f_men} {act} {t_men}")
        return

    # 21. ПРОВЕРКА ОБЫЧНЫХ ТРИГГЕРОВ (единственная проверка, в самом конце —
    # чтобы кастомные триггеры не перекрывали встроенные команды выше)
    trigger_reply = database.get_trigger(chat_id, text)
    if trigger_reply:
        # Триггеры создаются админами, но могут содержать «<» и «&» —
        # экранируем, чтобы не сломать HTML-разметку всего сообщения.
        await message.answer(html.escape(trigger_reply))
        return

async def main():
    if not TOKEN:
        raise RuntimeError("TOKEN не задан: впиши его в config.py")
    database.init_db()
    try:
        await bot.delete_webhook(drop_pending_updates=True)
    except TelegramNetworkError:
        print("[ОШИБКА] Нет соединения с Telegram API. Проверь прокси/VPN в config.py (PROXY) и интернет.")
        await bot.session.close()
        return
    print("Бот успешно запущен в модульном режиме!")
    try:
        await dp.start_polling(bot)
    except TelegramNetworkError:
        print("[ОШИБКА] Соединение с Telegram API потеряно. Проверь прокси/VPN и попробуй снова.")

if __name__ == "__main__":
    asyncio.run(main())
