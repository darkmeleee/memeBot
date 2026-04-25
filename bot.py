import asyncio
import difflib
import logging
import io
import json
from datetime import datetime
from typing import List, Optional, Tuple

import requests
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultCachedPhoto,
    InlineQueryResultCachedVideo,
    InlineQueryResultCachedDocument,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    InlineQueryHandler,
    filters,
    ContextTypes,
)
from database import Database, Meme, Tag
from s3_storage import S3Storage
from config import Config
from sqlalchemy import func

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

class MemeBot:
    def __init__(self):
        Config.validate()
        
        self.db = Database(Config.DATABASE_URL)
        self.s3_storage = S3Storage()
        
        self.db.create_tables()
        
        self.application = Application.builder().token(Config.TELEGRAM_BOT_TOKEN).build()
        
        self.application.add_handler(CommandHandler("start", self.start_command))
        self.application.add_handler(CommandHandler("help", self.help_command))
        self.application.add_handler(CommandHandler("search", self.search_command))
        self.application.add_handler(CommandHandler("random", self.random_command))
        self.application.add_handler(CommandHandler("test_s3", self.test_s3_command))
        self.application.add_handler(CommandHandler("bucket_region", self.bucket_region_command))
        self.application.add_handler(InlineQueryHandler(self.inline_query))
        self.application.add_handler(CallbackQueryHandler(self.button_callback))
        self.application.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO | filters.Document.ALL, self.handle_meme))
        self.application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text_with_tags))
    
    async def start_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        welcome_text = """
🎉 Добро пожаловать в MemeBot!

Я помогу тебе сохранять мемы и находить их по тегам.

📸 **Как использовать:**
• Отправь мем (фото, видео или документ)
• Добавь теги через пробел или хэштеги
• Например: `#котики #смешно #работа`

🔍 **Команды:**
/search <теги> - Найти мемы по тегам
/tags - Показать все популярные теги
/random - Случайный мем
/help - Показать помощь

Начни отправлять мемы! 🚀
        """
        await update.message.reply_text(welcome_text)
    
    async def help_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        help_text = """
📖 **Справка по MemeBot**

**Добавление мемов:**
• Отправь фото, видео или документ
• Добавь теги в подписи или отдельным сообщением
• Теги могут быть с # или без: #котики или котики

**Поиск мемов:**
/search #котики #смешно - найти мемы с этими тегами
/search котики - то же самое без хэштегов

**Команды:**
/start - Приветствие
/help - Эта справка
/search <теги> - Поиск по тегам
/tags - Популярные теги
/random - Случайный мем

**Совет:** Используй осмысленные теги для легкого поиска! 🏷️
        """
        await update.message.reply_text(help_text)
    
    async def handle_meme(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        user = message.from_user

        file_obj = None
        file_type = None
        file_name = None
        mime_type = None
        file_size = None
        original_file_id = None
        
        if message.photo:
            photo = message.photo[-1]
            file_obj = photo.file_id
            file_type = 'photo'
            file_name = f"photo_{photo.file_unique_id}.jpg"
            mime_type = 'image/jpeg'
            file_size = photo.file_size
            original_file_id = photo.file_id
        elif message.video:
            video = message.video
            file_obj = video.file_id
            file_type = 'video'
            file_name = video.file_name or f"video_{video.file_unique_id}.mp4"
            mime_type = video.mime_type
            file_size = video.file_size
            original_file_id = video.file_id
        elif message.document:
            document = message.document
            file_obj = document.file_id
            file_type = 'document'
            file_name = document.file_name
            mime_type = document.mime_type
            file_size = document.file_size
            original_file_id = document.file_id
        
        if not file_obj:
            await message.reply_text("❌ Не удалось обработать файл")
            return
        
        try:
            file = await context.bot.get_file(file_obj)
            
            file_data = io.BytesIO()
            await file.download_to_memory(file_data)
            file_data.seek(0)

            s3_key = self.s3_storage.upload_file(file_data, file_name, mime_type)

            if not self.s3_storage.file_exists(s3_key):
                logger.error(f"Failed to upload file to S3: {s3_key}")
                await message.reply_text("❌ Ошибка при загрузке файла в хранилище")
                return

            caption = message.caption or ""
            tags = self.extract_tags_from_text(caption)

            session = self.db.get_session()
            try:
                meme = Meme(
                    telegram_file_id=original_file_id,
                    s3_key=s3_key,
                    file_type=file_type,
                    file_name=file_name,
                    mime_type=mime_type,
                    file_size=file_size,
                    caption=caption,
                    telegram_user_id=user.id,
                    telegram_username=user.username
                )

                for tag_name in tags:
                    tag = session.query(Tag).filter_by(name=tag_name).first()
                    if not tag:
                        tag = Tag(name=tag_name)
                        session.add(tag)
                    meme.tags.append(tag)
                
                session.add(meme)
                session.commit()

                async_result = None
                try:
                    from tasks import process_meme

                    async_result = process_meme.delay(meme.id)
                except Exception as e:
                    logger.error(f"Failed to enqueue processing task: {e}")

                if async_result is not None and Config.PROCESSING_WAIT_SECONDS > 0:
                    try:
                        deadline = asyncio.get_running_loop().time() + Config.PROCESSING_WAIT_SECONDS
                        while asyncio.get_running_loop().time() < deadline:
                            if async_result.ready():
                                break
                            await asyncio.sleep(0.5)
                    except Exception as e:
                        logger.error(f"Failed while waiting for processing task: {e}")

                tags_text = f" с тегами: {', '.join(f'#{tag}' for tag in tags)}" if tags else ""
                await message.reply_text(f"✅ Мем сохранен{tags_text}!")
                
            except Exception as e:
                session.rollback()
                logger.error(f"Database error: {e}")
                await message.reply_text("❌ Ошибка при сохранении в базу данных")
            finally:
                session.close()
                
        except Exception as e:
            logger.error(f"Error processing meme: {e}")
            await message.reply_text("❌ Ошибка при обработке файла")
    
    async def handle_text_with_tags(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        text = message.text
        
        tags = self.extract_tags_from_text(text)
        if not tags:
            return

        session = self.db.get_session()
        try:
            last_meme = session.query(Meme).filter_by(
                telegram_user_id=message.from_user.id
            ).order_by(Meme.created_at.desc()).first()
            
            if last_meme:
                for tag_name in tags:
                    tag = session.query(Tag).filter_by(name=tag_name).first()
                    if not tag:
                        tag = Tag(name=tag_name)
                        session.add(tag)
                    if tag not in last_meme.tags:
                        last_meme.tags.append(tag)
                
                session.commit()
                await message.reply_text(f"✅ Теги добавлены к последнему мему: {', '.join(f'#{tag}' for tag in tags)}")
            else:
                await message.reply_text("❌ Не найдено мемов для добавления тегов. Сначала отправь мем!")
                
        except Exception as e:
            session.rollback()
            logger.error(f"Error adding tags: {e}")
            await message.reply_text("❌ Ошибка при добавлении тегов")
        finally:
            session.close()

    async def _cosine(self, a: List[float], b: List[float]) -> float:
        try:
            from tasks import cosine_similarity_task

            result = cosine_similarity_task.apply_async(args=[a, b])
            return result.get(timeout=10)
        except Exception as e:
            logger.error(f"Cosine similarity task failed: {e}")
            return 0.0

    async def _clip_embed_text(self, text: str) -> Optional[List[float]]:
        try:
            from tasks import clip_embed_text_task

            result = clip_embed_text_task.apply_async(args=[text])
            return result.get(timeout=30)
        except Exception as e:
            logger.error(f"CLIP text embedding task failed: {e}")
            return None

    async def _llm_rank_candidates(self, query: str, candidates: List[Tuple[Meme, float]]) -> List[Tuple[Meme, float]]:
        if not Config.OPENROUTER_API_KEY or not candidates:
            return candidates

        try:
            from tasks import llm_rank_candidates_task
            
            candidates_data = []
            for meme, vector_score in candidates:
                tags = ', '.join([tag.name for tag in meme.tags]) if meme.tags else 'No tags'
                candidates_data.append({
                    'meme_id': meme.id,
                    'description': meme.image_description,
                    'tags': tags,
                    'caption': meme.caption or '',
                    'vector_score': vector_score,
                    'freshness_score': self._freshness_score(meme)
                })

            result = llm_rank_candidates_task.apply_async(args=[query, candidates_data])
            ranked_data = result.get(timeout=30)
            
            ranked_candidates = []
            for data in ranked_data:
                meme = next((m for m, s in candidates if m.id == data['meme_id']), None)
                if meme:
                    ranked_candidates.append((meme, data['final_score']))
            
            return ranked_candidates
            
        except Exception as e:
            logger.error(f"LLM ranking task failed: {e}")
            return candidates

    
    def _freshness_score(self, meme: Meme, decay_hours: float = 168.0) -> float:
        from datetime import datetime, timezone
        if not meme.created_at:
            return 0.5
        created_at = meme.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - created_at).total_seconds() / 3600
        import math
        return math.exp(-age_hours / decay_hours)

    async def _search_memes_by_clip_ocr(self, session, query_text: str, limit: int = 10, min_score: float = 0.25):
        query_text = (query_text or "").strip()
        if not query_text:
            return []

        memes = (
            session.query(Meme)
            .filter(Meme.processed_at.isnot(None))
            .filter(Meme.image_description.isnot(None))
            .order_by(Meme.created_at.desc())
            .limit(200)
            .all()
        )

        if not memes:
            return []

        query_vec = await self._clip_embed_text(query_text)
        if not query_vec:
            return []

        # Prepare all search texts for batch processing
        search_texts = []
        for meme in memes:
            search_text = meme.image_description
            
            tags = [tag.name for tag in meme.tags]
            if tags:
                search_text += f" Tags: {', '.join(tags)}"
            
            if meme.caption:
                search_text += f" {meme.caption}"
            
            search_texts.append(search_text)

        # Batch process CLIP embeddings
        embedding_tasks = []
        for search_text in search_texts:
            if search_text.strip():
                embedding_tasks.append(self._clip_embed_text(search_text))
            else:
                embedding_tasks.append(asyncio.create_task(asyncio.sleep(0, result=None)))

        meme_vectors = await asyncio.gather(*embedding_tasks, return_exceptions=True)

        # Calculate similarities in parallel
        similarity_tasks = []
        for meme_vec in meme_vectors:
            if meme_vec and not isinstance(meme_vec, Exception):
                similarity_tasks.append(self._cosine(query_vec, meme_vec))
            else:
                similarity_tasks.append(asyncio.create_task(asyncio.sleep(0, result=0.0)))

        similarities = await asyncio.gather(*similarity_tasks, return_exceptions=True)

        vector_candidates = []
        for i, meme in enumerate(memes):
            semantic_score = similarities[i] if not isinstance(similarities[i], Exception) else 0.0
            
            if semantic_score > 0:
                freshness = self._freshness_score(meme)
                combined = 0.90 * semantic_score + 0.10 * freshness
                combined = min(combined, 1.0)
                
                if combined >= min_score * 0.6:  # Lower threshold for first stage
                    vector_candidates.append((meme, combined))

        vector_candidates.sort(key=lambda x: x[1], reverse=True)
        vector_candidates = vector_candidates[:20]  # Top 20 for LLM ranking

        logger.info(f"[SEARCH] Query: '{query_text[:50]}' | Total: {len(memes)} | Vector filtered: {len(vector_candidates)}")

        if not vector_candidates:
            return []

        ranked_candidates = await self._llm_rank_candidates(query_text, vector_candidates)
        
        final_results = [(meme, score) for meme, score in ranked_candidates if score >= min_score]
        
        logger.info(f"[SEARCH] Final results: {len(final_results)}")
        for i, (meme, score) in enumerate(final_results[:5]):
            logger.info(f"[SEARCH] #{i+1}: Score={score:.3f} ID={meme.id}")

        return final_results[:limit]

    
    def extract_tags_from_text(self, text: str) -> List[str]:
        import re

        hashtags = re.findall(r'#(\w+)', text)
        words = re.findall(r'\b(\w+)\b', text)
        potential_tags = [
            word
            for word in words
            if len(word) > 2
            and word.lower()
            not in [
                'и',
                'в',
                'на',
                'с',
                'по',
                'для',
                'от',
                'к',
                'у',
                'из',
                'за',
                'без',
                'до',
                'через',
                'под',
                'над',
                'при',
                'о',
                'об',
                'это',
                'как',
                'что',
                'где',
                'когда',
                'почему',
                'зачем',
            ]
        ]

        all_tags = list(set(hashtags + potential_tags[:5]))
        return [tag.lower() for tag in all_tags]

    def _resolve_tags_fuzzy(self, session, raw_tags: List[str], cutoff: float = 0.6) -> List[str]:
        raw_tags = [t.lower().lstrip('#').strip() for t in raw_tags if t and t.strip()]
        raw_tags = list(dict.fromkeys(raw_tags))
        if not raw_tags:
            return []

        existing_tags = [name for (name,) in session.query(Tag.name).all()]
        existing_set = set(existing_tags)

        resolved: List[str] = []
        for t in raw_tags:
            if t in existing_set:
                resolved.append(t)
                continue

            matches = difflib.get_close_matches(t, existing_tags, n=1, cutoff=cutoff)
            if matches:
                resolved.append(matches[0])

        return list(dict.fromkeys(resolved))

    async def search_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = " ".join(context.args) if context.args else ""
        if not query:
            await update.message.reply_text("🔍 Usage: /search <query>")
            return

        session = self.db.get_session()
        try:
            memes = await self._search_memes_by_clip_ocr(session, query, limit=3)

            if not memes:
                await update.message.reply_text("😔 Ничего не найдено")
                return

            await update.message.reply_text(f"🔍 Найдено мемов: {len(memes)}")

            for meme, score in memes:
                await self.send_meme_result(update, meme, score=score)

        except Exception as e:
            logger.error(f"Search error: {e}")
            await update.message.reply_text("❌ Ошибка при поиске")
        finally:
            session.close()

    async def send_meme_result(self, update: Update, meme: Meme, score: float = None):
        try:
            if not self.s3_storage.file_exists(meme.s3_key):
                logger.error(f"S3 file not found: {meme.s3_key}")
                await update.message.reply_text("❌ Файл мема не найден в хранилище")
                return

            file_bytes = self.s3_storage.download_file_bytes(meme.s3_key)
            if not file_bytes:
                logger.error(f"S3 file is empty or failed to download: {meme.s3_key}")
                await update.message.reply_text("❌ Не удалось скачать файл из хранилища")
                return

            file_data = io.BytesIO(file_bytes)
            file_data.seek(0)

            description = meme.image_description or "Описание недоступно"
            tags_text = " ".join(f"#{tag.name}" for tag in meme.tags) if meme.tags else "без тегов"
            score_text = f"📊 Сходство: {round(score * 100)}%\n" if score is not None else ""
            
            caption = f"{score_text}📝 **Описание:** {description}\n🏷️ {tags_text}\n📅 {meme.created_at.strftime('%d.%m.%Y %H:%M')}"
            if meme.caption:
                caption += f"\n💬 {meme.caption}"

            if meme.file_type == 'photo':
                await update.message.reply_photo(photo=file_data, caption=caption, parse_mode='Markdown')
            elif meme.file_type == 'video':
                await update.message.reply_video(video=file_data, caption=caption, parse_mode='Markdown')
            else:
                await update.message.reply_document(document=file_data, caption=caption, parse_mode='Markdown')

        except Exception as e:
            logger.error(f"Error sending meme result: {e}")
            await update.message.reply_text("❌ Ошибка при отправке мема")

    async def random_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        session = self.db.get_session()
        try:
            random_meme = session.query(Meme).order_by(func.random()).first()
            
            if not random_meme:
                await update.message.reply_text("😔 Пока нет ни одного мема")
                return
            
            await self.send_meme_result(update, random_meme)
            
        except Exception as e:
            logger.error(f"Random command error: {e}")
            await update.message.reply_text("❌ Ошибка при загрузке случайного мема")
        finally:
            session.close()
    
    async def test_s3_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        try:
            test_content = b"Test file for S3 upload verification\nTimestamp: " + str(asyncio.get_event_loop().time()).encode()
            file_data = io.BytesIO(test_content)
            file_name = "test.txt"
            mime_type = "text/plain"

            s3_key = self.s3_storage.upload_file(file_data, file_name, mime_type)

            if self.s3_storage.file_exists(s3_key):
                downloaded_bytes = self.s3_storage.download_file_bytes(s3_key)
                if not downloaded_bytes:
                    await update.message.reply_text("❌ S3 test failed: uploaded but cannot download")
                    return

                downloaded_data = io.BytesIO(downloaded_bytes)
                downloaded_data.seek(0)

                await update.message.reply_document(
                    document=downloaded_data,
                    caption=f"✅ S3 test successful!\n📁 File: {s3_key}",
                    filename="test_s3.txt"
                )
            else:
                await update.message.reply_text("❌ S3 test failed: file not found after upload")
                
        except Exception as e:
            logger.error(f"S3 test error: {e}")
            await update.message.reply_text(f"❌ S3 test failed: {str(e)}")
    
    async def bucket_region_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        try:
            location = self.s3_storage.s3_client.get_bucket_location(Bucket=self.s3_storage.bucket_name)
            region = location.get('LocationConstraint')
            if region is None:
                region = 'us-east-1'
            await update.message.reply_text(f"📍 Bucket region: {region}")
        except Exception as e:
            logger.error(f"Bucket region error: {e}")
            await update.message.reply_text(f"❌ Failed to get bucket region: {str(e)}")

    async def inline_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = (update.inline_query.query or "").strip()

        session = self.db.get_session()
        try:
            memes = await self._search_memes_by_clip_ocr(session, query, limit=3)

            results = []
            for meme, score in memes:
                description = meme.image_description or "Описание недоступно"
                tags_text = " ".join(f"#{tag.name}" for tag in meme.tags) if meme.tags else ""
                score_text = f"📊 {round(score * 100)}% | "
                
                caption = f"{score_text}📝 **Описание:** {description}\n🏷️ {tags_text}\n📅 {meme.created_at.strftime('%d.%m.%Y %H:%M')}"
                if meme.caption:
                    caption += f"\n💬 {meme.caption}"

                if meme.file_type == 'photo':
                    results.append(
                        InlineQueryResultCachedPhoto(
                            id=str(meme.id),
                            photo_file_id=meme.telegram_file_id,
                            caption=caption,
                            parse_mode='Markdown'
                        )
                    )
                elif meme.file_type == 'video':
                    results.append(
                        InlineQueryResultCachedVideo(
                            id=str(meme.id),
                            video_file_id=meme.telegram_file_id,
                            title=f"{score_text}{description[:50]}..." if len(description) > 50 else f"{score_text}{description}",
                            caption=caption,
                            parse_mode='Markdown'
                        )
                    )
                else:
                    results.append(
                        InlineQueryResultCachedDocument(
                            id=str(meme.id),
                            document_file_id=meme.telegram_file_id,
                            title=f"{score_text}{meme.file_name or f'document_{meme.id}'}",
                            caption=caption,
                            parse_mode='Markdown'
                        )
                    )

            await update.inline_query.answer(results, cache_time=1)

        except Exception as e:
            logger.error(f"Inline query error: {e}")
            await update.inline_query.answer([], cache_time=1)
        finally:
            session.close()
    
    async def button_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        
        if query.data.startswith("search_"):
            tag_name = query.data[7:]
            context.args = [tag_name]
            await self.search_command(update, context)
    
    def run(self):
        logger.info("Starting MemeBot...")
        self.application.run_polling()

if __name__ == '__main__':
    bot = MemeBot()
    bot.run()
