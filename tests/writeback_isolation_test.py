"""Audit failures are independent of Telegram delivery. All ES calls are mocked."""
import json
from types import SimpleNamespace
from unittest import mock

import pytest
from elasticsearch.exceptions import ConnectionError, RequestError
from elastalert.outbox import Outbox


@pytest.fixture
def audit(tmp_path):
    box = Outbox(str(tmp_path / 'outbox.sqlite3'))
    db = box.connect()
    for name in ('A', 'B'):
        db.execute("""INSERT INTO jobs(id, route, rule, created, payload, documents,
                     status, due, attempts, last_attempt_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                   (name, name, 'rule', 0, '{}', json.dumps([{'rule_name': 'rule'}]),
                    'sent', 0, 1, '2026-01-01T00:00:00Z'))
    db.execute("""INSERT INTO jobs(id, route, rule, created, payload, documents, status, due)
                  VALUES('pending', 'C', 'rule', 0, '{}', '[]', 'pending', 7)""")
    db.commit()
    client = mock.Mock()
    client.resolve_writeback_index.return_value = 'wb'
    runner = SimpleNamespace(writeback_es=client, writeback_index='wb')
    yield box, db, runner
    db.close()


@pytest.mark.parametrize('error', ['mapper_parsing_exception', 'document_parsing_exception', 'strict_dynamic_mapping_exception'])
def test_mapping_failure_does_not_block_other_routes(audit, error):
    box, db, runner = audit
    attempts = []
    def write(**kwargs):
        attempts.append(kwargs['id'])
        if kwargs['id'] == 'A-0':
            raise RequestError(400, error, {})
    runner.writeback_es.index.side_effect = write
    for now in (100, 131, 162):
        with mock.patch('elastalert.outbox.time.time', return_value=now):
            box.flush(db, runner, 100)
    assert attempts == ['A-0', 'B-0', 'A-0', 'A-0']
    rows = [tuple(row) for row in db.execute('SELECT id,status,due FROM jobs ORDER BY seq')]
    assert rows == [('A', 'sent', 192), ('pending', 'pending', 7)]
    runner.writeback_es.index.side_effect = None
    with mock.patch('elastalert.outbox.time.time', return_value=193):
        box.flush(db, runner, 100)
    assert runner.writeback_es.index.call_args.kwargs['id'] == 'A-0'
    assert [row['id'] for row in db.execute('SELECT id FROM jobs')] == ['pending']


@pytest.mark.parametrize('error', [ConnectionError('N/A', 'down', {}),
                                   RequestError(400, 'search_phase_execution_exception', {})])
def test_outage_keeps_shared_backoff_and_recovers(audit, error):
    box, db, runner = audit
    runner.writeback_es.index.side_effect = error
    with mock.patch('elastalert.outbox.time.time', return_value=100):
        box.flush(db, runner, 100)
    assert runner.writeback_es.index.call_count == 1
    assert [tuple(row) for row in db.execute('SELECT id,due FROM jobs ORDER BY seq')] == [
        ('A', 130), ('B', 130), ('pending', 7)]
    runner.writeback_es.index.side_effect = None
    with mock.patch('elastalert.outbox.time.time', return_value=129):
        box.flush(db, runner, 100)
    assert runner.writeback_es.index.call_count == 1
    with mock.patch('elastalert.outbox.time.time', return_value=131):
        box.flush(db, runner, 100)
    assert [c.kwargs['id'] for c in runner.writeback_es.index.call_args_list] == ['A-0', 'A-0', 'B-0']
    assert [row['id'] for row in db.execute('SELECT id FROM jobs')] == ['pending']
