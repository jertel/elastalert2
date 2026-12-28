import json
import logging
import pytest
import requests

from unittest import mock

from jsonschema.exceptions import ValidationError
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import ReadTimeout

from elastalert.alerters.arabybot import ArabyBotAlerter
from elastalert.loaders import FileRulesLoader
from elastalert.util import dt_to_ts, EAException, ts_now

SEND_KEY = 'abk_test'
NUMBER = '12025550199'
OTHER_NUMBER = '12025550123'
URL = 'https://app.arabybot.com/api/v1/messages'


def make_rule(**options):
    rule = {
        'name': 'Test ArabyBot Rule',
        'type': 'any',
        'arabybot_send_key': SEND_KEY,
        'arabybot_to': NUMBER,
        'alert': []
    }
    rule.update(options)
    rules_loader = FileRulesLoader({})
    rules_loader.load_modules(rule)
    return rule


def make_alerter(alert_time=None, **options):
    alert = ArabyBotAlerter(make_rule(**options))
    alert.pipeline = {'alert_time': alert_time if alert_time is not None else ts_now()}
    return alert


def make_response(status_code=200, body=None):
    response = requests.Response()
    response.status_code = status_code
    response.url = URL
    response._content = json.dumps({'success': True, 'id': 513} if body is None else body).encode()
    return response


def make_match():
    return {'@timestamp': '2026-12-27T10:00:00', 'somefield': 'foobarbaz'}


def schema_rule(**options):
    rule = {
        'name': 'Test ArabyBot Rule',
        'type': 'any',
        'index': 'test',
        'alert': ['arabybot'],
        'arabybot_send_key': SEND_KEY,
        'arabybot_to': NUMBER
    }
    rule.update(options)
    return rule


def test_arabybot_text(caplog):
    caplog.set_level(logging.INFO)
    alert = make_alerter()
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])

    mock_post.assert_called_once_with(
        URL + '/text',
        json={
            'to': NUMBER,
            'reference': mock.ANY,
            'text': 'Test ArabyBot Rule\n\n@timestamp: 2026-12-27T10:00:00\nsomefield: foobarbaz'
        },
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer abk_test'
        },
        proxies=None,
        timeout=10,
        allow_redirects=False
    )
    assert ('elastalert', logging.INFO, "Alert 'Test ArabyBot Rule' sent to ArabyBot") == caplog.record_tuples[0]


def test_arabybot_template():
    alert = make_alerter(arabybot_template='server_alert', arabybot_template_language='ar', arabybot_from=OTHER_NUMBER)
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])

    assert mock_post.call_args[0][0] == URL + '/template'
    assert mock_post.call_args[1]['json'] == {
        'to': NUMBER,
        'from': OTHER_NUMBER,
        'reference': mock.ANY,
        'template': 'server_alert',
        'language': 'ar',
        'variables': ['Test ArabyBot Rule; @timestamp: 2026-12-27T10:00:00; somefield: foobarbaz']
    }


def test_arabybot_template_language_defaults_to_english():
    alert = make_alerter(arabybot_template='server_alert')
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])
    assert mock_post.call_args[1]['json']['language'] == 'en'


def test_arabybot_template_variable_has_no_line_breaks_tabs_or_runs_of_spaces():
    alert = make_alerter(arabybot_template='server_alert', alert_text='disk  full\t95%\r\n\r\n   on  web1\n',
                         alert_text_type='alert_text_only')
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])
    assert mock_post.call_args[1]['json']['variables'] == ['disk full 95%; on web1']


@pytest.mark.parametrize('options, length, sent', [
    ({}, 4096, 4096),
    ({}, 4097, 4096),
    ({'arabybot_max_length': 100}, 5000, 100),
    ({'arabybot_template': 'server_alert'}, 800, 800),
    ({'arabybot_template': 'server_alert'}, 801, 800),
    ({'arabybot_template': 'server_alert', 'arabybot_max_length': 200}, 801, 200),
])
def test_arabybot_crops_long_alerts(options, length, sent):
    alert = make_alerter(alert_text='x' * length, alert_text_type='alert_text_only', **options)
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])

    payload = mock_post.call_args[1]['json']
    text = payload['variables'][0] if 'template' in payload else payload['text']
    assert len(text) == sent
    assert text.endswith(' (message cropped)') == (length > sent)


def test_arabybot_max_length_shorter_than_the_crop_note():
    alert = make_alerter(arabybot_max_length=10, alert_text='x' * 50, alert_text_type='alert_text_only')
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])
    assert mock_post.call_args[1]['json']['text'] == 'x' * 10


def test_arabybot_several_numbers():
    alert = make_alerter(arabybot_to=[NUMBER, OTHER_NUMBER])
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])

    payloads = [call[1]['json'] for call in mock_post.call_args_list]
    assert [payload['to'] for payload in payloads] == [NUMBER, OTHER_NUMBER]
    assert payloads[0]['reference'] != payloads[1]['reference']


def test_arabybot_one_failing_number_does_not_stop_the_others():
    alert = make_alerter(arabybot_to=[NUMBER, OTHER_NUMBER])
    refused = make_response(422, {'success': False, 'error_code': 'BAD_PHONE'})
    with mock.patch('requests.post', side_effect=[refused, make_response()]) as mock_post:
        with pytest.raises(EAException) as ea:
            alert.alert([make_match()])

    assert mock_post.call_count == 2
    assert 'Error posting ArabyBot alert to 1 of 2 numbers' in str(ea.value)
    assert 'BAD_PHONE' in str(ea.value)


def test_arabybot_does_not_follow_a_redirect():
    alert = make_alerter()
    with mock.patch('requests.post', return_value=make_response(302, {})):
        with pytest.raises(EAException) as ea:
            alert.alert([make_match()])
    assert 'the API did not accept the message (HTTP 302)' in str(ea.value)


def test_arabybot_unconfirmed_message_is_not_sent_again():
    alert = make_alerter()
    unconfirmed = make_response(202, {'success': False, 'error_code': 'UNCERTAIN'})
    with mock.patch('requests.post', return_value=unconfirmed) as mock_post:
        alert.alert([make_match()])
    assert mock_post.call_count == 1


@pytest.mark.parametrize('error', [RequestsConnectionError('no route to host'), ReadTimeout('timed out')])
def test_arabybot_connection_errors(error):
    alert = make_alerter()
    with mock.patch('requests.post', side_effect=error):
        with pytest.raises(EAException) as ea:
            alert.alert([make_match()])
    assert 'Error posting ArabyBot alert to 1 of 1 numbers: %s' % error in str(ea.value)


def test_arabybot_proxy_and_timeout():
    alert = make_alerter(arabybot_proxy='proxy.example.com:3128', arabybot_timeout=30)
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])
    assert mock_post.call_args[1]['proxies'] == {'https': 'proxy.example.com:3128'}
    assert mock_post.call_args[1]['timeout'] == 30


def get_reference(alert_time, match=None, **options):
    alert = make_alerter(alert_time=alert_time, **options)
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([match or make_match()])
    return mock_post.call_args[1]['json'].get('reference')


def test_arabybot_reference_is_the_same_for_a_retry():
    first_time = ts_now()
    reference = get_reference(first_time)
    # ElastAlert reads the alert back from Elasticsearch, with its time as a string
    assert get_reference(dt_to_ts(first_time)) == reference
    assert get_reference(first_time.isoformat()) == reference
    assert len(reference) <= 100


def test_arabybot_reference_differs_between_alerts():
    first_time = '2026-12-27T10:00:00Z'
    reference = get_reference(first_time)
    assert get_reference('2026-12-27T10:00:01Z') != reference
    assert get_reference(first_time, name='Another rule') != reference
    assert get_reference(first_time, arabybot_to=OTHER_NUMBER) != reference


def test_arabybot_reference_differs_between_aggregated_groups():
    options = {'aggregation_key': 'somefield'}
    first_time = '2026-12-27T10:00:00Z'
    reference = get_reference(first_time, **options)
    assert get_reference(first_time, {'somefield': 'other'}, **options) != reference
    assert get_reference(first_time, {'@timestamp': 'x'}, **options) != reference


def test_arabybot_no_reference_without_an_alert_time():
    alert = ArabyBotAlerter(make_rule())
    with mock.patch('requests.post', return_value=make_response()) as mock_post:
        alert.alert([make_match()])
    assert 'reference' not in mock_post.call_args[1]['json']


def test_arabybot_get_info():
    assert make_alerter().get_info() == {'type': 'arabybot'}


@pytest.mark.parametrize('missing', ['arabybot_send_key', 'arabybot_to'])
def test_arabybot_required_options(missing):
    rule = make_rule()
    rule.pop(missing)
    with pytest.raises(EAException) as ea:
        FileRulesLoader({}).load_alerts(rule, ['arabybot'])
    assert 'Missing required option(s): %s' % missing in str(ea.value)


def test_arabybot_loads_by_name():
    alerters = FileRulesLoader({}).load_alerts(make_rule(), ['arabybot'])
    assert len(alerters) == 1
    assert isinstance(alerters[0], ArabyBotAlerter)


@pytest.mark.parametrize('options', [
    {},
    {'arabybot_to': [NUMBER, OTHER_NUMBER]},
    {'arabybot_from': OTHER_NUMBER, 'arabybot_template': 'server_alert', 'arabybot_template_language': 'ar'},
    {'arabybot_max_length': 500, 'arabybot_proxy': 'proxy.example.com:3128', 'arabybot_timeout': 30},
])
def test_arabybot_schema_accepts(options):
    FileRulesLoader({}).rule_schema.validate(schema_rule(**options))


@pytest.mark.parametrize('options', [
    {'arabybot_to': 12025550199},
    {'arabybot_send_key': 5},
    {'arabybot_max_length': 0},
    {'arabybot_timeout': 'soon'},
])
def test_arabybot_schema_refuses(options):
    with pytest.raises(ValidationError):
        FileRulesLoader({}).rule_schema.validate(schema_rule(**options))
