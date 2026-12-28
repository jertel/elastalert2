import datetime
import hashlib
import json

import requests
from requests.exceptions import RequestException

from elastalert.alerts import Alerter
from elastalert.util import EAException, elastalert_logger, lookup_es_key, ts_to_dt

ARABYBOT_API_URL = 'https://app.arabybot.com/api/v1/messages'
ARABYBOT_CROP_NOTE = ' (message cropped)'


class ArabyBotAlerter(Alerter):
    """ Sends an alert as a WhatsApp message to one or more numbers through the ArabyBot API """
    required_options = frozenset(['arabybot_send_key', 'arabybot_to'])

    def __init__(self, rule):
        super(ArabyBotAlerter, self).__init__(rule)
        self.arabybot_send_key = self.rule.get('arabybot_send_key', None)
        self.arabybot_to = self.rule.get('arabybot_to', None)
        if isinstance(self.arabybot_to, str):
            self.arabybot_to = [self.arabybot_to]
        self.arabybot_from = self.rule.get('arabybot_from', None)
        self.arabybot_template = self.rule.get('arabybot_template', None)
        self.arabybot_template_language = self.rule.get('arabybot_template_language', 'en')
        # WhatsApp takes 4096 characters in a text, and 1024 in a template together with its own words
        self.arabybot_max_length = self.rule.get('arabybot_max_length', 800 if self.arabybot_template else 4096)
        self.arabybot_proxy = self.rule.get('arabybot_proxy', None)
        self.arabybot_timeout = self.rule.get('arabybot_timeout', 10)

    def create_text(self, matches):
        body = self.create_alert_body(matches).strip()
        if self.arabybot_template:
            # WhatsApp refuses line breaks, tabs and long runs of spaces inside a template's variable
            body = '; '.join(' '.join(line.split()) for line in body.splitlines() if line.strip())
        if len(body) > self.arabybot_max_length:
            note = ARABYBOT_CROP_NOTE if self.arabybot_max_length > len(ARABYBOT_CROP_NOTE) else ''
            body = body[:self.arabybot_max_length - len(note)] + note
        return body

    def create_reference(self, matches, to):
        """ The same for every retry of this alert, and different for any other alert or number """
        try:
            # A datetime at first, a string when ElastAlert retries the alert
            alert_time = ts_to_dt(self.pipeline['alert_time']).astimezone(datetime.timezone.utc)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        group = None
        if self.rule.get('aggregation_key'):
            # Aggregated alerts of one rule can share an alert_time
            group = lookup_es_key(matches[0], self.rule['aggregation_key'])
        parts = [self.rule['name'], alert_time.isoformat(), to, group]
        return 'elastalert-' + hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()

    def send(self, to, text, reference):
        payload = {'to': to}
        if self.arabybot_from:
            payload['from'] = self.arabybot_from
        if reference:
            payload['reference'] = reference
        if self.arabybot_template:
            url = ARABYBOT_API_URL + '/template'
            payload['template'] = self.arabybot_template
            payload['language'] = self.arabybot_template_language
            payload['variables'] = [text]
        else:
            url = ARABYBOT_API_URL + '/text'
            payload['text'] = text

        headers = {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer %s' % self.arabybot_send_key
        }
        proxies = {'https': self.arabybot_proxy} if self.arabybot_proxy else None
        response = requests.post(url, json=payload, headers=headers, proxies=proxies, timeout=self.arabybot_timeout,
                                 allow_redirects=False)
        response.raise_for_status()
        # 202 means that WhatsApp didn't confirm the message in time. It may still arrive, so it must not be sent again.
        if response.status_code not in (200, 202):
            raise RequestException('the API did not accept the message (HTTP %s)' % response.status_code, response=response)

    def alert(self, matches):
        text = self.create_text(matches)
        errors = []
        for to in self.arabybot_to:
            try:
                self.send(to, text, self.create_reference(matches, to))
            except RequestException as e:
                errors.append("%s. Details: %s" % (e, "" if e.response is None else e.response.text))
        if errors:
            raise EAException("Error posting ArabyBot alert to %s of %s numbers: %s"
                              % (len(errors), len(self.arabybot_to), " | ".join(errors)))

        elastalert_logger.info("Alert '%s' sent to ArabyBot" % self.rule['name'])

    def get_info(self):
        return {'type': 'arabybot'}
