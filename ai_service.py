import chromadb
from chromadb.utils.embedding_functions import OllamaEmbeddingFunction
from bs4 import BeautifulSoup
from ollama import Client


class AIService:
    def __init__(self, db_path: str = "./chroma_db", model_name: str = "qwen3.5:4b", timeout: int = 180):
        self.embed_fn = OllamaEmbeddingFunction(
            url="http://localhost:11434",
            model_name="bge-m3"
        )
        self.chroma_client = chromadb.PersistentClient(path=db_path)
        self.collection = self.chroma_client.get_or_create_collection(
            name="emails_collection_ru",
            embedding_function=self.embed_fn,
            metadata={"hnsw:space": "cosine"}
        )
        self.model_name = model_name
        self.ollama_client = Client(host='http://localhost:11434', timeout=timeout)

    @staticmethod
    def _clean_html(raw_text: str) -> str:
        """Очищает текст письма от HTML-тегов, стилей, скриптов и лишних пробелов."""
        if not raw_text:
            return ""
        soup = BeautifulSoup(raw_text, "html.parser")
        for tag in soup(["style", "script", "head", "meta", "link"]):
            tag.decompose()
        clean_text = soup.get_text(separator=" ", strip=True)
        return " ".join(clean_text.split())

    # ==========================================
    # БЛОК 1: РАБОТА С ВЕКТОРНОЙ БД (ChromaDB)
    # ==========================================

    def add_email_vector(self, email_id: int | str, subject: str, body: str, sender: str):
        """Индексирует письмо в векторную БД при получении или отправке."""
        clean_body = self._clean_html(body)
        full_text = f"От: {sender}\nТема: {subject}\nТекст: {clean_body[:2000]}"

        if not clean_body and not subject:
            return

        self.collection.upsert(
            documents=[full_text],
            metadatas=[{"sender": sender, "subject": subject}],
            ids=[str(email_id)]
        )

    def add_emails_batch(self, emails_list: list[dict]):
        """Пакетно индексирует список писем в ChromaDB за один вызов (в разы быстрее одиночного)."""
        if not emails_list:
            return

        documents = []
        metadatas = []
        ids = []

        for item in emails_list:
            clean_body = self._clean_html(item.get("body", ""))
            subject = item.get("subject", "")
            sender = item.get("sender", "")
            if not clean_body and not subject:
                continue

            documents.append(f"От: {sender}\nТема: {subject}\nТекст: {clean_body[:2000]}")
            metadatas.append({"sender": sender, "subject": subject})
            ids.append(str(item["id"]))

        if documents:
            self.collection.upsert(documents=documents, metadatas=metadatas, ids=ids)

    def index_email(self, email_id: int | str, sender: str, subject: str, body: str):
        """Алиас для совместимости с main.py и mail_service.py."""
        self.add_email_vector(email_id=email_id, subject=subject, body=body, sender=sender)

    def delete_email_vector(self, email_id: int | str):
        """Удаляет вектор письма из ChromaDB."""
        try:
            self.collection.delete(ids=[str(email_id)])
        except Exception as e:
            print(f"[AIService] Ошибка при удалении вектора {email_id}: {e}")

    def semantic_search(self, query: str, n_results: int = 10, top_k: int | None = None, max_distance: float = 0.62) -> \
    list[int]:
        """Семантический поиск по смыслу с отсечением нерелевантных писем."""
        limit = top_k if top_k is not None else n_results
        if not query.strip() or self.collection.count() == 0:
            return []

        results = self.collection.query(
            query_texts=[query],
            n_results=min(limit, self.collection.count()),
            include=["distances"]
        )

        if not results or not results["ids"] or not results["ids"][0]:
            return []

        matched_ids = []
        for eid, dist in zip(results["ids"][0], results["distances"][0]):
            if dist <= max_distance:
                matched_ids.append(int(eid))

        return matched_ids

    def get_relevant_context(self, incoming_text: str, sender: str = "", limit: int = 2) -> str:
        """Находит похожие прошлые письма в векторной БД для контекста (RAG)."""
        if self.collection.count() == 0:
            return ""

        clean_query = self._clean_html(incoming_text)[:500]
        results = self.collection.query(
            query_texts=[clean_query],
            n_results=min(limit, self.collection.count()),
            where={"sender": sender} if sender else None
        )

        if results and results["documents"] and results["documents"][0]:
            return "\n---\n".join(results["documents"][0])
        return ""

    # ==========================================
    # БЛОК 2: ИИ-ФУНКЦИИ (Ollama)
    # ==========================================

    def summarize_email(self, email_data: dict) -> str:
        """Краткий пересказ сути письма для кнопки 'Суть письма'."""
        clean_body = self._clean_html(email_data.get("body", ""))[:2000]
        subject = email_data.get("subject", "")
        sender = email_data.get("sender", "")

        prompt = (
            f"Кратко, в 2-3 предложениях на русском языке, передай главную суть этого письма.\n"
            f"От кого: {sender}\nТема: {subject}\nТекст:\n{clean_body}"
        )

        response = self.ollama_client.chat(
            model=self.model_name,
            messages=[{"role": "user", "content": prompt}],
            options={"temperature": 0.3, "num_predict": 200},
            think=False
        )
        return response["message"]["content"].strip()

    def generate_reply(
        self,
        incoming_subject: str,
        incoming_body: str,
        sender_email: str,
        user_name: str = "",
        user_prompt: str = "",
        use_rag_context: bool = True
    ) -> str:
        """Генерирует ответ с учетом того, как представился пользователь и что он хочет донести."""
        clean_incoming = self._clean_html(incoming_body)[:1500]

        context_block = ""
        if use_rag_context:
            past_emails = self.get_relevant_context(clean_incoming, sender=sender_email, limit=2)
            if past_emails:
                context_block = f"Контекст из прошлых писем с этим собеседником:\n{past_emails}\n\n"

        identity = user_name.strip() if user_name.strip() else "пользователь почтового клиента"
        task = (
            user_prompt.strip()
            if user_prompt.strip()
            else "Напиши вежливый, нейтральный и краткий ответ по сути входящего письма."
        )

        system_instruction = (
            f"Ты — встроенный ИИ-помощник в почтовом клиенте. "
            f"Ты пишешь письмо от имени: {identity}. "
            f"Пиши сразу готовый текст письма (приветствие, суть, подпись) без своих комментариев и вступлений."
        )

        full_user_message = (
            f"{context_block}"
            f"Входящее письмо от {sender_email} (Тема: {incoming_subject}):\n"
            f"«{clean_incoming}»\n\n"
            f"Что я хочу донести в ответе (мои тезисы/пожелания):\n"
            f"«{task}»"
        )

        try:
            response = self.ollama_client.chat(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": full_user_message}
                ],
                options={
                    "temperature": 0.4,
                    "num_predict": 300,
                },
                think=False
            )
            return response["message"]["content"].strip()
        except Exception as e:
            return f"Ошибка генерации ИИ: {str(e)}"

    def classify_emails_batch(self, emails: list[dict], folders: list[str]) -> dict[int, str]:
        """
        Сортирует сразу пачку писем ОДНИМ запросом к LLM и возвращает словарь {id: 'Папка'}.
        """
        import json

        target_folders = [f for f in folders if f not in ("Входящие", "Отправленные", "Черновики", "Корзина")]
        if not target_folders or not emails:
            return {}

        folders_str = ", ".join(f'"{f}"' for f in target_folders)

        # Собираем компактный список писем (ID, отправитель, тема, начало текста)
        items_text = []
        for m in emails:
            clean_body = self._clean_html(m.get("body", ""))[:180]
            items_text.append(
                f"ID: {m['id']} | От: {m.get('sender', '')} | Тема: {m.get('subject', '')} | Текст: {clean_body}"
            )
        emails_block = "\n".join(items_text)

        prompt = (
            f"Ты — умный сортировщик почты. Распредели письма по следующим папкам: [{folders_str}].\n"
            f"Если письмо явно не подходит ни под одну из этих папок, укажи для него \"Входящие\".\n"
            f"Анализируй смысл темы, отправителя и текста. Используй ВСЕ подходящие папки из списка.\n"
            f"Верни ответ СТРОГО в формате JSON-словаря, где ключ — это ID письма (строкой), а значение — точное название папки.\n"
            f"Пример формата: {{\"12\": \"Учёба\", \"15\": \"Входящие\", \"18\": \"Работа\"}}\n\n"
            f"Список писем:\n{emails_block}"
        )

        try:
            response = self.ollama_client.chat(
                model=self.model_name,
                messages=[{"role": "user", "content": prompt}],
                format="json",  # заставляем Ollama вернуть чистый JSON без лишнего текста
                options={"temperature": 0.1, "num_predict": 500},
                think=False
            )
            raw_json = response["message"]["content"].strip()
            parsed = json.loads(raw_json)

            result_map = {}
            valid_folders_lower = {f.lower(): f for f in target_folders}

            for str_id, folder_val in parsed.items():
                if not isinstance(folder_val, str):
                    continue
                clean_folder = folder_val.strip().strip('"\'.«»').lower()
                # Проверяем точное или частичное совпадение с существующими папками
                for f_low, f_orig in valid_folders_lower.items():
                    if f_low == clean_folder or f_low in clean_folder:
                        result_map[int(str_id)] = f_orig
                        break

            return result_map
        except Exception as e:
            print(f"[AIService] Ошибка пакетной сортировки: {e}")
            return {}

    def suggest_folders(self, emails: list[dict], existing_folders: list[str]) -> list[str]:
        """Анализирует список писем и предлагает 3-5 подходящих названий папок по смыслу."""
        import json

        if not emails:
            return []

        # Берём до 30 писем для анализа тематики ящика
        sample = emails[:30]
        items_text = []
        for m in sample:
            items_text.append(f"- От: {m.get('sender', '')} | Тема: {m.get('subject', '')}")
        emails_block = "\n".join(items_text)

        existing_str = ", ".join(existing_folders)

        prompt = (
            f"Проанализируй список входящих писем и предложи от 3 до 5 коротких названий тематических папок "
            f"(по 1-2 слова на русском языке, например: Учёба, Работа, Рассылки, Финансы, Уведомления), "
            f"чтобы удобно разложить эти письма по смыслу.\n"
            f"Не предлагай служебные папки (Входящие, Отправленные, Черновики, Корзина). "
            f"Уже существующие папки: [{existing_str}].\n"
            f"Верни ответ СТРОГО в формате JSON-объекта с ключом \"folders\" и списком строк.\n"
            f"Пример: {{\"folders\": [\"Учёба\", \"Рассылки\", \"Финансы\"]}}\n\n"
            f"Письма:\n{emails_block}"
        )

        try:
            response = self.ollama_client.chat(
                model=self.model_name,
                messages=[{"role": "user", "content": prompt}],
                format="json",
                options={"temperature": 0.3, "num_predict": 200},
                think=False
            )
            raw_json = response["message"]["content"].strip()
            parsed = json.loads(raw_json)
            suggested = parsed.get("folders", [])

            forbidden = {"входящие", "отправленные", "черновики", "корзина"}
            clean_folders = []
            for f in suggested:
                if isinstance(f, str):
                    name = f.strip().strip('"\'.«»')
                    if name and name.lower() not in forbidden and name not in clean_folders:
                        clean_folders.append(name)
            return clean_folders[:6]
        except Exception as e:
            print(f"[AIService] Ошибка подбора папок: {e}")
            return []