import os
from dotenv import load_dotenv

# Загрузка переменных окружения из файла .env
load_dotenv()

# Токен бота
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError(
        "Критическая ошибка: Переменная окружения BOT_TOKEN не задана!\n"
        "Пожалуйста, создайте файл .env на основе .env.example и укажите токен вашего Telegram-бота."
    )

# Список Telegram ID администраторов
admin_ids_raw = os.getenv("ADMIN_IDS", "")
ADMIN_IDS = [
    int(x.strip()) 
    for x in admin_ids_raw.split(",") 
    if x.strip().isdigit()
]

# Название базы данных
DB_NAME = os.getenv("DB_NAME", "journal.db")

# Сообщение-уведомление о журналировании
NOTIFICATION_TEXT = (
    "Внимание! В этом чате ведется журналирование сообщений. "
    "Сообщения сохраняются в целях учёта рабочей переписки."
)

# Настройки для очистки
try:
    CLEANUP_DAYS = int(os.getenv("CLEANUP_DAYS", "30"))
except ValueError:
    CLEANUP_DAYS = 30

# Количество сообщений на страницу в /recent и /search
try:
    MESSAGES_PER_PAGE = int(os.getenv("MESSAGES_PER_PAGE", "10"))
except ValueError:
    MESSAGES_PER_PAGE = 10

# Включить экспорт в CSV
ENABLE_EXPORT = os.getenv("ENABLE_EXPORT", "True").lower() in ("true", "1", "yes")

# Включить автоматическую очистку при запуске
AUTO_CLEANUP_ON_START = os.getenv("AUTO_CLEANUP_ON_START", "True").lower() in ("true", "1", "yes")