import sqlite3
from config import DB_NAME, CLEANUP_DAYS
from datetime import datetime, timedelta


def get_connection():
    # Создает подключение к БД с включенной поддержкой внешних ключей
    conn = sqlite3.connect(DB_NAME)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    return conn


def escape_like(s: str) -> str:
    # Экранирует специальные символы SQLite LIKE
    if not isinstance(s, str):
        s = str(s)
    return s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def init_db():
    # Создает таблицы, если их нет
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS chats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id BIGINT UNIQUE NOT NULL,
            chat_name TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT UNIQUE NOT NULL,
            username TEXT,
            full_name TEXT,
            is_admin BOOLEAN DEFAULT 0
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_message_id INTEGER,
            chat_id BIGINT NOT NULL,
            user_id BIGINT NOT NULL,
            text TEXT,
            sent_at DATETIME NOT NULL,
            has_attachment BOOLEAN DEFAULT 0,
            FOREIGN KEY (chat_id) REFERENCES chats(chat_id),
            FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL,
            file_type TEXT,
            file_name TEXT,
            file_id TEXT,
            FOREIGN KEY (message_id) REFERENCES messages(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS action_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id BIGINT,
            action TEXT,
            details TEXT,
            performed_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Миграция: добавляем telegram_message_id если столбца нет
    existing_columns = [row[1] for row in cursor.execute("PRAGMA table_info(messages)").fetchall()]
    if "telegram_message_id" not in existing_columns:
        cursor.execute("ALTER TABLE messages ADD COLUMN telegram_message_id INTEGER")

    conn.commit()
    conn.close()


def save_chat(chat_id, chat_name):
    # Сохраняет информацию о чате
    safe_chat_name = str(chat_name)[:255] if chat_name else None
    conn = get_connection()
    conn.execute(
        '''
        INSERT INTO chats (chat_id, chat_name) 
        VALUES (?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET
            chat_name = excluded.chat_name
        ''',
        (chat_id, safe_chat_name)
    )
    conn.commit()
    conn.close()


def save_user(user_id, username, full_name):
    # Сохраняет информацию о пользователе
    safe_username = str(username)[:100] if username else None
    safe_full_name = str(full_name)[:255] if full_name else None
    conn = get_connection()
    conn.execute(
        '''
        INSERT INTO users (user_id, username, full_name) 
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username = excluded.username,
            full_name = excluded.full_name
        ''',
        (user_id, safe_username, safe_full_name)
    )
    conn.commit()
    conn.close()


def save_message(chat_id, user_id, text, sent_at, telegram_message_id, has_attachment=0):
    # Сохраняет сообщение и возвращает его id
    safe_text = str(text)[:4096] if text else ""
    safe_sent_at = str(sent_at)[:30] if sent_at else ""
    conn = get_connection()
    cursor = conn.execute(
        '''
        INSERT INTO messages (chat_id, user_id, text, sent_at, telegram_message_id, has_attachment) 
        VALUES (?, ?, ?, ?, ?, ?)
        ''',
        (chat_id, user_id, safe_text, safe_sent_at, telegram_message_id, has_attachment)
    )
    message_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return message_id


def save_attachment(message_id, file_type, file_name, file_id):
    # Сохраняет информацию о вложении
    safe_file_type = str(file_type)[:100] if file_type else None
    safe_file_name = str(file_name)[:255] if file_name else None
    safe_file_id = str(file_id)[:255] if file_id else None
    conn = get_connection()
    conn.execute(
        'INSERT INTO attachments (message_id, file_type, file_name, file_id) VALUES (?, ?, ?, ?)',
        (message_id, safe_file_type, safe_file_name, safe_file_id)
    )
    conn.commit()
    conn.close()


def log_action(user_id, action, details=""):
    # Логирует действие пользователя
    safe_action = str(action)[:100] if action else ""
    safe_details = str(details)[:1000] if details else ""
    conn = get_connection()
    conn.execute(
        'INSERT INTO action_log (user_id, action, details) VALUES (?, ?, ?)',
        (user_id, safe_action, safe_details)
    )
    conn.commit()
    conn.close()


def search_messages(author=None, date=None, keyword=None, chat_id=None, limit=10, offset=0):
    # Поиск сообщений по автору, дате, ключевым словам и названиям вложений
    # Поддерживает пагинацию
    conn = get_connection()
    query = '''
        SELECT m.id, m.text, m.sent_at, m.has_attachment, m.telegram_message_id, 
               u.full_name, u.username, a.file_name, a.file_type, a.file_id
        FROM messages m
        JOIN users u ON m.user_id = u.user_id
        LEFT JOIN attachments a ON m.id = a.message_id
        WHERE 1=1
    '''
    params = []

    if author:
        query += ' AND (u.full_name LIKE ? ESCAPE "\\" OR u.username LIKE ? ESCAPE "\\")'
        escaped_author = f'%{escape_like(author)}%'
        params.append(escaped_author)
        params.append(escaped_author)

    if date:
        safe_date = str(date)[:10]
        if len(safe_date.split('.')) == 2:
            query += ' AND strftime("%d.%m", m.sent_at) = ?'
            params.append(safe_date)
        else:
            query += ' AND strftime("%d.%m.%Y", m.sent_at) = ?'
            params.append(safe_date)

    if keyword:
        query += ' AND (m.text LIKE ? ESCAPE "\\" OR a.file_name LIKE ? ESCAPE "\\")'
        escaped_keyword = f'%{escape_like(keyword)}%'
        params.append(escaped_keyword)
        params.append(escaped_keyword)

    if chat_id is not None:
        query += ' AND m.chat_id = ?'
        params.append(chat_id)

    query += ' ORDER BY m.sent_at DESC LIMIT ? OFFSET ?'
    params.append(limit)
    params.append(offset)

    cursor = conn.execute(query, params)
    results = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return results


def get_recent_messages(chat_id=None, limit=10, offset=0):
    # Возвращает последние сохраненные сообщения с пагинацией
    conn = get_connection()
    query = '''
        SELECT m.id, m.text, m.sent_at, m.has_attachment, m.telegram_message_id, 
               u.full_name, u.username, a.file_name
        FROM messages m
        JOIN users u ON m.user_id = u.user_id
        LEFT JOIN attachments a ON m.id = a.message_id
    '''
    params = []

    if chat_id is not None:
        query += ' WHERE m.chat_id = ?'
        params.append(chat_id)

    query += ' ORDER BY m.sent_at DESC LIMIT ? OFFSET ?'
    params.append(limit)
    params.append(offset)

    cursor = conn.execute(query, params)
    results = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return results


def get_total_messages_count(chat_id=None):
    # Возвращает общее количество сообщений для пагинации
    conn = get_connection()
    if chat_id is not None:
        cursor = conn.execute('SELECT COUNT(*) as count FROM messages WHERE chat_id = ?', (chat_id,))
    else:
        cursor = conn.execute('SELECT COUNT(*) as count FROM messages')
    count = cursor.fetchone()['count']
    conn.close()
    return count


def get_report(chat_id=None, start_date=None, end_date=None):
    # Формирует отчёт за период
    conn = get_connection()
    query = '''
        SELECT COUNT(*) as total_messages,
               COUNT(DISTINCT u.user_id) as unique_users,
               SUM(CASE WHEN m.has_attachment = 1 THEN 1 ELSE 0 END) as total_attachments
        FROM messages m
        JOIN users u ON m.user_id = u.user_id
        WHERE 1=1
    '''
    params = []

    if chat_id is not None:
        query += ' AND m.chat_id = ?'
        params.append(chat_id)

    if start_date:
        query += ' AND m.sent_at >= ?'
        params.append(start_date)

    if end_date:
        query += ' AND m.sent_at <= ?'
        params.append(end_date)

    cursor = conn.execute(query, params)
    result = dict(cursor.fetchone())
    conn.close()
    return result


def get_attachment_by_name(file_name: str, chat_id=None):
    # Возвращает информацию о последнем вложении с заданным именем
    conn = get_connection()
    query = '''
        SELECT a.file_id, a.file_type
        FROM attachments a
        JOIN messages m ON a.message_id = m.id
        WHERE a.file_name = ?
    '''
    params = [file_name]
    if chat_id is not None:
        query += ' AND m.chat_id = ?'
        params.append(chat_id)
    query += ' ORDER BY m.sent_at DESC LIMIT 1'
    cursor = conn.execute(query, params)
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None


def cleanup_old_messages(days=CLEANUP_DAYS):
    # Удаляет сообщения старше указанного количества дней
    cutoff_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conn = get_connection()
    
    # Сначала удаляем attachments связанные с удаляемыми сообщениями
    conn.execute('''
        DELETE FROM attachments 
        WHERE message_id IN (
            SELECT id FROM messages WHERE sent_at < ?
        )
    ''', (cutoff_date,))
    
    # Затем удаляем сами сообщения
    cursor = conn.execute('DELETE FROM messages WHERE sent_at < ?', (cutoff_date,))
    deleted_count = cursor.rowcount
    
    conn.commit()
    conn.close()
    return deleted_count


def export_to_csv(chat_id=None, limit=10000):
    # Экспортирует сообщения в CSV формат
    import csv
    import io
    
    conn = get_connection()
    query = '''
        SELECT m.sent_at, u.full_name, u.username, m.text, a.file_name, a.file_type
        FROM messages m
        JOIN users u ON m.user_id = u.user_id
        LEFT JOIN attachments a ON m.id = a.message_id
        WHERE 1=1
    '''
    params = []
    
    if chat_id is not None:
        query += ' AND m.chat_id = ?'
        params.append(chat_id)
    
    query += ' ORDER BY m.sent_at DESC LIMIT ?'
    params.append(limit)
    
    cursor = conn.execute(query, params)
    rows = cursor.fetchall()
    conn.close()
    
    # Создаём CSV в памяти
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(['Дата', 'Автор', 'Username', 'Текст', 'Имя файла', 'Тип файла'])
    
    for row in rows:
        writer.writerow([
            row['sent_at'],
            row['full_name'] or '',
            row['username'] or '',
            row['text'] or '',
            row['file_name'] or '',
            row['file_type'] or ''
        ])
    
    return output.getvalue()