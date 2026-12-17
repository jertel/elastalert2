"""Regression coverage for the Telegram outage and recovery path. No Telegram calls."""
import datetime
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

import pytest
import requests

from elastalert.alerters.telegram import TelegramAlerter
from elastalert.delivery import PermanentAlertException, RetryableAlertException
from elastalert.telegram_limiter import TelegramLimiter, telegram_limiter
from elastalert.util import dt_to_ts, ts_now, ts_to_dt


@pytest.fixture(autouse=True)
def clear_limits():
    with telegram_limiter.lock:
        telegram_limiter.bot_due.clear()
        telegram_limiter.chat_due.clear()


def sender(**options):
    return TelegramAlerter(dict({
        'name': 'delivery-test', 'telegram_bot_token': 'SECRET-TEST-TOKEN',
        'telegram_room_id': '-100123', 'telegram_parse_mode': 'html',
        'alert_text_type': 'alert_text_only', 'alert_text': '<b>test</b>',
    }, **options))


def response(status=200, data=None):
    result = requests.Response()
    result.status_code = status
    result.url = 'https://example.invalid/botSECRET-TEST-TOKEN/sendMessage'
    result._content = json.dumps(data if data is not None else {'ok': True}).encode()
    return result


def test_timeout_is_bounded_and_token_is_not_in_error():
    with mock.patch('requests.post', side_effect=requests.ReadTimeout('SECRET-TEST-TOKEN')) as post:
        with pytest.raises(RetryableAlertException) as error:
            sender().alert([{}])
    assert post.call_args.kwargs['timeout'] == (5, 15)
    assert post.call_args.kwargs['allow_redirects'] is False
    assert error.value.retry_after == 10
    assert 'SECRET-TEST-TOKEN' not in str(error.value)


def test_429_defers_same_chat_without_waiting():
    first = sender()
    second = sender()
    with mock.patch('elastalert.telegram_limiter.time.monotonic', return_value=100):
        with mock.patch('requests.post', return_value=response(429, {
            'ok': False, 'parameters': {'retry_after': 43},
        })) as post:
            with pytest.raises(RetryableAlertException) as error:
                first.alert([{}])
            assert error.value.retry_after == 43.25
            with pytest.raises(RetryableAlertException):
                second.alert([{}])
            assert post.call_count == 1


def test_delivery_recovers_after_cooldown_without_restart():
    alert = sender()
    with mock.patch('requests.post', side_effect=[response(429, {
        'ok': False, 'parameters': {'retry_after': 43},
    }), response()]) as post:
        with mock.patch('elastalert.telegram_limiter.time.monotonic', return_value=100):
            with pytest.raises(RetryableAlertException):
                alert.alert([{}])
        with mock.patch('elastalert.telegram_limiter.time.monotonic', return_value=144):
            alert.alert([{}])
    assert post.call_count == 2


@pytest.mark.parametrize('value', [None, -1, 'bad', float('inf')])
def test_invalid_retry_after_uses_safe_fallback(value):
    with mock.patch('requests.post', return_value=response(429, {
        'ok': False, 'parameters': {'retry_after': value},
    })):
        with pytest.raises(RetryableAlertException) as error:
            sender().alert([{}])
    assert error.value.retry_after == 10


def test_429_retry_after_header():
    result = response(429)
    result.headers['Retry-After'] = '12'
    with mock.patch('requests.post', return_value=result):
        with pytest.raises(RetryableAlertException) as error:
            sender().alert([{}])
    assert error.value.retry_after == 12.25


def test_network_error_does_not_block_other_bots():
    with mock.patch('requests.post', side_effect=requests.ConnectTimeout('secret')):
        with pytest.raises(RetryableAlertException):
            sender().alert([{}])
    with mock.patch('requests.post', return_value=response()) as post:
        sender(telegram_bot_token='another-bot').alert([{}])
    post.assert_called_once()


@pytest.mark.parametrize('status', [400, 401, 403, 302])
def test_permanent_errors_are_redacted(status):
    result = response(status, {'ok': False, 'description': 'SECRET-TEST-TOKEN'})
    with mock.patch('requests.post', return_value=result):
        with pytest.raises(PermanentAlertException) as error:
            sender().alert([{}])
    assert 'SECRET-TEST-TOKEN' not in str(error.value)


def test_server_error_is_retryable():
    with mock.patch('requests.post', return_value=response(503)):
        with pytest.raises(RetryableAlertException):
            sender().alert([{}])


def test_long_html_is_not_cut_mid_tag_or_entity():
    with mock.patch('requests.post', return_value=response()) as post:
        sender(alert_text='<pre>' + '&lt;broken&gt;' * 1000 + '</pre>').alert([{}])
    payload = json.loads(post.call_args.kwargs['data'])
    assert 'parse_mode' not in payload
    assert len(payload['text']) <= 4096
    assert '<broken>' in payload['text']


def test_simultaneous_rules_share_one_chat_budget():
    limiter = TelegramLimiter()
    key = limiter.bot_key('api.telegram.org', 'dummy')

    def reserve(_):
        try:
            limiter.reserve(key, '-1', .05, 3.1)
            return True
        except RetryableAlertException:
            return False

    with ThreadPoolExecutor(max_workers=16) as executor:
        assert sum(executor.map(reserve, range(32))) == 1


@pytest.mark.parametrize('name,value', [
    ('telegram_connect_timeout', 0), ('telegram_read_timeout', -1),
    ('telegram_chat_interval', 'bad'), ('telegram_retry_backoff', float('nan')),
])
def test_invalid_delivery_settings_fail_early(name, value):
    from elastalert.util import EAException
    with pytest.raises(EAException):
        sender(**{name: value})


def test_retry_deadline_is_persisted_without_resetting_alert_age(ea):
    alert = mock.Mock()
    alert.alert.side_effect = RetryableAlertException('deferred', 43)
    rule = ea.rules[0]
    rule['alert'] = [alert]
    original_time = ts_now() - datetime.timedelta(minutes=10)
    assert ea.send_alert([{'@timestamp': dt_to_ts(ts_now())}], rule, alert_time=original_time)
    body = ea.writeback_es.index.call_args.kwargs['body']
    assert body['alert_sent'] is False
    assert body['alert_time'] == dt_to_ts(original_time)
    assert ts_to_dt(body['retry_at']) > ts_now() + datetime.timedelta(seconds=40)


def pending_document(ea, **overrides):
    source = dict(rule_name=ea.rules[0]['name'], alert_time=dt_to_ts(ts_now() - datetime.timedelta(minutes=1)),
                  match_body={'@timestamp': dt_to_ts(ts_now())})
    source.update(overrides)
    return {'_id': 'pending-1', '_source': source}


def test_pending_retry_is_not_sent_before_deadline(ea):
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(
        ea, retry_at=dt_to_ts(ts_now() + datetime.timedelta(minutes=1)))])
    ea.alert = mock.Mock()
    ea.send_pending_alerts()
    ea.alert.assert_not_called()


def test_pending_network_send_does_not_hold_aggregate_lock(ea):
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(ea)])
    ea.get_aggregated_matches = mock.Mock(return_value=[])

    def send(*args, **kwargs):
        assert ea.alert_lock.acquire(blocking=False), 'Telegram network call holds aggregate lock'
        ea.alert_lock.release()
        return True

    ea.alert = mock.Mock(side_effect=send)
    with mock.patch('elastalert.elastalert.elasticsearch_client'):
        ea.send_pending_alerts()
    ea.alert.assert_called_once()


def test_failed_retry_writeback_keeps_original_pending_alert(ea):
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(ea)])
    ea.get_aggregated_matches = mock.Mock(return_value=[])
    ea.alert = mock.Mock(return_value=False)
    with mock.patch('elastalert.elastalert.elasticsearch_client'):
        ea.send_pending_alerts()
    ea.writeback_es.delete_by_query.assert_not_called()
    ea.get_aggregated_matches.assert_called_once_with('pending-1', delete=False, include_ids=True)


def test_permanent_failure_stays_visible_without_automatic_retry(ea):
    alert = mock.Mock()
    alert.alert.side_effect = PermanentAlertException('Telegram rejected 400')
    ea.rules[0]['alert'] = [alert]
    ea.send_alert([{'@timestamp': dt_to_ts(ts_now())}], ea.rules[0])
    body = ea.writeback_es.index.call_args.kwargs['body']
    assert body['alert_sent'] is False
    assert body['delivery_failed_permanently'] is True


def test_pending_query_filters_cooldowns_before_batch_limit(ea):
    ea.writeback_es.search.return_value = {'hits': {'hits': []}}
    ea.find_recent_pending_alerts(datetime.timedelta(hours=1))
    query = ea.writeback_es.search.call_args.kwargs['body']['query']['bool']
    assert {'term': {'delivery_failed_permanently': True}} in query['must_not']
    due = query['filter'][1]['bool']
    assert due['minimum_should_match'] == 1
    assert 'retry_at' in due['should'][1]['range']


def test_aggregate_children_survive_failed_retry_persistence(ea):
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(ea)])
    ea.get_aggregated_matches = mock.Mock(return_value=[{
        '_id': 'child-1', '_source': {'match_body': {'@timestamp': dt_to_ts(ts_now())}},
    }])
    ea.alert = mock.Mock(return_value=False)
    with mock.patch('elastalert.elastalert.elasticsearch_client'):
        ea.send_pending_alerts()
    ea.writeback_es.delete_by_query.assert_not_called()


def test_full_aggregate_page_keeps_parent_for_remaining_children(ea):
    ea.max_aggregation = 1
    ea.writeback_es.update = mock.Mock()
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(ea)])
    ea.get_aggregated_matches = mock.Mock(return_value=[{
        '_id': 'child-1', '_source': {'match_body': {'@timestamp': dt_to_ts(ts_now())}},
    }])
    ea.alert = mock.Mock(return_value=True)
    with mock.patch('elastalert.elastalert.elasticsearch_client'):
        ea.send_pending_alerts()
    deleted = [call.kwargs['body']['query']['term']['_id']
               for call in ea.writeback_es.delete_by_query.call_args_list]
    assert deleted == ['child-1']


def test_completed_aggregate_removes_only_consumed_documents(ea):
    ea.max_aggregation = 10
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(ea)])
    ea.get_aggregated_matches = mock.Mock(return_value=[{
        '_id': 'child-1', '_source': {'match_body': {'@timestamp': dt_to_ts(ts_now())}},
    }])
    ea.alert = mock.Mock(return_value=True)
    with mock.patch('elastalert.elastalert.elasticsearch_client'):
        ea.send_pending_alerts()
    deleted = [call.kwargs['body']['query']['term']['_id']
               for call in ea.writeback_es.delete_by_query.call_args_list]
    assert deleted == ['child-1', 'pending-1']


def test_in_memory_batch_network_send_does_not_hold_lock(ea):
    rule = ea.rules[0]
    rule['agg_matches'] = [{'@timestamp': dt_to_ts(ts_now())}]
    rule['aggregate_alert_time'] = {None: ts_now() - datetime.timedelta(seconds=1)}
    ea.find_recent_pending_alerts = mock.Mock(return_value=[])

    def send(*args, **kwargs):
        assert ea.alert_lock.acquire(blocking=False)
        ea.alert_lock.release()
        return False

    ea.alert = mock.Mock(side_effect=send)
    ea.send_pending_alerts()
    ea.alert.assert_called_once()
    assert len(rule['agg_matches']) == 1  # writeback failure restores the batch


@pytest.mark.parametrize('option,value', [
    ('delivery_retry_interval', 0), ('delivery_retry_interval', float('inf')),
    ('delivery_retry_interval', True), ('delivery_retry_batch_size', -1),
    ('delivery_retry_batch_size', 1.5), ('delivery_retry_batch_size', '100'),
])
def test_invalid_queue_settings_fail_before_startup(option, value):
    from elastalert.config import load_conf
    from elastalert.util import EAException
    args = mock.Mock(config=str(Path(__file__).with_name('example.config.yaml')), rule=None,
                     debug=False, verbose=False, es_debug_trace=None)
    with pytest.raises(EAException, match=option):
        load_conf(args, overrides={option: value})


def test_stage_pending_uses_real_search_wrapper(ea):
    from elastalert import ElasticSearchClient
    client = object.__new__(ElasticSearchClient)
    client.transport = mock.Mock()
    client.transport.perform_request.return_value = {'hits': {'hits': []}}
    ea.writeback_es = client
    ea.handle_pending_alerts()
    call = client.transport.perform_request.call_args
    assert call.args[1] == '/wb/_search'
    assert isinstance(call.kwargs['body']['query']['bool']['filter'], list)


@pytest.mark.parametrize('body', [b'<html>login</html>', b'{}', b'[]', b''])
def test_proxy_200_is_not_confirmation(body):
    resp = response()
    resp._content = body
    with mock.patch('requests.post', return_value=resp), pytest.raises(RetryableAlertException):
        sender().alert([{}])


@pytest.mark.parametrize('code', [408, 425])
def test_transient_http_failures(code):
    with mock.patch('requests.post', return_value=response(code)), pytest.raises(RetryableAlertException):
        sender().alert([{}])


def test_failed_channel_retried_in_isolation(ea):
    telegram, slack = mock.Mock(), mock.Mock()
    rule = ea.rules[0]
    rule['alert'] = [telegram, slack]
    telegram.alert.side_effect = RetryableAlertException('429', 40)
    ea.send_alert([{}], rule)
    doc = ea.writeback_es.index.call_args.kwargs['body']
    assert not doc['alert_sent'] and 'retry_at' in doc
    telegram.alert.side_effect = None
    ea.send_alert([{}], rule, retried=True, pending={'_source': doc})
    assert telegram.alert.call_count == 2 and slack.alert.call_count == 1


@pytest.fixture
def queued(ea, tmp_path):
    from elastalert.outbox import Outbox
    ea.outbox = Outbox(str(tmp_path / 'delivery.db'))
    ea.rules[0]['alert'] = [sender(alert_text='{0}', alert_text_args=['text'])]
    return ea


def test_fifo_restart_and_cooldown(queued):
    from elastalert.outbox import Outbox
    ea = queued
    with mock.patch('requests.post', side_effect=[
            response(429, {'parameters': {'retry_after': 44}}), response(), response()]) as post:
        ea.send_alert([{'text': 'older'}], ea.rules[0])
        ea.outbox.drain(ea)
        ea.outbox = Outbox(ea.outbox.path)
        telegram_limiter.bot_due.clear()
        telegram_limiter.chat_due.clear()
        ea.send_alert([{'text': 'newer'}], ea.rules[0])
        ea.outbox.drain(ea)
        assert post.call_count == 1
        with mock.patch('elastalert.outbox.time.time', return_value=2**32):
            ea.outbox.drain(ea)
        assert 'older' in json.loads(post.call_args.kwargs['data'])['text']
        with mock.patch('elastalert.outbox.time.time', return_value=2**32+5):
            telegram_limiter.bot_due.clear()
            telegram_limiter.chat_due.clear()
            ea.outbox.drain(ea)
        assert 'newer' in json.loads(post.call_args.kwargs['data'])['text']
        first = ea.writeback_es.index.call_args_list[0].kwargs['body']
        assert first['retry_count'] == 1 and '429' in first['last_error']


def test_ack_survives_failed_es_write_and_restart(queued):
    from elastalert.outbox import Outbox
    from elasticsearch.exceptions import ElasticsearchException
    ea = queued
    ea.writeback_es.index.side_effect = ElasticsearchException('down')
    ea.send_alert([{'text': 'test'}], ea.rules[0])
    with mock.patch('requests.post', return_value=response()) as post:
        ea.outbox.drain(ea)
        ea.outbox = Outbox(ea.outbox.path)
        with mock.patch('elastalert.outbox.time.time', return_value=2**32):
            ea.outbox.drain(ea)
        ea.writeback_es.index.side_effect = None
        with mock.patch('elastalert.outbox.time.time', return_value=2**32+60):
            ea.outbox.drain(ea)
        post.assert_called_once()
        assert ea.writeback_es.index.call_count == 2
        assert len({c.kwargs['id'] for c in ea.writeback_es.index.call_args_list}) == 1


def test_429_does_not_stop_different_chat():
    with mock.patch('requests.post', side_effect=[response(429), response()]):
        with mock.patch('elastalert.telegram_limiter.time.monotonic', return_value=10):
            with pytest.raises(RetryableAlertException):
                sender().alert([{}])
        with mock.patch('elastalert.telegram_limiter.time.monotonic', return_value=11):
            sender(telegram_room_id='other').alert([{}])


def test_next_aggregate_page_omits_parent(ea):
    ea.find_recent_pending_alerts = mock.Mock(return_value=[pending_document(ea, delivery_page=1)])
    ea.get_aggregated_matches = mock.Mock(return_value=[{'_id': 'c', '_source': {'match_body': {'child': 1}}}])
    ea.alert = mock.Mock(return_value=True)
    ea.send_pending_alerts()
    assert ea.alert.call_args.args[0] == [{'child': 1}]
