import datetime
from unittest import mock

from prometheus_client import CollectorRegistry
from prometheus_client import generate_latest

from elastalert.prometheus_wrapper import PrometheusWrapper
from elastalert.prometheus_wrapper import SilenceCollector
from elastalert.util import ts_now


def silenced_rules(ea):
    """ Scrapes the metric and returns its value for each rule name """
    metric, = SilenceCollector(ea).collect()
    return [(sample.labels['rule_name'], sample.value) for sample in metric.samples]


def test_silenced_rule_is_reported(ea):
    until = ts_now() + datetime.timedelta(hours=2)
    ea.silence_cache['anytest._silence'] = (until, 0)
    assert silenced_rules(ea) == [('anytest', until.timestamp())]


def test_rule_that_is_not_silenced_is_not_reported(ea):
    assert silenced_rules(ea) == []
    ea.silence_cache['anytest._silence'] = (ts_now() - datetime.timedelta(seconds=1), 0)
    assert silenced_rules(ea) == []


def test_realert_and_query_key_value_are_not_reported(ea):
    ea.silence_cache['anytest'] = ea.silence_cache['anytest.some-user'] = (ts_now() + datetime.timedelta(hours=2), 0)
    assert silenced_rules(ea) == []


def test_rule_name_loaded_twice_is_reported_once(ea):
    # Prometheus rejects the whole scrape if a sample is repeated
    ea.rules.append(dict(ea.rules[0]))
    ea.silence_cache['anytest._silence'] = (ts_now() + datetime.timedelta(hours=2), 0)
    assert len(silenced_rules(ea)) == 1


def test_wrapper_exposes_silenced_rules(ea):
    ea.prometheus_port, ea.prometheus_addr = 9979, '127.0.0.1'
    ea.silence_cache['anytest._silence'] = (ts_now() + datetime.timedelta(hours=2), 0)
    registry = CollectorRegistry()
    with mock.patch('prometheus_client.Counter'), mock.patch('prometheus_client.REGISTRY', registry):
        PrometheusWrapper(ea)
    assert b'elastalert_rule_silenced_until{rule_name="anytest"}' in generate_latest(registry)
