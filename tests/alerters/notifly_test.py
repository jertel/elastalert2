import json
import logging
import pytest

from unittest import mock

from requests import RequestException

from elastalert.alerters.notifly import NotiflyAlerter
from elastalert.loaders import FileRulesLoader
from elastalert.util import EAException

ACKNOWLEDGED = {'data': {'acknowledged': True, 'status': 'processed', 'transactionId': 'abc'}}


def test_notifly_alert(caplog):
    caplog.set_level(logging.INFO)
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    match = {
        '@timestamp': '2021-01-01T00:00:00',
        'somefield': 'foobarbaz'
    }
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.json.return_value = ACKNOWLEDGED
        alert.alert([match])

    expected_data = {
        'name': 'elastalert',
        'to': {'subscriberId': 'oncall'},
        'payload': {
            'title': 'Test Notifly Rule',
            'body': 'Test Notifly Rule\n\n@timestamp: 2021-01-01T00:00:00\nsomefield: foobarbaz\n'
        }
    }

    mock_post_request.assert_called_once_with(
        'https://api.notifly.io/v1/events/trigger',
        data=mock.ANY,
        headers={
            'content-type': 'application/json',
            'Authorization': 'ApiKey xxxxx'
        },
        proxies=None,
        timeout=10
    )
    assert expected_data == json.loads(mock_post_request.call_args_list[0][1]['data'])
    assert ('elastalert', logging.INFO, 'Alert sent to Notifly workflow elastalert') == caplog.record_tuples[0]


def test_notifly_alert_subject_and_options():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'alert_subject': 'Subject for {0}',
        'alert_subject_args': ['somefield'],
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'notifly_api_url': 'https://notifly.example.com/v1/',
        'notifly_payload': {'team': 'platform', 'title': 'ignored'},
        'notifly_proxy': 'https://proxy.example.com:8080',
        'notifly_timeout': 30,
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    match = {
        '@timestamp': '2021-01-01T00:00:00',
        'somefield': 'foobarbaz'
    }
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.json.return_value = ACKNOWLEDGED
        alert.alert([match])

    mock_post_request.assert_called_once_with(
        'https://notifly.example.com/v1/events/trigger',
        data=mock.ANY,
        headers=mock.ANY,
        proxies={'https': 'https://proxy.example.com:8080'},
        timeout=30
    )
    payload = json.loads(mock_post_request.call_args_list[0][1]['data'])['payload']
    assert payload['team'] == 'platform'
    assert payload['title'] == 'Subject for foobarbaz'


def test_notifly_alert_title_override():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'alert_subject': 'Subject',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'notifly_title': 'Custom title',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.json.return_value = ACKNOWLEDGED
        alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    payload = json.loads(mock_post_request.call_args_list[0][1]['data'])['payload']
    assert payload['title'] == 'Custom title'


def test_notifly_alert_not_acknowledged():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.json.return_value = {
            'data': {'acknowledged': False, 'status': 'trigger_not_active', 'error': ['workflow is paused', 'no subscriber']}
        }
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'Notifly did not accept the trigger: trigger_not_active workflow is paused, no subscriber' in str(ea.value)


def test_notifly_alert_acknowledged():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.json.return_value = {
            'data': {'acknowledged': True, 'status': 'processed', 'transactionId': 'abc'}
        }
        alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    mock_post_request.assert_called_once()


def test_notifly_alert_several_matches_one_trigger():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    matches = [
        {'@timestamp': '2021-01-01T00:00:00', 'somefield': 'first'},
        {'@timestamp': '2021-01-01T00:00:01', 'somefield': 'second'},
        {'@timestamp': '2021-01-01T00:00:02', 'somefield': 'third'}
    ]
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.json.return_value = ACKNOWLEDGED
        alert.alert(matches)

    mock_post_request.assert_called_once()
    body = json.loads(mock_post_request.call_args_list[0][1]['data'])['payload']['body']
    assert 'somefield: first' in body
    assert 'somefield: second' in body
    assert 'somefield: third' in body


def test_notifly_alert_response_not_json():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.status_code = 201
        mock_post_request.return_value.text = '<html>Bad gateway page from a proxy</html>'
        mock_post_request.return_value.json.side_effect = ValueError('not json')
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'Notifly did not confirm the trigger (HTTP 201)' in str(ea.value)
    assert '<html>Bad gateway page from a proxy</html>' in str(ea.value)


def test_notifly_alert_response_body_truncated():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.status_code = 200
        mock_post_request.return_value.text = 'a' * 200 + 'b' * 50
        mock_post_request.return_value.json.side_effect = ValueError('not json')
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'a' * 200 in str(ea.value)
    assert 'b' not in str(ea.value)


def test_notifly_alert_not_confirmed_no_acknowledged():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.status_code = 201
        mock_post_request.return_value.text = '{"data": {"status": "processed"}}'
        mock_post_request.return_value.json.return_value = {'data': {'status': 'processed'}}
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'Notifly did not confirm the trigger (HTTP 201)' in str(ea.value)
    assert '{"data": {"status": "processed"}}' in str(ea.value)


@pytest.mark.parametrize('body', [[], None, {'data': None}, {'data': []}, {}, {'data': {'acknowledged': 'true'}}])
def test_notifly_alert_response_unexpected_json(body):
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.status_code = 201
        mock_post_request.return_value.text = json.dumps(body)
        mock_post_request.return_value.json.return_value = body
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'Notifly did not confirm the trigger (HTTP 201)' in str(ea.value)


def test_notifly_alert_request_error():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.side_effect = RequestException('boom')
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'Error posting to Notifly: boom' in str(ea.value)


def test_notifly_alert_request_error_details():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)
    with mock.patch('requests.post') as mock_post_request:
        mock_post_request.return_value.raise_for_status.side_effect = RequestException(
            '422 Client Error', response=mock.Mock(text='{"error": "workflow_not_found"}'))
        with pytest.raises(EAException) as ea:
            alert.alert([{'@timestamp': '2021-01-01T00:00:00'}])

    assert 'Error posting to Notifly: 422 Client Error' in str(ea.value)
    assert 'workflow_not_found' in str(ea.value)


def test_notifly_required_options():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'alert': ['notifly']
    }
    rules_loader = FileRulesLoader({})
    with pytest.raises(EAException) as ea:
        rules_loader.load_modules(rule)

    assert 'Missing required option(s)' in str(ea.value)
    assert 'notifly_workflow' in str(ea.value)
    assert 'notifly_subscriber_id' in str(ea.value)


def test_notifly_get_info():
    rule = {
        'name': 'Test Notifly Rule',
        'type': 'any',
        'notifly_api_key': 'xxxxx',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'alert': []
    }
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    alert = NotiflyAlerter(rule)

    expected_data = {
        'type': 'notifly',
        'notifly_workflow': 'elastalert',
        'notifly_subscriber_id': 'oncall',
        'notifly_api_url': 'https://api.notifly.io/v1'
    }
    assert expected_data == alert.get_info()
