from datetime import datetime
import uuid
import os
from PyQt6.QtCore import QThread, pyqtSignal, Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QListWidget,
    QListWidgetItem,
    QComboBox,
    QApplication
)


class AIGenerateThread(QThread):
    finished = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, ai_service, original_email: dict, user_name: str, user_prompt: str):
        super().__init__()
        self.ai_service = ai_service
        self.original_email = original_email
        self.user_name = user_name
        self.user_prompt = user_prompt

    def run(self):
        try:
            reply = self.ai_service.generate_reply(
                incoming_subject=self.original_email.get("subject", ""),
                incoming_body=self.original_email.get("body", ""),
                sender_email=self.original_email.get("sender", ""),
                user_name=self.user_name,
                user_prompt=self.user_prompt,
            )
            self.finished.emit(reply)
        except Exception as e:
            self.error.emit(str(e))


class ComposeDialog(QDialog):
    """Окно создания, ответа и пересылки письма с ИИ-помощником."""

    def __init__(
        self,
        db,
        mail_service,
        ai_service=None,
        parent=None,
        to_addr: str = "",
        subject: str = "",
        body: str = "",
        original_email: dict | None = None,
        draft_id: int | None = None,
        auto_generate_ai: bool = False,
    ):
        super().__init__(parent)
        self.db = db
        self.mail_service = mail_service
        self.ai_service = ai_service
        self.setWindowTitle("Новое сообщение")
        self.resize(680, 560)
        self.original_email = original_email
        self.draft_id = draft_id
        self.attachment_path = None

        self.init_ui(to_addr, subject, body)

        # Если открыли через кнопку "ИИ-ответ", ставим курсор сразу в поле тезисов
        if auto_generate_ai and self.original_email:
            self.input_ai_prompt.setFocus()

    def init_ui(self, to_addr: str, subject: str, body: str):
        layout = QVBoxLayout(self)

        # Поля Кому и Тема
        form_layout = QFormLayout()
        self.input_to = QLineEdit(to_addr)
        self.input_to.setPlaceholderText("recipient@example.com")

        self.input_subject = QLineEdit(subject)
        self.input_subject.setPlaceholderText("Тема письма")

        form_layout.addRow("Кому:", self.input_to)
        form_layout.addRow("Тема:", self.input_subject)
        layout.addLayout(form_layout)

        # --- ПАНЕЛЬ ИИ-ПОМОЩНИКА ---
        ai_box = QFrame()
        ai_box.setStyleSheet(
            "QFrame { background-color: #F0F4F9; border: 1px solid #D2E3FC; border-radius: 6px; padding: 6px; }"
        )
        ai_layout = QVBoxLayout(ai_box)
        ai_layout.setContentsMargins(8, 8, 8, 8)
        ai_layout.setSpacing(6)

        ai_title = QLabel("🤖 ИИ-помощник для генерации ответа")
        ai_title.setStyleSheet("font-weight: bold; color: #1A73E8; border: none;")
        ai_layout.addWidget(ai_title)

        ai_fields = QFormLayout()
        settings = self.db.get_settings() or {}
        saved_name = settings.get("user_name") or ""

        self.input_ai_name = QLineEdit(saved_name)
        self.input_ai_name.setPlaceholderText("Как представиться? (напр. Иван Иванов, студент 3 курса)")

        self.input_ai_prompt = QLineEdit()
        self.input_ai_prompt.setPlaceholderText("Что нужно донести? (напр. согласен на встречу в пятницу, но в 15:00)")
        self.input_ai_prompt.returnPressed.connect(self.on_generate_ai_clicked)

        ai_fields.addRow("От кого:", self.input_ai_name)
        ai_fields.addRow("Суть ответа:", self.input_ai_prompt)
        ai_layout.addLayout(ai_fields)

        ai_btn_row = QHBoxLayout()
        self.btn_ai_draft = QPushButton("✨ Сгенерировать ответ по тезисам")
        self.btn_ai_draft.setStyleSheet(
            "background-color: #1A73E8; color: white; font-weight: bold; padding: 6px 12px; border-radius: 5px;"
        )
        self.btn_ai_draft.clicked.connect(self.on_generate_ai_clicked)
        ai_btn_row.addWidget(self.btn_ai_draft)
        ai_btn_row.addStretch()
        ai_layout.addLayout(ai_btn_row)

        layout.addWidget(ai_box)
        if not self.original_email:
            ai_box.hide()

        # Панель вложений
        tools_bar = QHBoxLayout()
        self.btn_attach = QPushButton("📎 Прикрепить файл")
        self.btn_attach.clicked.connect(self.on_attach_clicked)

        self.lbl_attachment = QLabel("Вложений нет")
        self.lbl_attachment.setStyleSheet("color: gray; font-size: 12px;")

        tools_bar.addWidget(self.btn_attach)
        tools_bar.addWidget(self.lbl_attachment)
        tools_bar.addStretch()
        layout.addLayout(tools_bar)

        # Поле текста письма
        self.text_body = QTextEdit()
        self.text_body.setPlainText(body)
        layout.addWidget(self.text_body)

        # Нижние кнопки: Отправить / В черновики / Отмена
        bottom_bar = QHBoxLayout()
        self.btn_send = QPushButton("🚀 Отправить")
        self.btn_send.setStyleSheet(
            "background-color: #2e7d32; color: white; font-weight: bold; padding: 6px 16px;"
        )
        self.btn_send.clicked.connect(self.on_send_clicked)

        self.btn_draft = QPushButton("Сохранить в черновики")
        self.btn_draft.clicked.connect(self.on_save_draft_clicked)

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.reject)

        bottom_bar.addWidget(self.btn_send)
        bottom_bar.addWidget(self.btn_draft)
        bottom_bar.addStretch()
        bottom_bar.addWidget(self.btn_cancel)
        layout.addLayout(bottom_bar)

    def on_generate_ai_clicked(self):
        """Генерирует ответ через локальную LLM с учётом представления, тезисов и ChromaDB."""
        if not self.original_email:
            QMessageBox.information(
                self,
                "ИИ-помощник",
                "Генерация ответа работает при ответе на входящее письмо.",
            )
            return

        if not self.ai_service:
            QMessageBox.warning(self, "Ошибка", "Модуль ИИ не подключен.")
            return

        user_name = self.input_ai_name.text().strip()
        user_prompt = self.input_ai_prompt.text().strip()

        self.btn_ai_draft.setEnabled(False)
        self.btn_ai_draft.setText("⏳ ИИ пишет ответ...")

        self.ai_thread = AIGenerateThread(
            self.ai_service, self.original_email, user_name, user_prompt
        )
        self.ai_thread.finished.connect(self.on_ai_ready)
        self.ai_thread.error.connect(self.on_ai_error)
        self.ai_thread.start()

    def on_ai_ready(self, draft_reply: str):
        self.btn_ai_draft.setEnabled(True)
        self.btn_ai_draft.setText("✨ Сгенерировать ответ по тезисам")
        current_text = self.text_body.toPlainText()
        marker = "--- Исходное сообщение"
        if marker in current_text:
            quote_part = current_text[current_text.index(marker):]
            self.text_body.setPlainText(f"{draft_reply}\n\n{quote_part}")
        else:
            self.text_body.setPlainText(f"{draft_reply}\n\n{current_text}".strip())

    def on_ai_error(self, err_msg: str):
        self.btn_ai_draft.setEnabled(True)
        self.btn_ai_draft.setText("✨ Сгенерировать ответ по тезисам")
        QMessageBox.warning(self, "Ошибка ИИ", err_msg)

    def on_attach_clicked(self):
        from PyQt6.QtWidgets import QFileDialog
        file_path, _ = QFileDialog.getOpenFileName(self, "Выберите файл")
        if file_path:
            self.attachment_path = file_path
            self.lbl_attachment.setText(os.path.basename(file_path))

    def on_save_draft_clicked(self):
        settings = self.db.get_settings()
        my_email = settings["email"] if settings else "me@local"

        draft_data = {
            "uid": f"draft_{uuid.uuid4().hex[:8]}",
            "folder": "Черновики",
            "sender": my_email,
            "recipient": self.input_to.text().strip(),
            "subject": self.input_subject.text().strip() or "(Без темы)",
            "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "body": self.text_body.toPlainText(),
            "attachment_path": self.attachment_path or "",
        }

        self.db.save_email(draft_data)
        QMessageBox.information(self, "Черновики", "Письмо сохранено в папку «Черновики»!")
        self.accept()

    def on_send_clicked(self):
        to_addr = self.input_to.text().strip()
        if not to_addr:
            QMessageBox.warning(self, "Ошибка", "Укажите адрес получателя!")
            return

        self.btn_send.setEnabled(False)
        self.btn_send.setText("Отправка...")
        try:
            self.mail_service.send_email(
                to_addr=to_addr,
                subject=self.input_subject.text().strip(),
                body=self.text_body.toPlainText(),
                attachment_path=self.attachment_path,
            )
            if self.draft_id:
                self.db.delete_or_trash_email(self.draft_id, "Корзина")

            QMessageBox.information(self, "Успешно", "Письмо отправлено!")
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Ошибка отправки", f"Не удалось отправить:\n{e}")
        finally:
            self.btn_send.setEnabled(True)
            self.btn_send.setText("🚀 Отправить")

class SettingsDialog(QDialog):
    """Окно настроек почтового ящика (IMAP / SMTP) и профиля для ИИ."""

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Настройки почтового аккаунта")
        self.resize(440, 300)
        self.init_ui()
        self.load_existing_settings()

    def init_ui(self):
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.input_user_name = QLineEdit()
        self.input_user_name.setPlaceholderText("Иван Иванов, студент (для подписи ИИ)")

        self.combo_theme = QComboBox()
        self.combo_theme.addItem("✨ Современный минимализм (Светлый)", "minimal")
        self.combo_theme.addItem("🎀 Пикми-дизайн (Soft Pink)", "pickme")
        self.combo_theme.addItem("🧠 AI-First (Фиолетовый неон)", "ai_violet")

        self.input_email = QLineEdit()
        self.input_email.setPlaceholderText("student@yandex.ru или mail.ru")

        self.input_password = QLineEdit()
        self.input_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.input_password.setPlaceholderText("Пароль приложения (не основной!)")

        self.input_imap = QLineEdit("imap.yandex.ru")
        self.input_smtp = QLineEdit("smtp.yandex.ru")

        form.addRow("Тема оформления:", self.combo_theme)
        form.addRow("Ваше имя / роль:", self.input_user_name)
        form.addRow("Ваш Email:", self.input_email)
        form.addRow("Пароль приложения:", self.input_password)
        form.addRow("IMAP сервер:", self.input_imap)
        form.addRow("SMTP сервер:", self.input_smtp)

        layout.addLayout(form)

        hint = QLabel(
            "Подсказка: для Яндекс, Mail.ru и Gmail нужно создать отдельный\n"
            "«Пароль приложения» в настройках безопасности почты."
        )
        hint.setStyleSheet("color: gray; font-size: 11px;")
        layout.addWidget(hint)

        btn_bar = QHBoxLayout()
        btn_save = QPushButton("Сохранить")
        btn_save.clicked.connect(self.on_save)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)

        btn_bar.addStretch()
        btn_bar.addWidget(btn_save)
        btn_bar.addWidget(btn_cancel)
        layout.addLayout(btn_bar)

    def load_existing_settings(self):
        settings = self.db.get_settings()
        if settings:
            self.input_user_name.setText(settings.get("user_name") or "")
            self.input_email.setText(settings.get("email", ""))
            self.input_password.setText(settings.get("password", ""))
            self.input_imap.setText(settings.get("imap_server", "imap.yandex.ru"))
            self.input_smtp.setText(settings.get("smtp_server", "smtp.yandex.ru"))

            saved_theme = settings.get("theme") or "minimal"
            idx = self.combo_theme.findData(saved_theme)
            if idx >= 0:
                self.combo_theme.setCurrentIndex(idx)

    def on_save(self):
        user_name = self.input_user_name.text().strip()
        theme = self.combo_theme.currentData()
        email = self.input_email.text().strip()
        password = self.input_password.text().strip()
        imap_srv = self.input_imap.text().strip()
        smtp_srv = self.input_smtp.text().strip()

        if not email or not password:
            QMessageBox.warning(self, "Ошибка", "Введите Email и пароль приложения!")
            return

        self.db.save_settings(email, password, imap_srv, smtp_srv, user_name, theme)
        QMessageBox.information(self, "Готово", "Настройки сохранены!")
        self.accept()

class SuggestFoldersDialog(QDialog):
    """Окно подтверждения папок, которые предложил ИИ."""

    def __init__(self, suggested_folders: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("✨ ИИ предложил папки")
        self.resize(400, 300)
        self.checkboxes = []
        self.edits = []

        layout = QVBoxLayout(self)

        lbl = QLabel(
            "ИИ проанализировал ваши письма и предложил следующие папки.\n"
            "Отметьте нужные (названия можно отредактировать):"
        )
        lbl.setWordWrap(True)
        layout.addWidget(lbl)

        from PyQt6.QtWidgets import QCheckBox
        for folder_name in suggested_folders:
            row = QHBoxLayout()
            chk = QCheckBox()
            chk.setChecked(True)
            edit = QLineEdit(folder_name)
            row.addWidget(chk)
            row.addWidget(edit)
            layout.addLayout(row)
            self.checkboxes.append(chk)
            self.edits.append(edit)

        layout.addStretch()

        btns = QHBoxLayout()
        btn_ok = QPushButton("✅ Создать и разложить письма")
        btn_ok.setStyleSheet("font-weight: bold;")
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)

        btns.addStretch()
        btns.addWidget(btn_ok)
        btns.addWidget(btn_cancel)
        layout.addLayout(btns)

    def get_selected_folders(self) -> list[str]:
        result = []
        for chk, edit in zip(self.checkboxes, self.edits):
            name = edit.text().strip()
            if chk.isChecked() and name:
                result.append(name)
        return result

class RulesDialog(QDialog):
    """Окно настройки правил автоматической сортировки писем по папкам."""

    def __init__(self, db, ai_service=None, parent=None):
        super().__init__(parent)
        self.db = db
        self.ai_service = ai_service
        self.setWindowTitle("Правила автосортировки")
        self.resize(520, 400)
        self.init_ui()
        self.load_rules()

    def init_ui(self):
        layout = QVBoxLayout(self)

        form = QHBoxLayout()
        self.input_keyword = QLineEdit()
        self.input_keyword.setPlaceholderText("Ключевое слово или домен (напр. university.by)")
        self.input_folder = QLineEdit()
        self.input_folder.setPlaceholderText("Папка (напр. Учёба)")
        btn_add = QPushButton("➕ Добавить")
        btn_add.clicked.connect(self.add_rule)

        form.addWidget(self.input_keyword, stretch=2)
        form.addWidget(self.input_folder, stretch=1)
        form.addWidget(btn_add)
        layout.addLayout(form)

        self.rules_list = QListWidget()
        layout.addWidget(self.rules_list)

        btns = QHBoxLayout()
        btn_del = QPushButton("🗑 Удалить выбранное")
        btn_del.clicked.connect(self.delete_selected_rule)

        btn_apply = QPushButton("▶ По правилам")
        btn_apply.clicked.connect(self.apply_now)

        self.btn_smart_apply = QPushButton("🧠 ИИ-сортировка по смыслу")
        self.btn_smart_apply.setStyleSheet("font-weight: bold;")
        self.btn_smart_apply.clicked.connect(self.apply_smart_now)

        btns.addWidget(btn_del)
        btns.addWidget(btn_apply)
        btns.addWidget(self.btn_smart_apply)
        layout.addLayout(btns)

    def load_rules(self):
        self.rules_list.clear()
        for r in self.db.get_rules():
            item = QListWidgetItem(f"Если содержит «{r['keyword']}»  →  папка «{r['target_folder']}»")
            item.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.rules_list.addItem(item)

    def add_rule(self):
        kw = self.input_keyword.text().strip()
        folder = self.input_folder.text().strip()
        if not kw or not folder:
            QMessageBox.warning(self, "Внимание", "Заполните оба поля.")
            return
        try:
            self.db.add_rule(kw, folder)
            self.input_keyword.clear()
            self.input_folder.clear()
            self.load_rules()
        except Exception as e:
            QMessageBox.critical(self, "Ошибка БД", f"Не удалось добавить правило:\n{e}")

    def delete_selected_rule(self):
        item = self.rules_list.currentItem()
        if not item:
            return
        self.db.delete_rule(item.data(Qt.ItemDataRole.UserRole))
        self.load_rules()

    def apply_now(self):
        moved = self.db.apply_rules_to_existing()
        QMessageBox.information(self, "Готово", f"Отсортировано писем: {moved}")
        self.accept()

    def apply_smart_now(self):
        if not self.ai_service:
            QMessageBox.warning(self, "Ошибка", "Модуль ИИ не подключен.")
            return

        from PyQt6.QtWidgets import QApplication
        inbox_emails = self.db.get_emails_by_folder("Входящие")
        if not inbox_emails:
            QMessageBox.information(self, "ИИ-сортировка", "В папке «Входящие» нет писем.")
            return

        folders = self.db.get_folders()
        target_folders = [f for f in folders if f not in ("Входящие", "Отправленные", "Черновики", "Корзина")]

        # Спрашиваем у ИИ подходящие папки под текущие письма
        self.btn_smart_apply.setEnabled(False)
        self.btn_smart_apply.setText("🤔 ИИ придумывает папки...")
        QApplication.processEvents()

        try:
            suggested = self.ai_service.suggest_folders(inbox_emails, folders)
            # Объединяем уже существующие пользовательские папки и новые идеи от ИИ
            all_candidates = list(dict.fromkeys(target_folders + suggested))

            if not all_candidates:
                QMessageBox.information(self, "ИИ-сортировка", "Не удалось определить подходящие категории.")
                return

            # Показываем пользователю окошко с вариантами папок
            pick_dialog = SuggestFoldersDialog(all_candidates, parent=self)
            if not pick_dialog.exec():
                return

            chosen_folders = pick_dialog.get_selected_folders()
            if not chosen_folders:
                return

            # Создаём выбранные папки в БД
            for f_name in chosen_folders:
                self.db.add_folder(f_name)

            # Раскладываем письма по этим папкам пачками по 15 шт.
            moved = 0
            batch_size = 15
            updated_folders = self.db.get_folders()

            for i in range(0, len(inbox_emails), batch_size):
                chunk = inbox_emails[i: i + batch_size]
                self.btn_smart_apply.setText(
                    f"⏳ Сортирую {min(i + batch_size, len(inbox_emails))}/{len(inbox_emails)}..."
                )
                QApplication.processEvents()

                mapping = self.ai_service.classify_emails_batch(chunk, updated_folders)
                for email_id, new_folder in mapping.items():
                    if new_folder in chosen_folders:
                        self.db.move_email_to_folder(email_id, new_folder)
                        moved += 1

            QMessageBox.information(
                self, "ИИ-сортировка завершена",
                f"Выбранные папки: {', '.join(chosen_folders)}\n"
                f"Проанализировано писем: {len(inbox_emails)}\n"
                f"Разложено по папкам: {moved}"
            )
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, "Ошибка сортировки", str(e))
        finally:
            self.btn_smart_apply.setEnabled(True)
            self.btn_smart_apply.setText("🧠 ИИ-сортировка по смыслу")

class SmartSortThread(QThread):
    finished = pyqtSignal(int, int)
    error = pyqtSignal(str)

    def __init__(self, db, ai_service):
        super().__init__()
        self.db = db
        self.ai_service = ai_service

    def run(self):
        try:
            folders = self.db.get_folders()
            inbox_emails = self.db.get_emails_by_folder("Входящие")
            moved = 0

            for mail in inbox_emails:
                new_folder = self.ai_service.classify_folder(
                    subject=mail.get("subject", ""),
                    body=mail.get("body", ""),
                    sender=mail.get("sender", ""),
                    folders=folders
                )
                if new_folder != "Входящие":
                    with self.db._get_conn() as conn:
                        conn.execute(
                            "UPDATE emails SET folder = ? WHERE id = ?",
                            (new_folder, mail["id"])
                        )
                    moved += 1

            self.finished.emit(len(inbox_emails), moved)
        except Exception as e:
            self.error.emit(str(e))