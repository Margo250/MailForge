from datetime import datetime
from email.message import EmailMessage
import mimetypes
import os
import smtplib
import uuid
from imap_tools import AND, MailBox


class MailService:

    def __init__(self, db, ai_service=None):
        self.db = db
        self.ai_service = ai_service
        self.attachments_dir = "data/attachments"
        os.makedirs(self.attachments_dir, exist_ok=True)

    def fetch_emails_in_batches(self, batch_size: int = 25):
        """Загружает новые письма пачками из INBOX и умных вкладок Mail.ru (Рассылки, Покупки и др.)."""
        settings = self.db.get_settings()
        if not settings or not settings.get("email") or not settings.get("password"):
            raise ValueError("Сначала заполните Email и пароль приложения в Настройках!")

        existing_uids = {str(m.get("uid")) for m in self.db.get_all_emails() if m.get("uid")}
        rules = self.db.get_rules()

        # Служебные папки сервера, которые не нужно скачивать как входящие
        skip_keywords = ("spam", "спам", "trash", "корзин", "sent", "отправлен", "draft", "черновик", "archive",
                         "архив")

        with MailBox(settings["imap_server"]).login(
                settings["email"], settings["password"], initial_folder="INBOX"
        ) as mailbox:
            # Собираем INBOX + все пользовательские/умные папки Mail.ru (Рассылки, Соцсети, Покупки)
            folders_to_check = ["INBOX"]
            for f in mailbox.folder.list():
                f_low = f.name.lower()
                if f.name != "INBOX" and not any(bad in f_low for bad in skip_keywords):
                    folders_to_check.append(f.name)

            for srv_folder in folders_to_check:
                try:
                    mailbox.folder.set(srv_folder)
                except Exception:
                    continue

                server_uids = mailbox.uids()

                # Для INBOX оставляем обычный uid (для совместимости со старой базой), для вкладок добавляем префикс папки
                def make_uid(u):
                    return str(u) if srv_folder == "INBOX" else f"{srv_folder}_{u}"

                new_raw_uids = [u for u in reversed(server_uids) if make_uid(u) not in existing_uids]
                if not new_raw_uids:
                    continue

                for i in range(0, len(new_raw_uids), batch_size):
                    chunk_uids = new_raw_uids[i: i + batch_size]
                    uid_query = ",".join(str(u) for u in chunk_uids)
                    batch_for_ai = []
                    batch_added = 0

                    for msg in mailbox.fetch(AND(uid=uid_query), bulk=True, reverse=True):
                        uid_str = make_uid(msg.uid)
                        body_text = msg.html or msg.text or "(Пустое письмо)"

                        saved_files = []
                        for att in msg.attachments:
                            if att.filename:
                                safe_name = f"{msg.uid}_{att.filename}"
                                file_path = os.path.join(self.attachments_dir, safe_name)
                                with open(file_path, "wb") as f:
                                    f.write(att.payload)
                                saved_files.append(file_path)

                        # Применяем только явные правила по ключевым словам
                        target_folder = "Входящие"
                        haystack = f"{msg.from_} {msg.subject} {body_text}".lower()
                        for rule in rules:
                            if rule["keyword"].lower() in haystack:
                                target_folder = rule["target_folder"]
                                break

                        email_data = {
                            "uid": uid_str,
                            "folder": target_folder,
                            "sender": msg.from_,
                            "recipient": settings["email"],
                            "subject": msg.subject or "(Без темы)",
                            "date": msg.date.strftime("%d.%m.%Y %H:%M") if msg.date else "",
                            "body": body_text,
                            "attachment_path": ";".join(saved_files),
                        }

                        inserted_id = self.db.save_email(email_data)
                        if inserted_id:
                            batch_added += 1
                            existing_uids.add(uid_str)
                            email_data["id"] = inserted_id
                            batch_for_ai.append(email_data)

                    if self.ai_service and batch_for_ai:
                        self.ai_service.add_emails_batch(batch_for_ai)

                    if batch_added > 0:
                        yield batch_added

    def send_email(
        self,
        to_addr: str,
        subject: str,
        body: str,
        attachment_path: str | None = None,
    ):
        """Отправляет письмо через SMTP (SSL, порт 465) и сохраняет в 'Отправленные'."""
        settings = self.db.get_settings()
        if not settings or not settings.get("email") or not settings.get("password"):
            raise ValueError("Сначала заполните Email и пароль приложения в Настройках!")

        msg = EmailMessage()
        msg["From"] = settings["email"]
        msg["To"] = to_addr
        msg["Subject"] = subject
        msg.set_content(body)

        # Прикрепляем файл, если пользователь его выбрал
        if attachment_path and os.path.exists(attachment_path):
            mime_type, _ = mimetypes.guess_type(attachment_path)
            maintype, subtype = (mime_type or "application/octet-stream").split("/", 1)
            with open(attachment_path, "rb") as f:
                msg.add_attachment(
                    f.read(),
                    maintype=maintype,
                    subtype=subtype,
                    filename=os.path.basename(attachment_path),
                )

        # Отправка через защищенный порт 465 (работает для Яндекс, Mail.ru, Gmail)
        with smtplib.SMTP_SSL(settings["smtp_server"], 465) as server:
            server.login(settings["email"], settings["password"])
            server.send_message(msg)

        # Сохраняем копию в локальную папку "Отправленные"
        self.db.save_email({
            "uid": f"sent_{uuid.uuid4().hex[:8]}",
            "folder": "Отправленные",
            "sender": settings["email"],
            "recipient": to_addr,
            "subject": subject or "(Без темы)",
            "date": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "body": body,
            "attachment_path": attachment_path or "",
        })

    def delete_email_on_server(self, uid: str):
        """Удаляет письмо с почтового сервера по IMAP (если оно пришло с сервера)."""
        # Локальные письма (черновики, демо-письма, отправленные локально) на IMAP не трогаем
        if not uid or uid.startswith(("demo_", "draft_", "sent_")):
            return

        settings = self.db.get_settings()
        if not settings or not settings.get("email") or not settings.get("password"):
            return

        with MailBox(settings["imap_server"]).login(
            settings["email"], settings["password"], initial_folder="INBOX"
        ) as mailbox:
            mailbox.delete([uid])

