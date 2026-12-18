# ElastAlert3 1.2

**English** · [Changelog](CHANGELOG.md) · [Русский](README.ru.md) · [Original ElastAlert 2 README](README.upstream.md)

ElastAlert3 is a fork of [ElastAlert 2](https://github.com/jertel/elastalert2) focused on Telegram delivery. It uses the same rule engine to find events in Elasticsearch or OpenSearch. Version 1.1 adds an optional SQLite queue so a rule can hand off an alert before contacting Telegram.

If Telegram asks a chat to wait 42 seconds, the sender records the delay and keeps that chat's oldest message first. Other chats remain eligible. With the queue on persistent storage, restarting the container preserves both the message and the delay.

## Queue management in 1.2

Run these commands in the service working directory. In Docker, use
`docker exec elastalert elastalert-queue status` with the actual container name.
By default the CLI reads `telegram_outbox_path` from `./config.yaml`. To select
another file use `elastalert-queue --config /path/config.yaml status` or
`elastalert-queue --db /path/telegram.sqlite3 status`.

```bash
elastalert-queue status
elastalert-queue status --rule app-errors
elastalert-queue purge --rule app-errors --older-than 30m --dry-run
elastalert-queue purge --rule app-errors --older-than 30m
elastalert-queue purge --all --dry-run
```

**Deleting messages is irreversible.** Preview the selection with `--dry-run`.
Use the exact rule name, an age (`s`, `m`, `h`, `d`), or both. Running
`purge --all` without the preview flag deletes waiting messages for **all
rules**, including security alerts. Purging leaves active sends, completed
results, chat cooldowns and Elasticsearch documents intact. A preview is a
snapshot. New messages may arrive and existing ones may be sent before deletion.

To discard stale notifications automatically, add this to an individual rule
with the SQLite outbox enabled.

```yaml
telegram_outbox_max_age:
  minutes: 30
```

Expiry is off by default. Use positive whole seconds, minutes, hours or days.
A global value in `config.yaml` applies to rules that omit the option. Set
`telegram_outbox_max_age: null` in a rule to keep it indefinitely.
Changes apply to the existing backlog on the next worker pass for the loaded
rule and destination. Age starts at the original alert time, including time
spent waiting for retries. Expiry also runs during a 429 cooldown. The metric
`elastalert_telegram_expired_total` counts automatically discarded messages.
Start 1.2 once to upgrade an existing 1.1 database before using the CLI.

## What changed

The comparison uses [the original code at 0558084](https://github.com/jertel/elastalert2/tree/0558084) and [the changes through 1.1](https://github.com/ildarmf/elastalert2/compare/0558084...a7f3e67).

| Area | ElastAlert 2 at the baseline | ElastAlert3 1.1 |
| --- | --- | --- |
| Sending | The rule worker calls Telegram directly. Failed alerts can be retried from Elasticsearch. | With the outbox enabled, a scheduled job sends queued messages in alert-time order per bot and chat. |
| Rate limits | No shared Telegram pacing or handling of the requested delay. | Rules in one process share bot and chat limits. HTTP 429 uses JSON `retry_after`, then the `Retry-After` header if absent, with a fallback delay. |
| Network failures | No explicit connect or read timeout. | Separate timeouts. Network errors, HTTP 408, 425 and 5xx trigger retries. Permanent rejections such as 400 and 403 are recorded. |
| Confirmation | HTTP success could hide an invalid response. | Only HTTP 200 with JSON `ok: true` confirms delivery. A proxy login page triggers a retry. |
| Multiple destinations | A successful channel could mask another channel's failure. | Telegram has its own queue when enabled. The Elasticsearch retry path tracks which senders to retry. |
| Writeback | A failed result write could lead to another send. | Once SQLite stores the acknowledgement, only the Elasticsearch write is retried, using stable document IDs. |

Long HTML messages are converted to shortened plain text to avoid splitting tags. Telegram errors omit raw URLs and response bodies. Default logs include timestamps. Aggregate delivery releases the aggregation lock before sending, keeps pending documents on failed persistence and skips the parent on later pages. The EQL and ES|QL checks now accept ordinary searches with a list of filters.

## Enable the outbox

Add these global settings to `config.yaml`. Mount the parent directory on persistent storage writable by the service account. Omit `telegram_outbox_path` to keep direct delivery.

```yaml
telegram_outbox_path: /var/lib/elastalert/telegram.sqlite3
delivery_retry_interval: 5
delivery_retry_batch_size: 100
```

The last two settings control the Elasticsearch pending scan in seconds and documents. The SQLite worker runs separately every second. The following optional Telegram rule settings show defaults in seconds.

```yaml
telegram_connect_timeout: 5
telegram_read_timeout: 15
telegram_retry_backoff: 10
telegram_bot_interval: 0.05
telegram_chat_interval: 3.1
```

For an existing Elasticsearch 7 or 8 writeback index, check that `retry_at` is a date and `delivery_failed_permanently` is a boolean before upgrading. New indices include both mappings. See [delivery settings](docs/source/alerts.rst) and [regression tests](tests/delivery_test.py).

## Operations and limits

- Use one sender per database. Limits are local to a process. Protect the volume because it stores rendered messages and event data.
- SQLite jobs do not expire with Elasticsearch's `alert_time_limit`. Monitor disk space and drain the queue before removing rules, changing bot credentials or rolling back. A missing destination can block later messages in that chat.
- A skipped scheduler tick means the preceding run is still active. Check queue depth and oldest message age over time. With Prometheus enabled, use `elastalert_telegram_pending`, `elastalert_telegram_oldest_seconds` and `elastalert_telegram_delivery_total` by `result`.
- Final writeback includes `retry_count`, `last_attempt_at` and `last_error`. A timeout after Telegram accepted a message or a crash before SQLite records the acknowledgement can still cause duplicates.

[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Apache License 2.0](LICENSE)
