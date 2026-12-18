"""Inspect and purge the Telegram outbox without starting a second consumer."""
import argparse
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import yaml

from elastalert.yaml import read_yaml


def duration(value):
    match = re.fullmatch(r'([1-9][0-9]{0,10})([smhd])', value)
    if not match:
        raise argparse.ArgumentTypeError('Use a positive duration such as 30m, 2h or 1d')
    return int(match[1]) * {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}[match[2]]


def database(args):
    if args.db:
        return Path(args.db)
    config = read_yaml(args.config or 'config.yaml')
    path = config.get('telegram_outbox_path') if isinstance(config, dict) else None
    if not isinstance(path, str) or not path.strip():
        raise ValueError('Set telegram_outbox_path or use --db')
    return Path(path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--db', help='Existing SQLite outbox file')
    source.add_argument('--config', help='ElastAlert config (default: ./config.yaml)')
    commands = parser.add_subparsers(dest='command', required=True)
    status = commands.add_parser('status', allow_abbrev=False)
    status.add_argument('--rule')
    purge = commands.add_parser('purge', help='Delete pending messages only', allow_abbrev=False)
    purge.add_argument('--all', action='store_true', help='All rules and ages')
    purge.add_argument('--rule', help='Exact rule name')
    purge.add_argument('--older-than', type=duration, help='Alert age, e.g. 30m')
    purge.add_argument('--dry-run', action='store_true', help='Count without deleting')
    args = parser.parse_args(argv)
    if args.rule is not None and not args.rule.strip():
        parser.error('Rule name cannot be empty')
    if args.command == 'purge' and args.all == bool(args.rule or args.older_than):
        parser.error('Choose --all alone or filter by --rule and/or --older-than')
    try:
        mode = 'ro' if args.command == 'status' or args.dry_run else 'rw'
        uri = database(args).resolve().as_uri() + '?mode=' + mode
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
            run(db, args)
    except yaml.YAMLError:
        parser.error('Invalid configuration YAML')
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))


def run(db, args):
    now = time.time()
    filters, params = [], []
    if args.rule:
        filters.append('rule=?')
        params.append(args.rule)
    if args.command == 'status':
        where = ' WHERE rule=?' if args.rule else ''
        print('rule\tstatus\tcount\toldest_seconds')
        rows = db.execute("""SELECT rule, CASE WHEN in_flight=1 THEN 'sending' ELSE status END,
                             count(*), min(created) FROM jobs""" + where + ' GROUP BY 1,2 ORDER BY 1,2', params)
        for rule, status, count, oldest in rows:
            print(rule, status, count, max(0, int(now-oldest)), sep='\t')
        return

    filters.extend(["status='pending'", 'in_flight=0'])
    if args.older_than:
        filters.append('created<?')
        params.append(now - args.older_than)
    where = ' AND '.join(filters)
    if args.dry_run:
        count = db.execute('SELECT count(*) FROM jobs WHERE ' + where, params).fetchone()[0]
        print('Would delete:', count)
    else:
        with db:
            count = db.execute('DELETE FROM jobs WHERE ' + where, params).rowcount
        print('Deleted:', count)


if __name__ == '__main__':
    main()
