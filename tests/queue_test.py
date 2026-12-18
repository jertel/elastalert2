import sqlite3
from contextlib import closing
from datetime import timedelta
from unittest.mock import Mock

import pytest

from elastalert.alerters.telegram import TelegramAlerter
from elastalert.delivery import RetryableAlertException
from elastalert.outbox import Outbox, destination
from elastalert.queue_cli import main
from elastalert.util import EAException, ts_now


def make_sender(name, **options):
    return TelegramAlerter(dict(name=name, telegram_bot_token='dummy', telegram_room_id='123',
                                telegram_parse_mode='html', alert_text_type='alert_text_only',
                                alert_text='private-payload', **options))


@pytest.fixture
def queue(tmp_path):
    return Outbox(str(tmp_path / 'queue #1.sqlite3'))


def add(queue, sender, key, age=0):
    doc = {'rule_name': sender.rule['name'], 'alert_time': ts_now()-timedelta(seconds=age)}
    queue.enqueue(sender, [{}], [doc], key=key)


def rows(queue):
    with closing(queue.connect()) as db:
        return [tuple(row) for row in db.execute('SELECT id,status,in_flight FROM jobs ORDER BY seq')]


def cli(queue, *args):
    main(['--db', queue.path, *args])


def runner(*senders):
    return Mock(rules=[{'name': s.rule['name'], 'alert': [s]} for s in senders])


def test_upgrade_and_recover_abandoned_claim(tmp_path):
    path = str(tmp_path / 'old.db')
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TABLE jobs(seq INTEGER PRIMARY KEY, id TEXT UNIQUE, route TEXT,
                    rule TEXT, created REAL, payload TEXT, documents TEXT, status TEXT DEFAULT 'pending',
                    attempts INTEGER DEFAULT 0, last_error TEXT, last_attempt_at TEXT, due REAL DEFAULT 0)""")
        db.execute("INSERT INTO jobs(id,rule) VALUES('existing','test')")
    queue = Outbox(path)
    assert rows(queue) == [('existing', 'pending', 0)]
    with closing(queue.connect()) as db, db:
        db.execute('UPDATE jobs SET in_flight=1')
    assert rows(Outbox(path)) == [('existing', 'pending', 0)]


def test_status_config_read_only(queue, tmp_path, capsys):
    add(queue, make_sender('app'), 'one', 120)
    config = tmp_path / 'config.yaml'
    config.write_text('telegram_outbox_path: "%s"' % queue.path)
    main(['--config', str(config), 'status'])
    output = capsys.readouterr().out
    assert 'app\tpending\t1' in output
    assert 'private-payload' not in output
    assert len(rows(queue)) == 1


def test_missing_database_never_created(tmp_path):
    path = tmp_path / 'missing.db'
    with pytest.raises(SystemExit):
        main(['--db', str(path), 'purge', '--all'])
    assert not path.exists()


@pytest.mark.parametrize('args', [[], ['--all', '--rule', 'app'], ['--all', '--older-than', '2h'],
                                  ['--rule', ''], ['--older-than', '0m'], ['--older-than', '-1h'],
                                  ['--older-than', '12'], ['--older-than', 'nan'], ['--a']])
def test_reject_unsafe_purge(queue, args):
    add(queue, make_sender('app'), 'job')
    with pytest.raises(SystemExit) as error:
        cli(queue, 'purge', *args)
    assert error.value.code == 2
    assert len(rows(queue)) == 1


def test_purge_filters_and_preview(queue, capsys):
    app = make_sender("app' OR 1=1 --")
    add(queue, app, 'stale', 3600)
    add(queue, app, 'fresh')
    add(queue, make_sender('security'), 'security', 86401)
    args = ['purge', '--rule', app.rule['name'], '--older-than', '30m']
    cli(queue, *args, '--dry-run')
    assert 'Would delete: 1' in capsys.readouterr().out
    assert len(rows(queue)) == 3
    cli(queue, *args)
    assert [x[0] for x in rows(queue)] == ['fresh', 'security']
    cli(queue, 'purge', '--older-than', '1d')
    assert [x[0] for x in rows(queue)] == ['fresh']
    cli(queue, 'purge', '--rule', app.rule['name'])
    assert not rows(queue)


def test_purge_preserves_results_and_cooldowns(queue):
    sender = make_sender('app')
    for key in ('sent', 'failed', 'waiting'):
        add(queue, sender, key)
    with closing(queue.connect()) as db, db:
        db.execute("UPDATE jobs SET status=id WHERE id!='waiting'")
        db.execute("INSERT INTO cooldown VALUES('chat',9999999999)")
    cli(queue, 'purge', '--all')
    assert rows(queue) == [('sent', 'sent', 0), ('failed', 'failed', 0)]
    with closing(queue.connect()) as db:
        assert db.execute('SELECT until FROM cooldown').fetchone()[0] == 9999999999


def test_purge_during_send_skips_claim_and_prevents_stale_snapshot(queue, capsys):
    first = make_sender('first')
    second = make_sender('second', telegram_thread_id=3)
    second.telegram_room_id = '456'
    add(queue, first, 'one', 30)
    add(queue, second, 'two')

    def send(payload):
        cli(queue, 'status')
        assert 'first\tsending' in capsys.readouterr().out
        cli(queue, 'purge', '--all')
        assert rows(queue) == [('one', 'pending', 1)]
        add(queue, second, 'replacement')

    first.send_payload = send
    second.send_payload = Mock()
    queue.drain(runner(first, second))
    second.send_payload.assert_not_called()
    assert rows(queue) == [('one', 'sent', 0), ('replacement', 'pending', 0)]


@pytest.mark.parametrize('age', [{}, {'minutes': 0}, {'seconds': -2}, {'days': True},
                                 {'minute': 30}, {'hours': 0.5}, '30m', {'days': 10**15}])
def test_invalid_max_age(age):
    with pytest.raises(EAException, match='telegram_outbox_max_age'):
        make_sender('app', telegram_outbox_max_age=age)


def test_per_rule_expiry_during_cooldown_and_restart(queue):
    app = make_sender('app', telegram_outbox_max_age={'minutes': 1, 'seconds': 30})
    security = make_sender('security')
    unlimited = make_sender('unlimited', telegram_outbox_max_age=None)
    assert app.outbox_max_age == 90
    add(queue, app, 'expired', 120)
    add(queue, app, 'fresh', 30)
    add(queue, security, 'security', 90000)
    add(queue, unlimited, 'unlimited', 90000)
    with closing(queue.connect()) as db, db:
        db.execute('INSERT INTO cooldown VALUES(?,9999999999)', (destination(app),))
    Outbox(queue.path).drain(runner(app, security, unlimited))
    assert [x[0] for x in rows(queue)] == ['fresh', 'security', 'unlimited']


def test_expired_head_unblocks_fresh_job(queue):
    app = make_sender('app', telegram_outbox_max_age={'minutes': 30})
    add(queue, app, 'old', 7200)
    add(queue, app, 'new')
    app.send_payload = Mock(side_effect=RetryableAlertException('429', 42))
    queue.drain(runner(app))
    app.send_payload.assert_called_once()
    assert rows(queue) == [('new', 'pending', 0)]


def test_recheck_age_before_send(queue, monkeypatch):
    now = ts_now().timestamp()
    first = make_sender('first')
    second = make_sender('second', telegram_outbox_max_age={'seconds': 30})
    second.telegram_room_id = '456'
    add(queue, first, 'one', 60)
    add(queue, second, 'two', 20)
    clock = Mock(return_value=now)
    monkeypatch.setattr('elastalert.outbox.time.time', clock)
    first.send_payload = lambda payload: setattr(clock, 'return_value', now + 15)
    second.send_payload = Mock()
    queue.drain(runner(first, second))
    second.send_payload.assert_not_called()
    assert rows(queue) == [('one', 'sent', 0)]


@pytest.mark.parametrize('overrides, expected', [
    ({}, 3600),
    ({'telegram_outbox_max_age': {'minutes': 30}}, 1800),
    ({'telegram_outbox_max_age': None}, None),
])
def test_rule_loading_and_global_override(overrides, expected):
    from elastalert.loaders import FileRulesLoader
    conf = {'telegram_outbox_max_age': {'hours': 1}, 'es_host': 'localhost', 'es_port': 9200}
    loader = FileRulesLoader(conf)
    rule = dict(name='logs', index='events', type='any', alert=['telegram'],
                telegram_bot_token='fake', telegram_room_id='123', **overrides)
    loader.load_options(rule, conf, 'logs.yaml')
    loader.load_modules(rule)
    assert rule['alert'][0].outbox_max_age == expected


def test_expiry_preserves_terminal_jobs_and_reports_count(queue):
    from elastalert.outbox import EXPIRED
    app = make_sender('app', telegram_outbox_max_age={'seconds': 1})
    for key in ('sent', 'failed', 'stale'):
        add(queue, app, key, 1800)
    with closing(queue.connect()) as db, db:
        db.execute("UPDATE jobs SET status=id, due=9999999999 WHERE id!='stale'")
    before = EXPIRED._value.get()
    queue.drain(runner(app))
    assert EXPIRED._value.get() == before + 1
    assert rows(queue) == [('sent', 'sent', 0), ('failed', 'failed', 0)]
