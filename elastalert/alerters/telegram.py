"""Telegram delivery with bounded socket waits and non-blocking retry scheduling."""
import json
import math
from html.parser import HTMLParser

import requests
from requests import RequestException
from requests.auth import HTTPProxyAuth

from elastalert.alerts import Alerter, BasicMatchString, DateTimeEncoder
from elastalert.delivery import PermanentAlertException, RetryableAlertException
from elastalert.telegram_limiter import telegram_limiter
from elastalert.util import EAException, elastalert_logger


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


class TelegramAlerter(Alerter):
    required_options = frozenset(['telegram_bot_token', 'telegram_room_id'])

    def __init__(self, rule):
        super().__init__(rule)
        if not self.rule.get('telegram_bot_token') or not self.rule.get('telegram_room_id'):
            raise EAException('Missing required option(s): telegram_bot_token, telegram_room_id')
        self.telegram_bot_token = self.rule.get('telegram_bot_token')
        self.telegram_room_id = self.rule.get('telegram_room_id')
        self.telegram_api_url = self.rule.get('telegram_api_url', 'api.telegram.org')
        self.url = 'https://%s/bot%s/sendMessage' % (self.telegram_api_url, self.telegram_bot_token)
        self.telegram_proxy = self.rule.get('telegram_proxy')
        self.telegram_proxy_login = self.rule.get('telegram_proxy_login')
        self.telegram_proxy_password = self.rule.get('telegram_proxy_pass')
        self.telegram_parse_mode = self.rule.get('telegram_parse_mode', 'markdown')
        self.telegram_thread_id = self.rule.get('telegram_thread_id')
        self.outbox_max_age = self._max_age(self.rule.get('telegram_outbox_max_age'))
        self.connect_timeout = self._positive('telegram_connect_timeout', 5)
        self.read_timeout = self._positive('telegram_read_timeout', 15)
        self.retry_backoff = self._positive('telegram_retry_backoff', 10)
        self.bot_interval = self._positive('telegram_bot_interval', 0.05)
        self.chat_interval = self._positive('telegram_chat_interval', 3.1)
        self.bot_key = telegram_limiter.bot_key(self.telegram_api_url.lower(), self.telegram_bot_token)

    @staticmethod
    def _max_age(value):
        if value is None:
            return None
        units = {'days': 86400, 'hours': 3600, 'minutes': 60, 'seconds': 1}
        if (not isinstance(value, dict) or not value or
                any(k not in units or type(v) is not int or v <= 0 for k, v in value.items())):
            raise EAException('telegram_outbox_max_age requires positive integer days, hours, minutes or seconds, or null')
        seconds = sum(units[k] * v for k, v in value.items())
        if seconds > 86400 * 999999999:
            raise EAException('telegram_outbox_max_age is too large')
        return seconds

    def _positive(self, name, default):
        try:
            value = float(self.rule.get(name, default))
        except (ValueError, TypeError):
            raise EAException('%s must be a finite positive number' % name) from None
        if not math.isfinite(value) or value <= 0:
            raise EAException('%s must be a finite positive number' % name)
        return value

    def _retry_after(self, data, response):
        parameters = data.get('parameters')
        raw = parameters.get('retry_after') if isinstance(parameters, dict) else None
        if raw is None:
            raw = response.headers.get('Retry-After')
        if raw is None:
            return self.retry_backoff
        try:
            seconds = float(raw)
            if not math.isfinite(seconds) or seconds <= 0:
                return self.retry_backoff
            return seconds + 0.25
        except (ValueError, TypeError):
            return self.retry_backoff

    def alert(self, matches):
        self.send_payload(self.render_payload(matches))

    def render_payload(self, matches):
        if self.telegram_parse_mode != 'html':
            body = '⚠ *%s* ⚠ ```\n' % self.create_title(matches)
        else:
            body = '⚠ %s ⚠ \n' % self.create_title(matches)
        for match in matches:
            body += str(BasicMatchString(self.rule, match))
            if len(matches) > 1:
                body += '\n----------------------------------------\n'
        parse_mode = self.telegram_parse_mode
        if len(body) > 4095:
            if parse_mode == 'html':
                # Cropping HTML in the middle of an entity or tag causes 400s.
                parser = _PlainText()
                parser.feed(body)
                body = ''.join(parser.parts)[:3900] + '\n[message cropped; full event is in Elasticsearch]'
                parse_mode = None
            else:
                body = body[:4000] + '\n⚠ *message was cropped according to telegram limits!* ⚠'
        if self.telegram_parse_mode != 'html':
            body += ' ```'
        payload = {
            'chat_id': self.telegram_room_id,
            'text': body,
            'parse_mode': parse_mode,
            'disable_web_page_preview': True,
            'message_thread_id': self.telegram_thread_id,
        }
        if parse_mode is None:
            payload.pop('parse_mode')
        return payload

    def send_payload(self, payload):
        proxies = {'https': self.telegram_proxy} if self.telegram_proxy else None
        auth = HTTPProxyAuth(self.telegram_proxy_login, self.telegram_proxy_password) if self.telegram_proxy_login else None
        telegram_limiter.reserve(self.bot_key, self.telegram_room_id, self.bot_interval, self.chat_interval)
        response = None
        try:
            response = requests.post(
                self.url, data=json.dumps(payload, cls=DateTimeEncoder),
                headers={'content-type': 'application/json'}, proxies=proxies, auth=auth,
                timeout=(self.connect_timeout, self.read_timeout), allow_redirects=False,
            )
            try:
                data = response.json()
                if not isinstance(data, dict):
                    data = {}
            except ValueError:
                data = {}
            code = data.get('error_code')
            if not isinstance(code, int):
                code = response.status_code
            if response.status_code == 429 or code == 429:
                delay = self._retry_after(data, response)
                telegram_limiter.defer(self.bot_key, self.telegram_room_id, delay)
                raise RetryableAlertException('Telegram rate limited delivery (429)', delay)
            if response.status_code in (408, 425) or code in (408, 425) or response.status_code >= 500 or code >= 500:
                telegram_limiter.defer(self.bot_key, self.telegram_room_id, self.retry_backoff)
                raise RetryableAlertException('Telegram server error; delivery scheduled for retry', self.retry_backoff)
            # No raw URLs, response bodies or request exception strings: these
            # can contain the bot token or proxy credentials.
            if response.status_code in range(300, 500) or data.get('ok') is False:
                raise PermanentAlertException('Telegram rejected delivery (HTTP/API status %s)' % code)
            if response.status_code != 200 or data.get('ok') is not True:
                telegram_limiter.defer(self.bot_key, self.telegram_room_id, self.retry_backoff)
                raise RetryableAlertException('Telegram delivery unconfirmed', self.retry_backoff)
        except RequestException as exc:
            telegram_limiter.defer(self.bot_key, self.telegram_room_id, self.retry_backoff)
            raise RetryableAlertException('Telegram network failure (%s)' % type(exc).__name__, self.retry_backoff) from None
        finally:
            if response is not None:
                response.close()
        elastalert_logger.info('Alert sent to Telegram room %s' % self.telegram_room_id)

    def get_info(self):
        return {'type': 'telegram', 'telegram_room_id': self.telegram_room_id}
