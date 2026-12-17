"""Process-wide Telegram pacing. No network calls or sleeps under this lock.

Run one sender process for a bot: multiple replicas need a distributed limiter.
"""
import hashlib
import threading
import time

from elastalert.delivery import RetryableAlertException


class TelegramLimiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.bot_due = {}
        self.chat_due = {}

    @staticmethod
    def bot_key(endpoint, token):
        return endpoint, hashlib.sha256(token.encode()).hexdigest()

    def reserve(self, bot, chat, bot_interval, chat_interval):
        now = time.monotonic()
        chat_key = bot, str(chat)
        with self.lock:
            delay = max(self.bot_due.get(bot, now), self.chat_due.get(chat_key, now)) - now
            if delay > 0:
                raise RetryableAlertException('Telegram delivery deferred by local rate limit', delay)
            self.bot_due[bot] = now + bot_interval
            self.chat_due[chat_key] = now + chat_interval

    def defer(self, bot, chat, seconds):
        # 429 does not tell us reliably which limit was exceeded; cool down
        # the entire bot as well as this chat to avoid extending the flood.
        due = time.monotonic() + seconds
        with self.lock:
            self.bot_due[bot] = max(self.bot_due.get(bot, due), due)
            key = bot, str(chat)
            self.chat_due[key] = max(self.chat_due.get(key, due), due)


telegram_limiter = TelegramLimiter()
