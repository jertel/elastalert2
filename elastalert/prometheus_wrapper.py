import threading
import time

import prometheus_client
from prometheus_client.core import GaugeMetricFamily

from elastalert.util import dt_to_ts
from elastalert.util import elastalert_logger
from elastalert.util import ts_now


class PrometheusWrapper:
    """ Exposes ElastAlert metrics on a Prometheus metrics endpoint.
        Wraps ElastAlerter run_rule and writeback to collect metrics. """

    def __init__(self, client):
        self.prometheus_port = client.prometheus_port
        self.prometheus_addr = client.prometheus_addr
        self.run_rule = client.run_rule
        self.writeback = client.writeback

        client.run_rule = self.metrics_run_rule
        client.writeback = self.metrics_writeback

        # initialize prometheus metrics to be exposed
        self.prom_scrapes = prometheus_client.Counter('elastalert_scrapes', 'Number of scrapes for rule', ['rule_name'])
        self.prom_hits = prometheus_client.Counter('elastalert_hits', 'Number of hits for rule', ['rule_name'])
        self.prom_matches = prometheus_client.Counter('elastalert_matches', 'Number of matches for rule', ['rule_name'])
        self.prom_time_taken = prometheus_client.Counter('elastalert_time_taken', 'Time taken to evaluate rule', ['rule_name'])
        self.prom_alerts_sent = prometheus_client.Counter('elastalert_alerts_sent', 'Number of alerts sent for rule', ['rule_name'])
        self.prom_alerts_not_sent = prometheus_client.Counter('elastalert_alerts_not_sent', 'Number of alerts not sent', ['rule_name'])
        self.prom_errors = prometheus_client.Counter('elastalert_errors', 'Number of errors for rule')
        self.prom_alerts_silenced = prometheus_client.Counter('elastalert_alerts_silenced', 'Number of silenced alerts', ['rule_name'])
        self.silence_collector = SilenceCollector(client)
        prometheus_client.REGISTRY.register(self.silence_collector)

    def start(self):
        prometheus_client.start_http_server(port=self.prometheus_port, addr=self.prometheus_addr)
        threading.Thread(target=self.silence_collector.keep_loading, daemon=True).start()

    def metrics_run_rule(self, rule, endtime, starttime=None):
        """ Increment counter every time rule is run """
        result = None
        try:
            self.prom_scrapes.labels(rule['name']).inc()
        finally:
            result = self.run_rule(rule, endtime, starttime)
        return result

    def metrics_writeback(self, doc_type, body, rule=None, match_body=None):
        """ Update various prometheus metrics accoording to the doc_type """

        res = self.writeback(doc_type, body, rule, match_body)
        try:
            if doc_type == 'elastalert_status':
                self.prom_hits.labels(body['rule_name']).inc(int(body['hits']))
                self.prom_matches.labels(body['rule_name']).inc(int(body['matches']))
                self.prom_time_taken.labels(body['rule_name']).inc(float(body['time_taken']))
            elif doc_type == 'elastalert':
                if body['alert_sent']:
                    self.prom_alerts_sent.labels(body['rule_name']).inc()
                else:
                    self.prom_alerts_not_sent.labels(body['rule_name']).inc()
            elif doc_type == 'elastalert_error':
                self.prom_errors.inc()
            elif doc_type == 'silence':
                self.prom_alerts_silenced.labels(body['rule_name']).inc()
        finally:
            pass
        return res


class SilenceCollector:
    """ Reports when each rule's --silence ends, as read from the silence index every run_every.

    The silence cache in memory is not enough: it is empty after a restart, and a silence is only looked up when a
    match needs it. --silence_qk_value silences are not reported, as the index cannot tell them from realert's. """

    def __init__(self, client):
        self.client = client
        # Rule name to Unix time. load() replaces the whole dict, so a scrape never sees half of one
        self.silenced_until = {}

    def keep_loading(self):
        loaded = False
        while True:
            loaded = self.load() or loaded
            interval = self.client.run_every.total_seconds()
            # Until one read works the metric is empty, as if nothing were silenced, so try again soon
            time.sleep(interval if loaded else min(interval, 5))

    def load(self):
        """ Reads the latest silence end of all loaded rules in one search. If that fails, keeps the last result and
        returns False. """
        try:
            names = {rule['name'] + '._silence': rule['name'] for rule in self.client.rules}
            if not names:
                self.silenced_until = {}
                return True
            es = self.client.writeback_es
            res = es.search(
                index=es.resolve_writeback_index(self.client.writeback_index, 'silence'),
                size=0,
                # 'must', not 'filter': ElasticSearchClient.search reads a bool filter as a possible EQL or ES|QL query
                body={'query': {'bool': {'must': [{'terms': {'rule_name': list(names)}},
                                                  {'range': {'until': {'gt': dt_to_ts(ts_now())}}}]}},
                      'aggs': {'rules': {'terms': {'field': 'rule_name', 'size': len(names)},
                                         'aggs': {'until': {'max': {'field': 'until'}}}}}})
            if res['timed_out'] or res['_shards']['failed']:
                raise ValueError('the search returned a partial result')
            # A date comes back in milliseconds
            self.silenced_until = {names[bucket['key']]: bucket['until']['value'] / 1000
                                   for bucket in res['aggregations']['rules']['buckets']}
            return True
        except Exception as e:
            elastalert_logger.warning('Could not read silences for the Prometheus metric: %s' % e)
            return False

    def collect(self):
        metric = GaugeMetricFamily('elastalert_rule_silenced_until',
                                   "Unix time when a rule's --silence ends (partial: query key value silences are not included)",
                                   labels=['rule_name'])
        now = ts_now().timestamp()
        for name, until in self.silenced_until.items():
            if until > now:
                metric.add_metric([name], until)
        yield metric
