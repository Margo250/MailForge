import sys
import html
import os
os.environ["OMP_NUM_THREADS"] = "1"
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QListWidget, QListWidgetItem, QLabel, QPushButton,
    QLineEdit, QSplitter, QMessageBox, QFrame, QSizePolicy, QCheckBox
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QUrl
from PyQt6.QtGui import QFont, QDesktopServices, QTextDocument
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView

from database import Database
from mail_service import MailService
from dialogs import ComposeDialog, SettingsDialog, RulesDialog
from ai_service import AIService


def html_to_plain_text(html_or_text: str) -> str:
    """Превращает HTML-письмо в чистый читаемый текст без тегов и символов картинок."""
    lower = html_or_text.lower()
    if any(tag in lower for tag in ("<html", "<div", "<body")):
        doc = QTextDocument()
        doc.setHtml(html_or_text)
        # Убираем символ-заполнитель картинок (\ufffc) и лишние пробелы
        text = doc.toPlainText().replace("\ufffc", "")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return "\n".join(lines)
    return html_or_text

class SummarizeThread(QThread):
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, ai_service: AIService, email_data: dict):
        super().__init__()
        self.ai_service = ai_service
        self.email_data = email_data

    def run(self):
        try:
            summary = self.ai_service.summarize_email(self.email_data)
            self.finished.emit(summary)
        except Exception as e:
            self.error.emit(str(e))

class ExternalLinkPage(QWebEnginePage):
    """Открывает все ссылки из писем во внешнем браузере по умолчанию."""
    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        if nav_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked:
            QDesktopServices.openUrl(url)
            return False
        return super().acceptNavigationRequest(url, nav_type, is_main_frame)


class SyncEmailsThread(QThread):
    """Фоновый поток для поэтапного скачивания всех писем пачками."""
    batch_loaded = pyqtSignal(int)  # срабатывает после каждых 25 писем
    finished = pyqtSignal(int)      # срабатывает, когда скачаны все письма
    error = pyqtSignal(str)

    def __init__(self, mail_service: MailService, batch_size: int = 25):
        super().__init__()
        self.mail_service = mail_service
        self.batch_size = batch_size

    def run(self):
        total_new = 0
        try:
            for count in self.mail_service.fetch_emails_in_batches(batch_size=self.batch_size):
                total_new += count
                self.batch_loaded.emit(total_new)
            self.finished.emit(total_new)
        except Exception as e:
            self.error.emit(str(e))


class IndexEmailsThread(QThread):
    """Фоновая индексация неиндексированных писем в ChromaDB при старте."""
    finished = pyqtSignal(int)

    def __init__(self, db: Database, ai_service: AIService):
        super().__init__()
        self.db = db
        self.ai_service = ai_service

    def run(self):
        # Узнаём, какие ID уже есть в векторной базе, чтобы не гонять их по второму кругу
        existing = self.ai_service.collection.get(include=[])
        indexed_ids = set(existing.get("ids", []))

        added = 0
        for mail in self.db.get_all_emails():
            if str(mail["id"]) not in indexed_ids:
                try:
                    self.ai_service.index_email(
                        mail["id"], mail["sender"], mail["subject"], mail["body"]
                    )
                    added += 1
                except Exception:
                    pass
        self.finished.emit(added)

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AI Почтовый Клиент")
        self.resize(1250, 780)

        self.db = Database()
        self.ai_service = AIService()
        self.mail_service = MailService(self.db, self.ai_service)
        self.current_folder = "Входящие"
        self.selected_email = None

        self.init_ui()
        self.apply_styles()
        self.load_folders()
        self.load_emails_from_db(self.current_folder)

        # Запускаем фоновую индексацию новых писем, не блокируя открытие окна
        self.index_thread = IndexEmailsThread(self.db, self.ai_service)
        self.index_thread.finished.connect(
            lambda count: self.status_label.setText(f"ИИ проиндексировал писем: {count}") if count > 0 else None
        )
        self.index_thread.start()

        settings = self.db.get_settings()
        if not settings or not settings.get("email"):
            QMessageBox.information(
                self, "Добро пожаловать",
                "Укажите данные вашего почтового ящика в настройках (пока показаны демо-письма)."
            )

    def init_ui(self):
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

                # ================= 1. ЛЕВАЯ ПАНЕЛЬ =================
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(220)
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(12, 16, 12, 16)
        sidebar_layout.setSpacing(8)

        self.btn_compose = QPushButton("✏ Написать")
        self.btn_compose.setObjectName("PrimaryBtn")
        self.btn_compose.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_compose.clicked.connect(self.open_compose_dialog)
        sidebar_layout.addWidget(self.btn_compose)

        self.btn_sync = QPushButton("🔄 Проверить почту")
        self.btn_sync.setObjectName("SecondaryBtn")
        self.btn_sync.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sync.clicked.connect(self.sync_emails)
        sidebar_layout.addWidget(self.btn_sync)

        sidebar_layout.addSpacing(12)

        self.folder_list = QListWidget()
        self.folder_list.setObjectName("FolderList")
        self.folder_list.itemClicked.connect(self.on_folder_clicked)
        sidebar_layout.addWidget(self.folder_list, stretch=1)

        self.btn_rules = QPushButton("📂 Правила сортировки")
        self.btn_rules.setObjectName("SecondaryBtn")
        self.btn_rules.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rules.clicked.connect(self.open_rules_dialog)
        sidebar_layout.addWidget(self.btn_rules)

        self.btn_settings = QPushButton("⚙ Настройки")
        self.btn_settings.setObjectName("SecondaryBtn")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self.open_settings)
        sidebar_layout.addWidget(self.btn_settings)

        # ================= 2. ЦЕНТРАЛЬНАЯ ПАНЕЛЬ =================
        middle_panel = QFrame()
        middle_panel.setObjectName("MiddlePanel")
        middle_layout = QVBoxLayout(middle_panel)
        middle_layout.setContentsMargins(10, 12, 10, 10)
        middle_layout.setSpacing(8)

        search_layout = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("🔍 Поиск по письмам...")
        self.search_input.returnPressed.connect(self.search_emails)
        search_layout.addWidget(self.search_input)

        self.btn_search = QPushButton("Найти")
        self.btn_search.setObjectName("SecondaryBtn")
        self.btn_search.clicked.connect(self.search_emails)
        search_layout.addWidget(self.btn_search)
        middle_layout.addLayout(search_layout)

        self.chk_ai_search = QCheckBox("🧠 По смыслу")
        self.chk_ai_search.setChecked(True)
        search_layout.addWidget(self.chk_ai_search)


        self.status_label = QLabel("Готово")
        self.status_label.setStyleSheet("color: #666; font-size: 12px;")
        middle_layout.addWidget(self.status_label)

        self.email_list = QListWidget()
        self.email_list.setObjectName("EmailList")
        self.email_list.setWordWrap(True)
        self.email_list.itemClicked.connect(self.on_email_selected)
        middle_layout.addWidget(self.email_list)

        # ================= 3. ПРАВАЯ ПАНЕЛЬ =================
        right_panel = QFrame()
        right_panel.setObjectName("RightPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(16, 16, 16, 16)
        right_layout.setSpacing(10)

        action_bar = QHBoxLayout()
        self.btn_reply = QPushButton("↩ Ответить")
        self.btn_reply.setObjectName("SecondaryBtn")
        self.btn_reply.clicked.connect(self.open_reply_dialog)

        self.btn_ai_reply = QPushButton("✨ ИИ-ответ")
        self.btn_ai_reply.setObjectName("PrimaryBtn")
        self.btn_ai_reply.clicked.connect(lambda: self.open_reply_dialog(auto_ai=True))

        self.btn_forward = QPushButton("↪ Переслать")
        self.btn_forward.setObjectName("SecondaryBtn")
        self.btn_forward.clicked.connect(self.open_forward_dialog)

        action_bar.addWidget(self.btn_reply)
        action_bar.addWidget(self.btn_ai_reply)
        action_bar.addWidget(self.btn_forward)
        action_bar.addStretch()
        right_layout.addLayout(action_bar)

        self.btn_summarize = QPushButton("📝 Суть письма")
        self.btn_summarize.setObjectName("SecondaryBtn")
        self.btn_summarize.clicked.connect(self.summarize_current_email)
        action_bar.addWidget(self.btn_summarize)

        self.btn_edit_draft = QPushButton("✏ Редактировать черновик")
        self.btn_edit_draft.setObjectName("PrimaryBtn")
        self.btn_edit_draft.hide()
        self.btn_edit_draft.clicked.connect(self.open_edit_draft_dialog)
        action_bar.addWidget(self.btn_edit_draft)

        self.btn_delete = QPushButton("🗑 Удалить")
        self.btn_delete.setStyleSheet(
            "QPushButton { background-color: #FCE8E6; color: #C5221F; border: 1px solid #F6AEA9; "
            "padding: 7px 12px; border-radius: 6px; }"
            "QPushButton:hover { background-color: #FAD2CF; }"
        )
        self.btn_delete.clicked.connect(self.delete_current_email)
        action_bar.addWidget(self.btn_delete)

        self.lbl_subject = QLabel("Выберите письмо для просмотра")
        self.lbl_subject.setFont(QFont("Segoe UI", 14, QFont.Weight.Bold))
        self.lbl_subject.setWordWrap(True)
        self.lbl_subject.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        right_layout.addWidget(self.lbl_subject)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setStyleSheet("color: #555; font-size: 12px;")
        self.lbl_meta.setWordWrap(True)
        self.lbl_meta.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        right_layout.addWidget(self.lbl_meta)

        self.btn_attachment = QPushButton("")
        self.btn_attachment.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_attachment.setStyleSheet(
            "QPushButton { color: #1A73E8; background-color: #E8F0FE; border: 1px solid #D2E3FC; "
            "border-radius: 5px; padding: 5px 10px; text-align: left; font-size: 12px; }"
            "QPushButton:hover { background-color: #D2E3FC; }"
        )
        self.btn_attachment.hide()
        self.btn_attachment.clicked.connect(self.open_attachment)
        right_layout.addWidget(self.btn_attachment)

        self.email_viewer = QWebEngineView()
        self.email_viewer.setPage(ExternalLinkPage(self.email_viewer))
        right_layout.addWidget(self.email_viewer, stretch=1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(middle_panel)
        splitter.addWidget(right_panel)
        splitter.setSizes([380, 650])

        main_layout.addWidget(sidebar)
        main_layout.addWidget(splitter)

    def open_attachment(self):
        if not self.selected_email:
            return
        att_str = self.selected_email.get("attachment_path", "")
        if not att_str:
            return

        # Открываем все прикреплённые файлы стандартными средствами ОС
        for path in att_str.split(";"):
            path = path.strip()
            if path and os.path.exists(path):
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.abspath(path)))
            else:
                QMessageBox.warning(self, "Файл не найден", f"Не удалось найти файл:\n{path}")

    def apply_styles(self):
        settings = self.db.get_settings() or {}
        theme = settings.get("theme") or "minimal"

        themes = {
            "pickme": """
                QMainWindow, QDialog { background-color: #FFF5F7; font-family: 'Segoe UI', sans-serif; color: #4A1525; }
                #Sidebar {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FCE7F3, stop:1 #FBCFE8);
                    border-right: 1px solid #F9A8D4;
                }
                #FolderList { background: transparent; border: none; color: #831843; font-size: 14px; font-weight: 500; }
                #FolderList::item { padding: 10px 14px; border-radius: 12px; margin-bottom: 4px; }
                #FolderList::item:selected { background-color: #FFFFFF; color: #DB2777; font-weight: bold; border: 1px solid #F472B6; }
                #FolderList::item:hover:!selected { background-color: rgba(255, 255, 255, 0.55); }
                #MiddlePanel { background-color: #FFF9FA; border-right: 1px solid #FBCFE8; }
                #RightPanel { background-color: #FFFFFF; }
                #EmailList { background-color: #FFFFFF; border: 1px solid #FBCFE8; border-radius: 14px; padding: 4px; font-size: 13px; color: #4A1525; }
                #EmailList::item { padding: 12px; border-bottom: 1px solid #FCE7F3; border-radius: 10px; margin-bottom: 2px; }
                #EmailList::item:selected { background-color: #FDF2F8; color: #BE185D; border: 1px solid #F9A8D4; }
                #EmailList::item:hover:!selected { background-color: #FFF5F7; }
                QPushButton#PrimaryBtn { background-color: #EC4899; color: #FFFFFF; border: none; padding: 9px 14px; border-radius: 12px; font-weight: bold; }
                QPushButton#PrimaryBtn:hover { background-color: #DB2777; }
                QPushButton#SecondaryBtn, QDialog QPushButton { background-color: #FFFFFF; color: #9D174D; border: 1px solid #F9A8D4; padding: 8px 12px; border-radius: 12px; }
                QPushButton#SecondaryBtn:hover, QDialog QPushButton:hover { background-color: #FDF2F8; }
                QLineEdit, QComboBox, QTextEdit { background-color: #FFFFFF; color: #4A1525; padding: 8px 12px; border: 1px solid #F9A8D4; border-radius: 12px; }
                QLineEdit:focus, QTextEdit:focus { border: 2px solid #EC4899; }
                QCheckBox { color: #9D174D; font-weight: 500; }
                QScrollBar:vertical { border: none; background: #FFF5F7; width: 8px; }
                QScrollBar::handle:vertical { background: #F9A8D4; border-radius: 4px; }
            """,
            "minimal": """
                QMainWindow, QDialog { background-color: #F8FAFC; font-family: 'Segoe UI', sans-serif; color: #0F172A; }
                #Sidebar { background-color: #F1F5F9; border-right: 1px solid #E2E8F0; }
                #FolderList { background: transparent; border: none; color: #334155; font-size: 14px; }
                #FolderList::item { padding: 10px 12px; border-radius: 8px; margin-bottom: 3px; }
                #FolderList::item:selected { background-color: #E0E7FF; color: #4338CA; font-weight: bold; }
                #FolderList::item:hover:!selected { background-color: #E2E8F0; }
                #MiddlePanel { background-color: #F8FAFC; border-right: 1px solid #E2E8F0; }
                #RightPanel { background-color: #FFFFFF; }
                #EmailList { background: transparent; border: none; font-size: 13px; color: #0F172A; }
                #EmailList::item { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; padding: 12px; margin-bottom: 6px; }
                #EmailList::item:selected { background-color: #EEF2FF; border: 1px solid #6366F1; color: #1E1B4B; }
                #EmailList::item:hover:!selected { border-color: #CBD5E1; }
                QPushButton#PrimaryBtn { background-color: #4F46E5; color: #FFFFFF; border: none; padding: 9px 14px; border-radius: 8px; font-weight: bold; }
                QPushButton#PrimaryBtn:hover { background-color: #4338CA; }
                QPushButton#SecondaryBtn, QDialog QPushButton { background-color: #FFFFFF; color: #334155; border: 1px solid #CBD5E1; padding: 8px 12px; border-radius: 8px; }
                QPushButton#SecondaryBtn:hover, QDialog QPushButton:hover { background-color: #F1F5F9; }
                QLineEdit, QComboBox, QTextEdit { background-color: #FFFFFF; color: #0F172A; padding: 8px 12px; border: 1px solid #CBD5E1; border-radius: 8px; }
                QLineEdit:focus, QTextEdit:focus { border: 2px solid #4F46E5; }
                QScrollBar:vertical { border: none; background: transparent; width: 7px; }
                QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 3px; }
            """,
            "ai_violet": """
                QMainWindow, QDialog { background-color: #FAFAFF; font-family: 'Segoe UI', sans-serif; color: #1E1B4B; }
                #Sidebar {
                    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1E1B4B, stop:1 #312E81);
                    color: #FFFFFF;
                }
                #FolderList { background: transparent; border: none; color: #C7D2FE; font-size: 14px; }
                #FolderList::item { padding: 10px 12px; border-radius: 10px; margin-bottom: 4px; }
                #FolderList::item:selected { background-color: rgba(255, 255, 255, 0.16); color: #FFFFFF; font-weight: bold; border-left: 3px solid #A78BFA; }
                #FolderList::item:hover:!selected { background-color: rgba(255, 255, 255, 0.08); }
                #MiddlePanel { background-color: #F5F3FF; border-right: 1px solid #DDD6FE; }
                #RightPanel { background-color: #FFFFFF; }
                #EmailList { background-color: #FFFFFF; border: 1px solid #DDD6FE; border-radius: 12px; padding: 4px; font-size: 13px; color: #1E1B4B; }
                #EmailList::item { padding: 12px; border-bottom: 1px solid #EDE9FE; border-radius: 8px; }
                #EmailList::item:selected { background-color: #EDE9FE; color: #5B21B6; font-weight: 500; }
                QPushButton#PrimaryBtn {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #7C3AED, stop:1 #4F46E5);
                    color: #FFFFFF; border: none; padding: 9px 14px; border-radius: 10px; font-weight: bold;
                }
                QPushButton#PrimaryBtn:hover {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #6D28D9, stop:1 #4338CA);
                }
                QPushButton#SecondaryBtn, QDialog QPushButton { background-color: #FFFFFF; color: #4C1D95; border: 1px solid #C4B5FD; padding: 8px 12px; border-radius: 10px; }
                QPushButton#SecondaryBtn:hover, QDialog QPushButton:hover { background-color: #F5F3FF; }
                QLineEdit, QComboBox, QTextEdit { background-color: #FFFFFF; color: #1E1B4B; padding: 8px 12px; border: 1px solid #C4B5FD; border-radius: 10px; }
                QLineEdit:focus, QTextEdit:focus { border: 2px solid #7C3AED; }
                QCheckBox { color: #6D28D9; font-weight: bold; }
                QScrollBar:vertical { border: none; background: #F5F3FF; width: 8px; }
                QScrollBar::handle:vertical { background: #C4B5FD; border-radius: 4px; }
            """
        }

        QApplication.instance().setStyleSheet(themes.get(theme, themes["minimal"]))
        self.load_folders()

    # ================= ЛОГИКА РАБОТЫ С БД И ПОЧТОЙ =================

    def load_folders(self):
        self.folder_list.clear()
        icons = {
            "Входящие": "📥",
            "Отправленные": "📤",
            "Черновики": "📝",
            "Корзина": "🗑",
            "Учёба": "🎓",
        }
        for folder_name in self.db.get_folders():
            icon = icons.get(folder_name, "📁")
            item = QListWidgetItem(f"{icon} {folder_name}")
            item.setData(Qt.ItemDataRole.UserRole, folder_name)
            self.folder_list.addItem(item)
            if folder_name == self.current_folder:
                self.folder_list.setCurrentItem(item)

    def delete_current_email(self):
        if not self.selected_email:
            QMessageBox.information(self, "Внимание", "Сначала выберите письмо для удаления.")
            return

        is_trash = self.current_folder == "Корзина"
        question = (
            "Удалить это письмо НАВСЕГДА (в том числе с почтового сервера)?"
            if is_trash
            else "Переместить выбранное письмо в папку «Корзина»?"
        )

        reply = QMessageBox.question(
            self, "Подтверждение", question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            if is_trash:
                try:
                    self.status_label.setText("Удаление письма с сервера...")
                    self.mail_service.delete_email_on_server(self.selected_email.get("uid", ""))
                except Exception as e:
                    QMessageBox.warning(
                        self, "Предупреждение сервера",
                        f"Не удалось удалить с сервера (возможно, уже удалено):\n{e}"
                    )
                self.ai_service.delete_email_vector(self.selected_email["id"])

            self.db.delete_or_trash_email(self.selected_email["id"], self.current_folder)
            self.selected_email = None
            self.lbl_subject.setText("Выберите письмо для просмотра")
            self.lbl_meta.setText("")
            self.btn_attachment.hide()
            self.btn_edit_draft.hide()
            self.email_viewer.setHtml("")
            self.load_emails_from_db(self.current_folder)
            self.status_label.setText("Письмо удалено")

    def on_folder_clicked(self, item: QListWidgetItem):
        self.current_folder = item.data(Qt.ItemDataRole.UserRole)
        self.load_emails_from_db(self.current_folder)

    def load_emails_from_db(self, folder: str):
        emails = self.db.get_emails_by_folder(folder)
        self.populate_email_list(emails)
        self.status_label.setText(f"{folder}: {len(emails)} писем")

    def sync_emails(self):
        self.btn_sync.setEnabled(False)
        self.status_label.setText("Синхронизация: загрузка первой пачки писем...")

        self.sync_thread = SyncEmailsThread(self.mail_service, batch_size=25)
        self.sync_thread.batch_loaded.connect(self.on_sync_batch)
        self.sync_thread.finished.connect(self.on_sync_finished)
        self.sync_thread.error.connect(self.on_sync_error)
        self.sync_thread.start()

    def on_sync_batch(self, total_so_far: int):
        """Обновляет список писем на экране после каждой загруженной пачки."""
        self.load_emails_from_db(self.current_folder)
        self.status_label.setText(f"Загружено писем: {total_so_far} (продолжаю загрузку...)")

    def on_sync_finished(self, new_count: int):
        self.btn_sync.setEnabled(True)
        self.load_emails_from_db(self.current_folder)
        self.status_label.setText(f"Синхронизация завершена. Всего новых писем: {new_count}")

    def on_sync_error(self, err_msg: str):
        self.btn_sync.setEnabled(True)
        self.status_label.setText("Ошибка синхронизации")
        QMessageBox.warning(self, "Ошибка", f"Не удалось проверить почту:\n{err_msg}")

    def populate_email_list(self, emails: list):
        self.email_list.clear()
        for mail in emails:
            display_text = f"{mail['sender']}\n{mail['subject']}\n[{mail['date']}]"
            item = QListWidgetItem(display_text)
            item.setData(Qt.ItemDataRole.UserRole, mail)
            self.email_list.addItem(item)

    def on_email_selected(self, item: QListWidgetItem):
        mail = item.data(Qt.ItemDataRole.UserRole)
        self.selected_email = mail
        self.lbl_subject.setText(mail["subject"])
        self.lbl_meta.setText(f"От: {mail['sender']}  |  Дата: {mail['date']}")

        att = mail.get("attachment_path")
        if att:
            # Если вложений несколько через ';', берём первое для отображения имени
            first_file = att.split(";")[0]
            self.btn_attachment.setText(f"📎 Открыть вложение: {os.path.basename(first_file)}")
            self.btn_attachment.show()
        else:
            self.btn_attachment.hide()

        self.btn_edit_draft.setVisible(self.current_folder == "Черновики")

        body = mail.get("body", "")
        lower = body.lower()
        html_tags = ("<html", "<div", "<body", "<p", "<table", "<br", "<span", "<strong", "<a ")
        if any(tag in lower for tag in html_tags):
            self.email_viewer.setHtml(body)
        else:
            br_tag = "<" + "br>"
            escaped_text = html.escape(body).replace("\n", br_tag)
            styled_html = (
                    "<" + "html>"
                          "<" + 'body style="font-family: Segoe UI, sans-serif; font-size: 14px; color: #222; line-height: 1.5; padding: 15px;">'
                                f"{escaped_text}"
                                "<" + "/body>"
                                      "<" + "/html>"
            )
            self.email_viewer.setHtml(styled_html)

    def search_emails(self):
        query = self.search_input.text().strip()
        if not query:
            self.load_emails_from_db(self.current_folder)
            return

        if self.chk_ai_search.isChecked():
            ids = self.ai_service.semantic_search(query, top_k=10)
            results = self.db.get_emails_by_ids(ids)
            mode_label = "ИИ-поиск по смыслу"
        else:
            results = self.db.search_emails_text(query)
            mode_label = "Обычный поиск"

        self.populate_email_list(results)
        self.status_label.setText(f"{mode_label} «{query}»: найдено {len(results)}")

    # ================= ДИАЛОГОВЫЕ ОКНА =================

    def open_compose_dialog(self):
        dialog = ComposeDialog(
            self.db,
            self.mail_service,
            ai_service=self.ai_service,
            parent=self,
        )

        if dialog.exec():
            self.load_emails_from_db(self.current_folder)

    def open_reply_dialog(self, auto_ai: bool = False):
        if not self.selected_email:
            QMessageBox.information(self, "Внимание", "Выберите письмо для ответа.")
            return

        subject = self.selected_email["subject"]
        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject}"

        clean_body = html_to_plain_text(self.selected_email["body"])
        quoted_body = (
            f"\n\n--- Исходное сообщение от {self.selected_email['sender']} ---\n"
            f"{clean_body}"
        )

        clean_original = dict(self.selected_email)
        clean_original["body"] = clean_body

        dialog = ComposeDialog(
            self.db,
            self.mail_service,
            ai_service=self.ai_service,
            parent=self,
            to_addr=self.selected_email["sender"],
            subject=subject,
            body=quoted_body,
            original_email=clean_original,
            auto_generate_ai=auto_ai,
        )

        if dialog.exec():
            self.load_emails_from_db(self.current_folder)

    def open_forward_dialog(self):
        if not self.selected_email:
            QMessageBox.information(self, "Внимание", "Выберите письмо для пересылки.")
            return

        subject = self.selected_email["subject"]
        if not subject.lower().startswith("fwd:"):
            subject = f"Fwd: {subject}"

        clean_body = html_to_plain_text(self.selected_email["body"])
        fwd_body = (
            f"\n\n--- Пересылаемое сообщение ---\n"
            f"От: {self.selected_email['sender']}\n"
            f"Дата: {self.selected_email['date']}\n"
            f"Тема: {self.selected_email['subject']}\n\n"
            f"{clean_body}"
        )

        dialog = ComposeDialog(
            self.db,
            self.mail_service,
            ai_service=self.ai_service,
            parent=self,
            subject=subject,
            body=fwd_body,
        )

        if dialog.exec():
            self.load_emails_from_db(self.current_folder)

    def open_settings(self):
        dialog = SettingsDialog(self.db, parent=self)
        if dialog.exec():
            self.apply_styles()
            self.sync_emails()

    def summarize_current_email(self):
        if not self.selected_email:
            QMessageBox.information(self, "Внимание", "Сначала выберите письмо.")
            return
        self.btn_summarize.setEnabled(False)
        self.btn_summarize.setText("⏳ Анализирую...")

        self.sum_thread = SummarizeThread(self.ai_service, self.selected_email)
        self.sum_thread.finished.connect(self.on_summary_ready)
        self.sum_thread.error.connect(self.on_summary_error)
        self.sum_thread.start()

    def on_summary_ready(self, summary: str):
        self.btn_summarize.setEnabled(True)
        self.btn_summarize.setText("📝 Суть письма")
        QMessageBox.information(self, "📝 Краткая суть письма (ИИ)", summary)

    def on_summary_error(self, err_msg: str):
        self.btn_summarize.setEnabled(True)
        self.btn_summarize.setText("📝 Суть письма")
        QMessageBox.warning(self, "Ошибка ИИ", err_msg)

    def open_edit_draft_dialog(self):
        if not self.selected_email:
            return
        dialog = ComposeDialog(
            self.db,
            self.mail_service,
            ai_service=self.ai_service,
            parent=self,
            to_addr=self.selected_email.get("recipient", ""),
            subject=self.selected_email.get("subject", ""),
            body=html_to_plain_text(self.selected_email.get("body", "")),
            draft_id=self.selected_email["id"],
        )
        if dialog.exec():
            self.load_emails_from_db(self.current_folder)

    def open_rules_dialog(self):
        dialog = RulesDialog(self.db, ai_service=self.ai_service, parent=self)
        dialog.exec()
        self.load_folders()
        self.load_emails_from_db(self.current_folder)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
