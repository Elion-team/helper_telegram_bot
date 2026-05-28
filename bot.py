import logging
import time
from collections import defaultdict
from datetime import datetime
import io

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
    CallbackQueryHandler,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError

from config import (
    BOT_TOKEN, ADMIN_IDS, NOTIFICATION_TEXT, 
    MESSAGES_PER_PAGE, ENABLE_EXPORT, AUTO_CLEANUP_ON_START
)
from database import (
    init_db,
    save_chat,
    save_user,
    save_message,
    save_attachment,
    log_action,
    search_messages,
    get_recent_messages,
    get_report,
    get_total_messages_count,
    cleanup_old_messages,
    export_to_csv,
)

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

NOTIFICATION_SENT = set()
# Хранилище для пагинации
PAGINATION_STORAGE = defaultdict(lambda: {'type': 'recent', 'page': 0})


class FloodControl:
    def __init__(self, limit: int = 5, period: float = 3.0):
        self.limit = limit
        self.period = period
        self.history = defaultdict(list)
        self.warned_users = defaultdict(float)

    def is_flooding(self, user_id: int) -> bool:
        now = time.time()
        self.history[user_id] = [t for t in self.history[user_id] if now - t < self.period]
        if len(self.history[user_id]) >= self.limit:
            return True
        self.history[user_id].append(now)
        return False

    def should_warn(self, user_id: int) -> bool:
        now = time.time()
        if now - self.warned_users[user_id] > 10.0:
            self.warned_users[user_id] = now
            return True
        return False


flood_control = FloodControl(limit=5, period=3.0)


def format_date(iso_date_str: str) -> str:
    try:
        dt = datetime.strptime(iso_date_str, "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return iso_date_str


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


async def send_paginated_result(update: Update, chat_id: int, page: int, search_params=None):
    # Отправляет сообщение с пагинацией
    # Проверяем, есть ли сообщение для ответа
    if not update.message:
        return
    
    offset = page * MESSAGES_PER_PAGE
    
    if search_params:
        messages = search_messages(
            author=search_params.get('author'),
            date=search_params.get('date'),
            keyword=search_params.get('keyword'),
            chat_id=chat_id,
            limit=MESSAGES_PER_PAGE,
            offset=offset
        )
        total = get_total_messages_count(chat_id)
        result_type = "search"
    else:
        messages = get_recent_messages(chat_id=chat_id, limit=MESSAGES_PER_PAGE, offset=offset)
        total = get_total_messages_count(chat_id)
        result_type = "recent"
    
    if not messages:
        if page == 0:
            await update.message.reply_text("Журнал пуст.")
        else:
            await update.message.reply_text("Это последняя страница.")
        return
    
    result = f"📄 Страница {page + 1}\n\n"
    for msg in messages:
        sent_at = format_date(msg["sent_at"])
        author = msg["full_name"] or msg["username"] or "Неизвестный"
        author_safe = author.replace('_', '\\_').replace('*', '\\*').replace('[', '\\[')
        tg_msg_id = msg.get("telegram_message_id")
        
        if msg["text"]:
            display_text = msg["text"].replace('_', '\\_').replace('*', '\\*').replace('[', '\\[')[:200]
            if len(msg["text"]) > 200:
                display_text += "..."
        elif msg["has_attachment"] and msg["file_name"]:
            if tg_msg_id:
                chat_id_clean = str(chat_id).replace('-100', '')
                link = f"https://t.me/c/{chat_id_clean}/{tg_msg_id}"
                display_text = f"[📎 {msg['file_name']}]({link})"
            else:
                display_text = f"📎 {msg['file_name']}"
        elif msg["has_attachment"]:
            if tg_msg_id:
                chat_id_clean = str(chat_id).replace('-100', '')
                link = f"https://t.me/c/{chat_id_clean}/{tg_msg_id}"
                display_text = f"[📎 вложение]({link})"
            else:
                display_text = "📎 вложение"
        else:
            display_text = "\\[пустое сообщение]"
        
        result += f"{sent_at} — {author_safe}:\n{display_text}\n\n"
    
    # Кнопки пагинации
    keyboard = []
    nav_buttons = []
    
    if page > 0:
        nav_buttons.append(InlineKeyboardButton("◀️ Назад", callback_data=f"{result_type}_prev_{page}"))
    
    total_pages = (total + MESSAGES_PER_PAGE - 1) // MESSAGES_PER_PAGE
    if page + 1 < total_pages:
        nav_buttons.append(InlineKeyboardButton("Вперёд ▶️", callback_data=f"{result_type}_next_{page}"))
    
    if nav_buttons:
        keyboard.append(nav_buttons)
    
    # Кнопка экспорта (только для админов)
    if update.effective_user and is_admin(update.effective_user.id) and ENABLE_EXPORT:
        keyboard.append([InlineKeyboardButton("📥 Экспорт в CSV", callback_data=f"export_{chat_id}")])
    
    reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    
    await update.message.reply_text(result[:4000], parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    log_action(user_id, "start", "Запросил справку")

    help_text = (
        "🤖 *Бот журналирования сообщений*\n\n"
        "📌 *Основные команды:*\n"
        "/start — показать эту справку\n"
        "/status — проверка работы бота\n"
        "/recent — последние сообщения (с пагинацией)\n"
        "/search <автор> <дата> <слово> — поиск по журналу\n"
        "/report — краткий отчёт по чату (админ)\n"
        "/notify — показать уведомление (админ)\n"
        "/cleanup [дни] — очистить старые сообщения (админ)\n"
        "/export — экспорт всех сообщений в CSV (админ)\n"
        "/stats — общая статистика\n\n"
        "📎 *Вложения:*\n"
        "Фото, документы, видео, аудио — автоматически сохраняются\n"
        "Под каждым файлом есть кнопка перехода к исходному сообщению\n\n"
        "🔍 *Примеры поиска:*\n"
        "/search Максим — по никнейму или юзернейму\n"
        "/search 20.05 — по дате\n"
        "/search отчет — по ключевому слову\n"
        "/search Максим 20.05 отчет — комбинированный"
    )

    await update.message.reply_text(help_text, parse_mode=ParseMode.MARKDOWN)


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    log_action(user_id, "status", "Проверил статус")
    await update.message.reply_text("✅ Бот работает. База данных активна.")


async def recent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user or not update.effective_chat:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    if not is_admin(user_id):
        log_action(user_id, "recent_denied", "Попытка доступа без прав")
        await update.message.reply_text("⛔ У вас нет прав для выполнения этой команды.")
        return

    log_action(user_id, "recent", "Запросил последние сообщения")
    chat_id = update.effective_chat.id
    
    await send_paginated_result(update, chat_id, 0, search_params=None)


async def search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user or not update.effective_chat:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    if context.args:
        if len(context.args) > 10:
            await update.message.reply_text("❌ Ошибка: слишком много аргументов для поиска (максимум 10).")
            return
        for arg in context.args:
            if len(arg) > 100:
                await update.message.reply_text("❌ Ошибка: длина одного ключевого слова не должна превышать 100 символов.")
                return

    log_action(user_id, "search", " ".join(context.args) if context.args else "без параметров")
    chat_id = update.effective_chat.id

    if not context.args:
        await update.message.reply_text(
            "🔍 *Использование:* /search [юзернейм / ник] [дата] [ключевое слово]\n"
            "📝 *Пример:* /search Максим 20.05 отчет\n\n"
            "Дата может быть в формате ДД.ММ или ДД.ММ.ГГГГ",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    author = None
    date = None
    keyword = None

    for arg in context.args:
        if "." in arg and len(arg.split(".")) >= 2:
            try:
                parts = arg.split(".")
                if len(parts) == 2:
                    datetime.strptime(arg, "%d.%m")
                    date = arg
                elif len(parts) == 3:
                    datetime.strptime(arg, "%d.%m.%Y")
                    date = arg
                else:
                    raise ValueError
            except ValueError:
                if not keyword:
                    keyword = arg
                else:
                    keyword += f" {arg}"
        else:
            if not author:
                author = arg
            elif not keyword:
                keyword = arg
            else:
                keyword += f" {arg}"

    search_params = {'author': author, 'date': date, 'keyword': keyword}
    messages = search_messages(**search_params, chat_id=chat_id, limit=MESSAGES_PER_PAGE, offset=0)

    if not messages:
        await update.message.reply_text("🔍 Сообщения по вашему запросу не найдены.")
        return

    result = "🔍 *Результаты поиска:*\n\n"
    for msg in messages:
        sent_at = format_date(msg["sent_at"])
        author_name = msg["full_name"] or msg["username"] or "Неизвестный"
        author_safe = author_name.replace('_', '\\_').replace('*', '\\*').replace('[', '\\[')
        tg_msg_id = msg.get("telegram_message_id")

        if msg["text"]:
            display_text = msg["text"].replace('_', '\\_').replace('*', '\\*').replace('[', '\\[')[:200]
            if len(msg["text"]) > 200:
                display_text += "..."
        elif msg["has_attachment"] and msg["file_name"]:
            if tg_msg_id:
                chat_id_clean = str(chat_id).replace('-100', '')
                link = f"https://t.me/c/{chat_id_clean}/{tg_msg_id}"
                display_text = f"[📎 {msg['file_name']}]({link})"
            else:
                display_text = f"📎 {msg['file_name']}"
        elif msg["has_attachment"]:
            if tg_msg_id:
                chat_id_clean = str(chat_id).replace('-100', '')
                link = f"https://t.me/c/{chat_id_clean}/{tg_msg_id}"
                display_text = f"[📎 вложение]({link})"
            else:
                display_text = "📎 вложение"
        else:
            display_text = "\\[пустое сообщение]"

        result += f"{sent_at} — {author_safe}:\n{display_text}\n\n"

    # Кнопка экспорта результатов поиска
    keyboard = []
    if is_admin(user_id) and ENABLE_EXPORT:
        keyboard.append([InlineKeyboardButton("📥 Экспорт результатов", callback_data=f"export_search_{chat_id}")])
    
    reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    
    await update.message.reply_text(result[:4000], parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup)


async def report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user or not update.effective_chat:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    if not is_admin(user_id):
        log_action(user_id, "report_denied", "Попытка отчёта без прав")
        await update.message.reply_text("⛔ У вас нет прав для выполнения этой команды.")
        return

    log_action(user_id, "report", "Запросил отчёт")
    chat_id = update.effective_chat.id
    stats = get_report(chat_id=chat_id)

    report_text = (
        "📊 *Отчёт по чату*\n\n"
        f"📝 Всего сообщений: *{stats['total_messages']}*\n"
        f"👥 Уникальных авторов: *{stats['unique_users']}*\n"
        f"📎 Сообщений с вложениями: *{stats['total_attachments']}*"
    )

    await update.message.reply_text(report_text, parse_mode=ParseMode.MARKDOWN)


async def notify(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    if not is_admin(user_id):
        await update.message.reply_text("⛔ У вас нет прав для выполнения этой команды.")
        return

    await update.message.reply_text(NOTIFICATION_TEXT)


async def cleanup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Очистка старых сообщений (только админ)
    if not update.message or not update.effective_user:
        return

    user_id = update.effective_user.id

    if not is_admin(user_id):
        await update.message.reply_text("⛔ У вас нет прав для выполнения этой команды.")
        return

    days = 30
    if context.args and context.args[0].isdigit():
        days = int(context.args[0])

    deleted_count = cleanup_old_messages(days)
    log_action(user_id, "cleanup", f"Удалено {deleted_count} сообщений старше {days} дней")
    
    await update.message.reply_text(
        f"🧹 *Очистка завершена*\n\n"
        f"Удалено сообщений: *{deleted_count}*\n"
        f"Старше: *{days}* дней",
        parse_mode=ParseMode.MARKDOWN
    )


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Экспорт сообщений в CSV (только админ)
    if not update.message or not update.effective_user or not update.effective_chat:
        return

    user_id = update.effective_user.id

    if not is_admin(user_id):
        await update.message.reply_text("⛔ У вас нет прав для выполнения этой команды.")
        return

    if not ENABLE_EXPORT:
        await update.message.reply_text("❌ Экспорт отключён в настройках.")
        return

    await update.message.reply_text("⏳ Генерация CSV файла... Пожалуйста, подождите.")

    chat_id = update.effective_chat.id
    csv_data = export_to_csv(chat_id=chat_id, limit=10000)
    
    await context.bot.send_document(
        chat_id=chat_id,
        document=io.BytesIO(csv_data.encode('utf-8-sig')),
        filename=f"chat_journal_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
        caption="📊 Экспорт журнала сообщений"
    )
    
    log_action(user_id, "export", f"Экспортированы сообщения чата {chat_id}")

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Общая статистика для всех пользователей
    if not update.message or not update.effective_user or not update.effective_chat:
        return

    user_id = update.effective_user.id

    if flood_control.is_flooding(user_id):
        if flood_control.should_warn(user_id):
            await update.message.reply_text("Слишком много запросов. Пожалуйста, подождите.")
        return

    chat_id = update.effective_chat.id
    total_messages = get_total_messages_count(chat_id)
    
    await update.message.reply_text(
        f"📈 *Статистика чата*\n\n"
        f"Всего сохранено сообщений: *{total_messages}*",
        parse_mode=ParseMode.MARKDOWN
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_chat or not update.effective_user:
        return

    message = update.message
    chat = update.effective_chat
    user = update.effective_user

    if flood_control.is_flooding(user.id):
        return

    if chat.id not in NOTIFICATION_SENT:
        try:
            await context.bot.send_message(chat_id=chat.id, text=NOTIFICATION_TEXT)
            NOTIFICATION_SENT.add(chat.id)
        except Exception as e:
            logger.warning(f"Не удалось отправить уведомление в чат {chat.id}: {e}")

    has_attachment = 0
    attachment_info = None
    telegram_message_id = message.message_id

    if message.photo:
        has_attachment = 1
        attachment_info = ("photo", "photo.jpg", message.photo[-1].file_id)
    elif message.document:
        has_attachment = 1
        attachment_info = ("document", message.document.file_name or "document", message.document.file_id)
    elif message.video:
        has_attachment = 1
        attachment_info = ("video", "video.mp4", message.video.file_id)
    elif message.audio:
        has_attachment = 1
        attachment_info = ("audio", message.audio.file_name or "audio", message.audio.file_id)
    elif message.voice:
        has_attachment = 1
        attachment_info = ("voice", "voice.ogg", message.voice.file_id)
    elif message.sticker:
        has_attachment = 1
        attachment_info = ("sticker", "sticker.webp", message.sticker.file_id)

    try:
        chat_name = chat.title or chat.username or f"Chat {chat.id}"
        save_chat(chat.id, chat_name)

        user_name = user.username or ""
        full_name = user.full_name or ""
        save_user(user.id, user_name, full_name)

        text = message.text or message.caption or ""
        sent_at = message.date.astimezone().strftime("%Y-%m-%d %H:%M:%S")

        message_id = save_message(
            chat_id=chat.id,
            user_id=user.id,
            text=text,
            sent_at=sent_at,
            telegram_message_id=telegram_message_id,
            has_attachment=has_attachment,
        )

        if has_attachment and attachment_info:
            save_attachment(
                message_id=message_id,
                file_type=attachment_info[0],
                file_name=attachment_info[1],
                file_id=attachment_info[2],
            )

            chat_id_clean = str(chat.id).replace('-100', '')
            original_message_link = f"https://t.me/c/{chat_id_clean}/{telegram_message_id}"

            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔗 Перейти к исходному сообщению", url=original_message_link)]
            ])

            file_type, file_name, file_id = attachment_info

            if file_type == "photo":
                await context.bot.send_photo(chat_id=chat.id, photo=file_id, caption="📸 Получено фото", reply_markup=keyboard)
            elif file_type == "document":
                await context.bot.send_document(chat_id=chat.id, document=file_id, caption="📄 Получен документ", reply_markup=keyboard)
            elif file_type == "video":
                await context.bot.send_video(chat_id=chat.id, video=file_id, caption="🎬 Получено видео", reply_markup=keyboard)
            elif file_type == "audio":
                await context.bot.send_audio(chat_id=chat.id, audio=file_id, caption="🎵 Получен аудио", reply_markup=keyboard)
            elif file_type == "voice":
                await context.bot.send_voice(chat_id=chat.id, voice=file_id, caption="🔊 Получено голосовое сообщение", reply_markup=keyboard)
            elif file_type == "sticker":
                await context.bot.send_sticker(chat_id=chat.id, sticker=file_id)

        logger.info(f"Сохранено сообщение #{message_id} от {user_name or user.id}")
    except Exception as e:
        logger.error(f"Ошибка при сохранении сообщения: {e}")

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Обработка callback-запросов от inline-кнопок
    query = update.callback_query
    if not query:
        return
    
    await query.answer()
    
    if not query.data:
        return
    
    # Проверяем, что сообщение существует
    if not query.message:
        return
    
    data_parts = query.data.split('_')
    action = data_parts[0]
    
    if action == 'recent':
        # Пагинация recent
        direction = data_parts[1]
        current_page = int(data_parts[2])
        new_page = current_page + 1 if direction == 'next' else current_page - 1
        
        # Получаем chat_id из сообщения
        if not query.message.chat:
            return
        chat_id = query.message.chat.id
        
        await query.edit_message_text("⏳ Загрузка...")
        
        offset = new_page * MESSAGES_PER_PAGE
        messages = get_recent_messages(chat_id=chat_id, limit=MESSAGES_PER_PAGE, offset=offset)
        total = get_total_messages_count(chat_id)
        
        if not messages:
            await query.edit_message_text("📭 Больше нет сообщений.")
            return
        
        result = f"📄 *Страница {new_page + 1}*\n\n"
        for msg in messages:
            sent_at = format_date(msg["sent_at"])
            author = msg["full_name"] or msg["username"] or "Неизвестный"
            author_safe = author.replace('_', '\\_').replace('*', '\\*').replace('[', '\\[')
            tg_msg_id = msg.get("telegram_message_id")
            
            if msg["text"]:
                display_text = msg["text"].replace('_', '\\_').replace('*', '\\*').replace('[', '\\[')[:200]
                if len(msg["text"]) > 200:
                    display_text += "..."
            elif msg["has_attachment"] and msg["file_name"]:
                if tg_msg_id:
                    chat_id_clean = str(chat_id).replace('-100', '')
                    link = f"https://t.me/c/{chat_id_clean}/{tg_msg_id}"
                    display_text = f"[📎 {msg['file_name']}]({link})"
                else:
                    display_text = f"📎 {msg['file_name']}"
            elif msg["has_attachment"]:
                if tg_msg_id:
                    chat_id_clean = str(chat_id).replace('-100', '')
                    link = f"https://t.me/c/{chat_id_clean}/{tg_msg_id}"
                    display_text = f"[📎 вложение]({link})"
                else:
                    display_text = "📎 вложение"
            else:
                display_text = "\\[пустое сообщение]"
            
            result += f"{sent_at} — {author_safe}:\n{display_text}\n\n"
        
        # Кнопки
        keyboard = []
        nav_buttons = []
        if new_page > 0:
            nav_buttons.append(InlineKeyboardButton("◀️ Назад", callback_data=f"recent_prev_{new_page}"))
        
        total_pages = (total + MESSAGES_PER_PAGE - 1) // MESSAGES_PER_PAGE
        if new_page + 1 < total_pages:
            nav_buttons.append(InlineKeyboardButton("Вперёд ▶️", callback_data=f"recent_next_{new_page}"))
        
        if nav_buttons:
            keyboard.append(nav_buttons)
        
        reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
        await query.edit_message_text(result[:4000], parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup)
    
    elif action == 'export' or action == 'export_search':
        # Экспорт CSV
        if len(data_parts) < 2:
            return
        
        # Проверяем, есть ли чат в сообщении
        if not query.message.chat:
            return
        chat_id = query.message.chat.id
        
        await query.edit_message_text("⏳ Генерация CSV файла...")
        
        csv_data = export_to_csv(chat_id=chat_id, limit=10000)
        await context.bot.send_document(
            chat_id=chat_id,
            document=io.BytesIO(csv_data.encode('utf-8-sig')),
            filename=f"chat_journal_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv",
            caption="📊 Экспорт журнала сообщений"
        )
        await query.edit_message_text("✅ Экспорт завершён! Файл отправлен выше.")

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error(f"Ошибка: {context.error}")
    if update and isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text="⚠️ Произошла внутренняя ошибка. Администратор уведомлён.",
            )
        except Exception as e:
            logger.error(f"Не удалось отправить сообщение об ошибке: {e}")

def main():
    # Инициализация БД
    init_db()
    logger.info("База данных инициализирована")
    
    # Автоматическая очистка при запуске
    if AUTO_CLEANUP_ON_START:
        deleted = cleanup_old_messages()
        if deleted > 0:
            logger.info(f"Автоматически удалено {deleted} старых сообщений")
    
    # Создание приложения
    application = Application.builder().token(BOT_TOKEN).build()

    # Обработчики команд
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("status", status))
    application.add_handler(CommandHandler("recent", recent))
    application.add_handler(CommandHandler("search", search))
    application.add_handler(CommandHandler("report", report))
    application.add_handler(CommandHandler("notify", notify))
    application.add_handler(CommandHandler("cleanup", cleanup))
    application.add_handler(CommandHandler("export", export_cmd))
    application.add_handler(CommandHandler("stats", stats))

    # Обработчик сообщений
    application.add_handler(
        MessageHandler(
            filters.TEXT | filters.PHOTO | filters.Document.ALL |
            filters.VIDEO | filters.AUDIO | filters.VOICE |
            filters.Sticker.ALL,
            handle_message,
        )
    )
    
    # Обработчик callback-запросов
    application.add_handler(CallbackQueryHandler(callback_handler))

    # Обработчик ошибок
    application.add_error_handler(error_handler)

    logger.info("🚀 Бот запущен. Ожидание сообщений...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()