from __future__ import annotations

import html as html_lib
import re

from urllib.parse import urlencode

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.constants import ParseMode
from telegram.error import BadRequest, TimedOut

from app.models import TelegramPublishResult


def _plain_text_fallback(html_text: str) -> str:
    """Strip Telegram HTML for a safe plain-text resend when parse_mode=HTML fails."""
    no_tags = re.sub(r"<[^>]+>", "", html_text or "")
    return html_lib.unescape(no_tags).strip() or "(empty message)"


class TelegramBotClient:
    def __init__(self, token: str, dry_run: bool = True):
        self.token = token
        self.dry_run = dry_run
        self._bot: Bot | None = Bot(token=token) if token and not dry_run else None

    async def send_message(
        self,
        chat_id: str,
        text: str,
        source_url: str | None = None,
        image_url: str | None = None,
        *,
        photo_bytes: bytes | None = None,
        button_label: str | None = None,
        show_button: bool = True,
    ) -> TelegramPublishResult:
        if self.dry_run or not self._bot:
            return TelegramPublishResult(sent=False, dry_run=True, text=text, chat_id=chat_id)

        reply_markup = None
        if source_url and show_button:
            label = (button_label or "Більше в джерелі ↗️").strip()
            reply_markup = InlineKeyboardMarkup([[InlineKeyboardButton(label, url=source_url)]])

        photo_payload: bytes | str | None = photo_bytes or image_url
        if photo_payload:
            try:
                message = await self._bot.send_photo(
                    chat_id=chat_id,
                    photo=photo_payload,
                    caption=self._photo_caption(text, source_url),
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    read_timeout=25,
                    write_timeout=25,
                )
            except TimedOut:
                # Telegram often finishes fetching slow third-party images after a client timeout;
                # do not send a duplicate fallback text post on TimedOut.
                return TelegramPublishResult(sent=True, message_id=None, chat_id=str(chat_id), dry_run=False, text=text)
            except BadRequest as exc:
                err = str(exc).lower()
                if "parse" in err or "entity" in err or "caption" in err:
                    plain_caption = _plain_text_fallback(self._photo_caption(text, source_url))
                    try:
                        message = await self._bot.send_photo(
                            chat_id=chat_id,
                            photo=photo_payload,
                            caption=plain_caption[:1024],
                            reply_markup=reply_markup,
                            read_timeout=25,
                            write_timeout=25,
                        )
                    except TimedOut:
                        return TelegramPublishResult(
                            sent=True, message_id=None, chat_id=str(chat_id), dry_run=False, text=text
                        )
                    except Exception:
                        message = await self._bot.send_message(
                            chat_id=chat_id,
                            text=_plain_text_fallback(text),
                            disable_web_page_preview=False,
                            reply_markup=reply_markup,
                        )
                else:
                    # Some source images are blocked/unreachable by Telegram.
                    try:
                        message = await self._bot.send_message(
                            chat_id=chat_id,
                            text=text,
                            parse_mode=ParseMode.HTML,
                            disable_web_page_preview=False,
                            reply_markup=reply_markup,
                        )
                    except BadRequest as exc2:
                        err2 = str(exc2).lower()
                        if "parse" in err2 or "entity" in err2:
                            message = await self._bot.send_message(
                                chat_id=chat_id,
                                text=_plain_text_fallback(text),
                                disable_web_page_preview=False,
                                reply_markup=reply_markup,
                            )
                        else:
                            raise
            except Exception:
                # Some source images are blocked/unreachable by Telegram.
                # Fall back to a plain text post so one bad media URL does not block the queue.
                try:
                    message = await self._bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=False,
                        reply_markup=reply_markup,
                    )
                except BadRequest:
                    message = await self._bot.send_message(
                        chat_id=chat_id,
                        text=_plain_text_fallback(text),
                        disable_web_page_preview=False,
                        reply_markup=reply_markup,
                    )
        else:
            try:
                message = await self._bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=False,
                    reply_markup=reply_markup,
                )
            except BadRequest as exc:
                err = str(exc).lower()
                if "parse" in err or "entity" in err:
                    message = await self._bot.send_message(
                        chat_id=chat_id,
                        text=_plain_text_fallback(text),
                        disable_web_page_preview=False,
                        reply_markup=reply_markup,
                    )
                else:
                    raise
        return TelegramPublishResult(
            sent=True,
            message_id=message.message_id,
            chat_id=str(message.chat_id),
            dry_run=False,
            text=text,
        )

    async def add_share_button(
        self,
        chat_id: str,
        message_id: int,
        post_link: str,
        share_text: str,
        source_url: str | None = None,
        source_label: str | None = None,
    ) -> bool:
        """Put a "share" button under a sent post (the post link exists only after sending)."""
        if self.dry_run or not self._bot:
            return False
        share_url = "https://t.me/share/url?" + urlencode({"url": post_link, "text": share_text[:200]})
        rows = []
        if source_url and source_label:
            rows.append([InlineKeyboardButton(source_label, url=source_url)])
        rows.append([InlineKeyboardButton("Поділитися", url=share_url)])
        try:
            await self._bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=message_id, reply_markup=InlineKeyboardMarkup(rows)
            )
            return True
        except Exception:
            return False

    async def member_count(self, chat_id: str) -> int | None:
        if self.dry_run or not self._bot:
            return None
        try:
            return await self._bot.get_chat_member_count(chat_id=chat_id)
        except Exception:
            return None

    async def send_media_group(
        self,
        chat_id: str,
        media_items: list[bytes | str],
        caption: str,
        *,
        source_url: str | None = None,
    ) -> TelegramPublishResult:
        """Send a native Telegram photo album (2–5 photos) with HTML caption on the first photo."""
        clean_items = [m for m in media_items if m][:5]
        if len(clean_items) < 2:
            first = clean_items[0] if clean_items else None
            return await self.send_message(
                chat_id,
                caption,
                source_url=source_url,
                image_url=first if isinstance(first, str) else None,
                photo_bytes=first if isinstance(first, (bytes, bytearray)) else None,
                show_button=False,
            )
        if self.dry_run or not self._bot:
            return TelegramPublishResult(sent=False, dry_run=True, text=caption, chat_id=chat_id)
        safe_caption = self._photo_caption(caption, source_url)
        group = [
            InputMediaPhoto(media=clean_items[0], caption=safe_caption, parse_mode=ParseMode.HTML),
            *(InputMediaPhoto(media=m) for m in clean_items[1:]),
        ]
        try:
            messages = await self._bot.send_media_group(
                chat_id=chat_id,
                media=group,
                read_timeout=30,
                write_timeout=30,
            )
            first_msg = messages[0] if messages else None
            return TelegramPublishResult(
                sent=True,
                message_id=first_msg.message_id if first_msg else None,
                chat_id=str(first_msg.chat_id) if first_msg else str(chat_id),
                dry_run=False,
                text=caption,
            )
        except TimedOut:
            return TelegramPublishResult(sent=True, message_id=None, chat_id=str(chat_id), dry_run=False, text=caption)
        except Exception:
            first = clean_items[0]
            return await self.send_message(
                chat_id,
                caption,
                source_url=source_url,
                image_url=first if isinstance(first, str) else None,
                photo_bytes=first if isinstance(first, (bytes, bytearray)) else None,
                show_button=False,
            )

    async def send_poll(
        self,
        chat_id: str,
        question: str,
        options: list[str],
        *,
        is_anonymous: bool = True,
    ) -> TelegramPublishResult:
        clean_q = (question or "").strip()[:300]
        clean_opts = [(o or "").strip()[:100] for o in options if (o or "").strip()][:10]
        if len(clean_opts) < 2 or not clean_q:
            return TelegramPublishResult(sent=False, dry_run=self.dry_run, text="", chat_id=chat_id)
        if self.dry_run or not self._bot:
            return TelegramPublishResult(sent=False, dry_run=True, text=clean_q, chat_id=chat_id)
        message = await self._bot.send_poll(
            chat_id=chat_id,
            question=clean_q,
            options=clean_opts,
            is_anonymous=is_anonymous,
            read_timeout=20,
            write_timeout=20,
        )
        return TelegramPublishResult(
            sent=True,
            message_id=message.message_id,
            chat_id=str(message.chat_id),
            dry_run=False,
            text=clean_q,
        )

    async def delete_message(self, chat_id: str, message_id: int) -> bool:
        if self.dry_run or not self._bot:
            return True
        try:
            await self._bot.delete_message(chat_id=chat_id, message_id=message_id)
            return True
        except Exception:
            return False

    def _photo_caption(self, text: str, source_url: str | None = None) -> str:
        def _visible_len(s: str) -> int:
            return len(html_lib.unescape(re.sub(r"<[^>]+>", "", s)))

        if _visible_len(text) <= 1024 and len(text) <= 2048:
            return text
        blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
        if len(blocks) >= 2:
            head = blocks[0]
            tail: list[str] = []
            middle = blocks[1:]
            # Keep hashtag line and brand/source footer protected at the tail.
            if middle and middle[-1].startswith("#"):
                tail.insert(0, middle.pop())
            if middle and ("t.me/" in middle[-1] or "UA Stars News" in middle[-1] or "TOPNEWS" in middle[-1]):
                tail.insert(0, middle.pop())
            # Drop body blocks first, then hashtags if still too long; always preserve brand footer.
            while middle and _visible_len("\n\n".join([head, *middle, *tail])) > 1024:
                middle.pop()
            if _visible_len("\n\n".join([head, *middle, *tail])) > 1024 and len(tail) > 1 and tail[-1].startswith("#"):
                tail.pop()
            candidate = "\n\n".join([head, *middle, *tail])
            if _visible_len(candidate) <= 1024:
                return candidate
        plain = _plain_text_fallback(text)
        suffix = f'\n\n<a href="{html_lib.escape(source_url, quote=True)}">Більше в джерелі</a>' if source_url else ""
        limit = max(0, 1024 - len(suffix) - 3)
        return html_lib.escape(plain[:limit].rstrip(), quote=False) + "..." + suffix
