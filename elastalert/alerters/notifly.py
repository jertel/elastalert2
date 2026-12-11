import json
import warnings

import requests
from elastalert.alerts import Alerter, DateTimeEncoder
from elastalert.util import EAException, elastalert_logger
from requests import RequestException


class NotiflyAlerter(Alerter):
    """ Triggers a Notifly workflow for each alert """
    required_options = frozenset(['notifly_api_key', 'notifly_workflow', 'notifly_subscriber_id'])

    def __init__(self, rule):
        super(NotiflyAlerter, self).__init__(rule)
        self.notifly_api_key = self.rule.get('notifly_api_key', None)
        self.notifly_workflow = self.rule.get('notifly_workflow', None)
        self.notifly_subscriber_id = self.rule.get('notifly_subscriber_id', None)
        self.notifly_api_url = self.rule.get('notifly_api_url', 'https://api.notifly.io/v1')
        self.notifly_title = self.rule.get('notifly_title', None)
        self.notifly_payload = self.rule.get('notifly_payload', None)
        self.notifly_proxy = self.rule.get('notifly_proxy', None)
        self.notifly_timeout = self.rule.get('notifly_timeout', 10)

    def alert(self, matches):
        headers = {
            'content-type': 'application/json',
            'Authorization': 'ApiKey %s' % self.notifly_api_key
        }
        proxies = {'https': self.notifly_proxy} if self.notifly_proxy else None

        payload = dict(self.notifly_payload or {})
        payload['title'] = self.notifly_title or self.create_title(matches)
        payload['body'] = self.create_alert_body(matches)

        data = {
            'name': self.notifly_workflow,
            'to': {'subscriberId': self.notifly_subscriber_id},
            'payload': payload
        }

        url = '%s/events/trigger' % self.notifly_api_url.rstrip('/')

        try:
            response = requests.post(
                url,
                data=json.dumps(data, cls=DateTimeEncoder),
                headers=headers,
                proxies=proxies,
                timeout=self.notifly_timeout
            )
            warnings.resetwarnings()
            response.raise_for_status()
        except RequestException as e:
            raise EAException("Error posting to Notifly: %s. Details: %s" % (e, "" if e.response is None else e.response.text))

        # Notifly answers 201 when it understood the request, also when it queued nothing (workflow off,
        # no steps, unknown tenant). Only data.acknowledged true means the trigger was queued.
        try:
            body = response.json()
        except ValueError:
            body = None
        result = body.get('data') if isinstance(body, dict) else None
        if not isinstance(result, dict) or result.get('acknowledged') is not True:
            if isinstance(result, dict) and result.get('acknowledged') is False:
                reason = result.get('error', '')
                if isinstance(reason, list):
                    reason = ', '.join(str(r) for r in reason)
                details = ' '.join(str(part) for part in (result.get('status'), reason) if part)
                raise EAException("Notifly did not accept the trigger: %s" % details)
            raise EAException("Notifly did not confirm the trigger (HTTP %s). Details: %s"
                              % (response.status_code, response.text[:200]))

        elastalert_logger.info("Alert sent to Notifly workflow %s" % self.notifly_workflow)

    def get_info(self):
        return {
            'type': 'notifly',
            'notifly_workflow': self.notifly_workflow,
            'notifly_subscriber_id': self.notifly_subscriber_id,
            'notifly_api_url': self.notifly_api_url
        }
