"""Single-consumer Telegram outbox. Each transaction ends before network I/O."""
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing

from elasticsearch.exceptions import ElasticsearchException, RequestError
from prometheus_client import Counter, Gauge

from elastalert.alerts import DateTimeEncoder
from elastalert.alerters.telegram import TelegramAlerter
from elastalert.delivery import PermanentAlertException, RetryableAlertException
from elastalert.util import dt_to_ts, elastalert_logger as log, ts_now, ts_to_dt

DEPTH = Gauge('elastalert_telegram_pending', 'Messages waiting for Telegram')
AGE = Gauge('elastalert_telegram_oldest_seconds', 'Age of oldest pending message')
RESULT = Counter('elastalert_telegram_delivery', 'Telegram delivery attempts', ['result'])


def destination(sender):
    return hashlib.sha256(json.dumps([sender.bot_key, str(sender.telegram_room_id)]).encode()).hexdigest()


class Outbox:
    def __init__(self, path):
        self.path = path
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs(
                    seq INTEGER PRIMARY KEY, id TEXT UNIQUE, route TEXT, rule TEXT,
                    created REAL, payload TEXT, documents TEXT, status TEXT DEFAULT 'pending',
                    attempts INTEGER DEFAULT 0, last_error TEXT, last_attempt_at TEXT,
                    due REAL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS fifo ON jobs(status,route,created,seq);
                CREATE TABLE IF NOT EXISTS cooldown(route TEXT PRIMARY KEY, until REAL);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def enqueue(self, sender, matches, documents, key=None):
        payload = sender.render_payload(matches)
        with closing(self.connect()) as db, db:
            db.execute("""INSERT INTO jobs(id, route, rule, created, payload, documents)
                          VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                       (key or uuid.uuid4().hex, destination(sender), documents[0]['rule_name'],
                        ts_to_dt(documents[0]['alert_time']).timestamp(),
                        json.dumps(payload, cls=DateTimeEncoder), json.dumps(documents, cls=DateTimeEncoder)))

    def drain(self, runner, limit=100):
        senders = {(rule['name'], destination(sender)): sender
                   for rule in runner.rules for sender in rule['alert'] if isinstance(sender, TelegramAlerter)}
        with closing(self.connect()) as db:
            # One head per chat. Never skip a blocked head to send newer messages.
            heads = db.execute("""
                SELECT j.* FROM jobs j LEFT JOIN cooldown c ON j.route=c.route
                WHERE j.status='pending' AND j.due<=? AND coalesce(c.until,0)<=?
                AND j.seq=(SELECT seq FROM jobs WHERE status='pending' AND route=j.route
                           ORDER BY created,seq LIMIT 1)
                ORDER BY j.created,j.seq LIMIT ?""", (time.time(), time.time(), limit)).fetchall()
            for row in heads:
                sender = senders.get((row['rule'], row['route']))
                if sender is None:
                    log.error('No matching Telegram destination for queued rule %s', row['rule'])
                    with db:
                        db.execute("UPDATE jobs SET due=? WHERE seq=?", (time.time()+60, row['seq']))
                    continue
                self.deliver(db, row, sender)
            self.flush(db, runner, limit)
            count, oldest = db.execute("SELECT count(*),min(created) FROM jobs WHERE status='pending'").fetchone()
            DEPTH.set(count)
            AGE.set(max(0, time.time()-oldest) if count else 0)

    def deliver(self, db, row, sender):
        attempted = dt_to_ts(ts_now())
        status, error, delay = 'sent', None, sender.chat_interval
        try:
            sender.send_payload(json.loads(row['payload']))
        except RetryableAlertException as exc:
            status, error, delay = 'pending', str(exc), exc.retry_after
            if error == 'Telegram delivery deferred by local rate limit':
                # The request never reached the network.
                return
            log.warning('Telegram retry rule=%s id=%s delay=%.2fs reason=%s',
                        row['rule'], row['id'], delay, error)
        except PermanentAlertException as exc:
            status, error = 'failed', str(exc)
            log.error('Telegram rejected rule=%s id=%s reason=%s', row['rule'], row['id'], error)
        due = time.time() + delay
        with db:
            db.execute("INSERT OR REPLACE INTO cooldown VALUES(?,?)", (row['route'], due))
            db.execute("""UPDATE jobs SET status=?, attempts=attempts+1, last_attempt_at=?,
                          last_error=coalesce(?,last_error), due=? WHERE seq=?""",
                       (status, attempted, error, due, row['seq']))
        RESULT.labels('429' if error and '(429)' in error else status).inc()

    def flush(self, db, runner, limit):
        # Retry only the audit write after Telegram acknowledgement. Stable IDs
        # make partial batch writes safe to replay.
        rows = db.execute("SELECT * FROM jobs WHERE status!='pending' AND due<=? ORDER BY seq LIMIT ?",
                          (time.time(), limit)).fetchall()
        for row in rows:
            try:
                for i, doc in enumerate(json.loads(row['documents'])):
                    sent = row['status'] == 'sent'
                    doc.update(alert_sent=sent, retry_count=row['attempts']-1, last_error=row['last_error'],
                               last_attempt_at=row['last_attempt_at'], delivery_failed_permanently=not sent)
                    doc['@timestamp'] = row['last_attempt_at']
                    if not sent:
                        doc['alert_exception'] = row['last_error']
                    index = runner.writeback_es.resolve_writeback_index(runner.writeback_index, 'elastalert')
                    runner.writeback_es.index(index=index, id='%s-%d' % (row['id'], i), body=doc)
            except ElasticsearchException as error:
                if (isinstance(error, RequestError) and error.status_code == 400 and
                        error.error in ('mapper_parsing_exception', 'document_parsing_exception',
                                        'strict_dynamic_mapping_exception')):
                    log.warning('Telegram result mapping rejected, retaining job %s: %s', row['id'], error.error)
                    with db:
                        db.execute("UPDATE jobs SET due=? WHERE id=? AND status!='pending'",
                                   (time.time()+30, row['id']))
                    continue
                log.warning('Telegram result writeback unavailable, retaining job %s', row['id'])
                with db:
                    db.execute("UPDATE jobs SET due=? WHERE status!='pending'", (time.time()+30,))
                break
            with db:
                db.execute("DELETE FROM jobs WHERE seq=?", (row['seq'],))
