import os
import sqlite3
from typing import Any
from datetime import datetime

def _parse_date_key(mail: dict[str, Any]) -> tuple[datetime, int]:
    """Превращает дату письма 'ДД.ММ.ГГГГ ЧЧ:ММ' в ключ для сортировки от новых к старым."""
    date_str = mail.get("date", "")
    try:
        dt = datetime.strptime(date_str.strip(), "%d.%m.%Y %H:%M")
    except ValueError:
        dt = datetime.min
    return (dt, mail.get("id", 0))


class Database:

    def __init__(self, db_path: str = "data/mail.db"):
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_path = db_path
        self._init_tables()
        self._seed_initial_data()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row  # Чтобы обращаться к полям как к словарю
        return conn

    def _init_tables(self):
        with self._get_conn() as conn:
            # 1. Таблица настроек аккаунта
            conn.execute("""
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    email TEXT,
                    password TEXT,
                    imap_server TEXT,
                    smtp_server TEXT
                )
            """)

            try:
                conn.execute("ALTER TABLE settings ADD COLUMN user_name TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

            try:
                conn.execute("ALTER TABLE settings ADD COLUMN theme TEXT DEFAULT 'minimal'")
            except sqlite3.OperationalError:
                pass


            # 2. Таблица папок (системные + пользовательские)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS folders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    is_system INTEGER DEFAULT 0
                )
            """)

            # 3. Таблица писем
            conn.execute("""
                CREATE TABLE IF NOT EXISTS emails (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    uid TEXT UNIQUE,
                    folder TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    recipient TEXT,
                    subject TEXT,
                    date TEXT,
                    body TEXT,
                    attachment_path TEXT,
                    is_read INTEGER DEFAULT 0
                )
            """)

            # 4. Таблица правил автосортировки
            conn.execute("""
                CREATE TABLE IF NOT EXISTS rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    field TEXT NOT NULL,       -- 'sender' или 'subject'
                    keyword TEXT NOT NULL,     -- например, 'university.by'
                    target_folder TEXT NOT NULL
                )
            """)

    def _seed_initial_data(self):
        """Заполняет базовые папки и тестовые письма при самом первом запуске."""
        with self._get_conn() as conn:
            system_folders = [
                ("Входящие", 1),
                ("Отправленные", 1),
                ("Черновики", 1),
                ("Корзина", 1),
                ("Учёба", 0),
            ]
            for name, is_sys in system_folders:
                conn.execute(
                    "INSERT OR IGNORE INTO folders (name, is_system) VALUES (?, ?)",
                    (name, is_sys),
                )

    # --- МЕТОДЫ ДЛЯ РАБОТЫ С НАСТРОЙКАМИ ---

    def save_settings(
            self, email: str, password: str, imap: str, smtp: str, user_name: str = "", theme: str = "minimal"
    ):
        with self._get_conn() as conn:
            conn.execute(
                """
                INSERT INTO settings (id, email, password, imap_server, smtp_server, user_name, theme)
                VALUES (1, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    email=excluded.email,
                    password=excluded.password,
                    imap_server=excluded.imap_server,
                    smtp_server=excluded.smtp_server,
                    user_name=excluded.user_name,
                    theme=excluded.theme
                """,
                (email, password, imap, smtp, user_name, theme),
            )

    def get_settings(self) -> dict[str, Any] | None:
        with self._get_conn() as conn:
            row = conn.execute("SELECT * FROM settings WHERE id = 1").fetchone()
            return dict(row) if row else None

    # --- МЕТОДЫ ДЛЯ ПАПОК И ПРАВИЛ СОРТИРОВКИ ---

    def get_folders(self) -> list[str]:
        with self._get_conn() as conn:
            rows = conn.execute("SELECT name FROM folders ORDER BY id").fetchall()
            return [r["name"] for r in rows]

    def add_folder(self, name: str):
        with self._get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO folders (name, is_system) VALUES (?, 0)",
                (name,),
            )

    def apply_sorting_rules(self, sender: str, subject: str, default_folder: str) -> str:
        """Проверяет правила и возвращает папку, куда нужно положить письмо."""
        with self._get_conn() as conn:
            rules = conn.execute("SELECT * FROM rules").fetchall()
            for rule in rules:
                target_val = sender if rule["field"] == "sender" else subject
                if rule["keyword"].lower() in (target_val or "").lower():
                    return rule["target_folder"]
        return default_folder

    # --- МЕТОДЫ ДЛЯ ПИСЕМ И ОБЫЧНОГО ПОИСКА ---

    def save_email(self, email_data: dict[str, Any]) -> int | None:
        """Сохраняет письмо в SQLite с учетом правил сортировки. Возвращает ID."""
        folder = self.apply_sorting_rules(
            email_data.get("sender", ""),
            email_data.get("subject", ""),
            email_data.get("folder", "Входящие"),
        )
        with self._get_conn() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO emails
                (uid, folder, sender, recipient, subject, date, body, attachment_path)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    email_data.get("uid"),
                    folder,
                    email_data.get("sender"),
                    email_data.get("recipient", ""),
                    email_data.get("subject", "(Без темы)"),
                    email_data.get("date", ""),
                    email_data.get("body", ""),
                    email_data.get("attachment_path", ""),
                ),
            )
            return cursor.lastrowid if cursor.rowcount > 0 else None

    def get_emails_by_folder(self, folder: str) -> list[dict[str, Any]]:
        with self._get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM emails WHERE folder = ?",
                (folder,),
            ).fetchall()
            emails = [dict(r) for r in rows]
            emails.sort(key=_parse_date_key, reverse=True)
            return emails

    def search_emails_text(self, query: str) -> list[dict[str, Any]]:
        """Обычный поиск по тексту, теме или отправителю через SQL LIKE."""
        pattern = f"%{query}%"
        with self._get_conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM emails
                WHERE subject LIKE ? OR body LIKE ? OR sender LIKE ?
                ORDER BY id DESC
                """,
                (pattern, pattern, pattern),
            ).fetchall()
            emails = [dict(r) for r in rows]
            emails.sort(key=_parse_date_key, reverse=True)
            return emails

    def get_emails_by_ids(self, email_ids: list[int]) -> list[dict[str, Any]]:
        """Достает письма по списку ID (нужно для выдачи из векторной БД)."""
        if not email_ids:
            return []
        placeholders = ",".join("?" for _ in email_ids)
        with self._get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM emails WHERE id IN ({placeholders})",
                email_ids,
            ).fetchall()
            # Сохраняем порядок релевантности от векторной БД
            by_id = {r["id"]: dict(r) for r in rows}
            return [by_id[eid] for eid in email_ids if eid in by_id]

    def delete_or_trash_email(self, email_id: int, current_folder: str):
        """Перемещает письмо в Корзину, а если оно уже там — удаляет навсегда."""
        with self._get_conn() as conn:
            if current_folder == "Корзина":
                conn.execute("DELETE FROM emails WHERE id = ?", (email_id,))
            else:
                conn.execute(
                    "UPDATE emails SET folder = 'Корзина' WHERE id = ?",
                    (email_id,),
                )

    def get_all_emails(self) -> list[dict[str, Any]]:
        """Возвращает все письма из базы (для индексации в ChromaDB)."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT * FROM emails").fetchall()
            return [dict(r) for r in rows]

    def get_rules(self) -> list[dict[str, Any]]:
        """Возвращает список всех правил автосортировки."""
        with self._get_conn() as conn:
            rows = conn.execute("SELECT * FROM rules ORDER BY id DESC").fetchall()
            return [dict(r) for r in rows]

    def add_rule(self, keyword: str, target_folder: str, field: str = "any"):
        """Добавляет новое правило автосортировки и при необходимости создаёт папку."""
        with self._get_conn() as conn:
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO folders (name, is_system) VALUES (?, 0)",
                    (target_folder,),
                )
            except Exception:
                conn.execute(
                    "INSERT OR IGNORE INTO folders (name) VALUES (?)",
                    (target_folder,),
                )
            conn.execute(
                "INSERT INTO rules (field, keyword, target_folder) VALUES (?, ?, ?)",
                (field, keyword.strip().lower(), target_folder.strip()),
            )

    def delete_rule(self, rule_id: int):
        """Удаляет правило по ID."""
        with self._get_conn() as conn:
            conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))

    def apply_rules_to_existing(self) -> int:
        """Применяет все правила ко всем письмам в папке 'Входящие'."""
        rules = self.get_rules()
        if not rules:
            return 0
        moved = 0
        with self._get_conn() as conn:
            rows = conn.execute("SELECT * FROM emails WHERE folder = 'Входящие'").fetchall()
            for row in rows:
                mail = dict(row)
                haystack = f"{mail['sender']} {mail['subject']} {mail['body']}".lower()
                for rule in rules:
                    if rule["keyword"].lower() in haystack:
                        conn.execute(
                            "UPDATE emails SET folder = ? WHERE id = ?",
                            (rule["target_folder"], mail["id"]),
                        )
                        moved += 1
                        break
        return moved

    def move_email_to_folder(self, email_id: int, target_folder: str):
        """Перемещает письмо в указанную папку."""
        with self._get_conn() as conn:
            conn.execute(
                "UPDATE emails SET folder = ? WHERE id = ?",
                (target_folder, email_id),
            )