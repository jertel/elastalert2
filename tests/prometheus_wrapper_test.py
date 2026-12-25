import datetime
from unittest import mock

import pytest
from elasticsearch.exceptions import ElasticsearchException
from prometheus_client import CollectorRegistry
from prometheus_client import generate_latest

from elastalert import eql
from elastalert import esql
from elastalert.prometheus_wrapper import PrometheusWrapper
from elastalert.prometheus_wrapper import SilenceCollector
from elastalert.util import ts_now


def in_hours(hours):
    return ts_now() + datetime.timedelta(hours=hours)


def search_result(timed_out=False, failed=0, **silences):
    """ What the silence index answers: for each silenced rule, the latest end in milliseconds """
    buckets = [{'key': name + '._silence', 'until': {'value': until.timestamp() * 1000}} for name, until in silences.items()]
    return {'timed_out': timed_out, '_shards': {'failed': failed}, 'aggregations': {'rules': {'buckets': buckets}}}


def load(ea, **silences):
    ea.writeback_es.search.return_value = search_result(**silences)
    collector = SilenceCollector(ea)
    collector.load()
    return collector


def scrape(collector):
    """ Scrapes the metric and returns its value for each rule name """
    metric, = collector.collect()
    return {sample.labels['rule_name']: sample.value for sample in metric.samples}


def test_silence_in_the_index_is_reported(ea):
    until = in_hours(2)
    assert scrape(load(ea, anytest=until)) == {'anytest': pytest.approx(until.timestamp())}


def test_only_running_whole_rule_silences_are_asked_for(ea):
    ea.rules.append(dict(ea.rules[0]))  # A rule name loaded twice is asked for once
    load(ea)
    body = ea.writeback_es.search.call_args.kwargs['body']
    names, still_running = body['query']['bool']['must']
    assert names == {'terms': {'rule_name': ['anytest._silence']}}
    assert list(still_running['range']['until']) == ['gt']
    # The real client inspects every body for EQL and ES|QL, which the mock does not
    assert eql.format_request(body) is None and esql.format_request(body) is None


def test_rule_that_is_not_silenced_is_not_reported(ea):
    assert scrape(load(ea)) == {}


def test_silence_that_ended_after_it_was_read_is_not_reported(ea):
    assert scrape(load(ea, anytest=in_hours(-1))) == {}


def test_next_read_replaces_the_last_one(ea):
    collector = load(ea, anytest=in_hours(2))
    ea.writeback_es.search.return_value = search_result()
    assert collector.load() is True
    assert scrape(collector) == {}


@pytest.mark.parametrize('failure', [ElasticsearchException('down'), search_result(timed_out=True), search_result(failed=1)])
def test_failed_read_keeps_the_last_result(ea, failure):
    collector = load(ea, anytest=in_hours(2))
    ea.writeback_es.search.side_effect = [failure]
    assert collector.load() is False
    assert list(scrape(collector)) == ['anytest']


def test_nothing_is_searched_without_rules(ea):
    ea.rules = []
    assert SilenceCollector(ea).load() is True
    ea.writeback_es.search.assert_not_called()


def test_silences_are_read_every_run_every(ea):
    collector = SilenceCollector(ea)
    with mock.patch.object(collector, 'load', return_value=True) as read, \
            mock.patch('time.sleep', side_effect=[None, SystemExit]) as sleep:
        with pytest.raises(SystemExit):
            collector.keep_loading()
    assert read.call_count == 2
    sleep.assert_called_with(ea.run_every.total_seconds())


@pytest.mark.parametrize('run_every, retry', [(300, 5), (1, 1)])
def test_reads_are_retried_soon_until_one_works(ea, run_every, retry):
    ea.run_every = datetime.timedelta(seconds=run_every)
    collector = SilenceCollector(ea)
    with mock.patch.object(collector, 'load', side_effect=[False, False, True, False]), \
            mock.patch('time.sleep', side_effect=[None, None, None, SystemExit]) as sleep:
        with pytest.raises(SystemExit):
            collector.keep_loading()
    # A later failure waits for run_every: the last result is still there to report
    assert sleep.call_args_list == [mock.call(retry), mock.call(retry), mock.call(run_every), mock.call(run_every)]


def test_wrapper_reads_and_exposes_silences(ea):
    ea.prometheus_port, ea.prometheus_addr = 9979, '127.0.0.1'
    registry = CollectorRegistry()
    with mock.patch('prometheus_client.Counter'), mock.patch('prometheus_client.REGISTRY', registry):
        wrapper = PrometheusWrapper(ea)
    with mock.patch('prometheus_client.start_http_server'), mock.patch('threading.Thread') as thread:
        wrapper.start()
    thread.assert_called_once_with(target=wrapper.silence_collector.keep_loading, daemon=True)
    thread.return_value.start.assert_called_once_with()

    ea.writeback_es.search.return_value = search_result(anytest=in_hours(2))
    wrapper.silence_collector.load()
    assert b'elastalert_rule_silenced_until{rule_name="anytest"}' in generate_latest(registry)
