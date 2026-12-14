# -*- coding: utf-8 -*-
import datetime
import logging
import os
import pytest

from elastalert.config import load_conf
from elastalert.util import EAException

from unittest import mock


def test_config_loads():
    os.environ['ELASTIC_PASS'] = 'password_from_env'
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    conf = load_conf(test_args)

    assert conf['rules_folder'] == '/opt/elastalert/rules'
    assert conf['run_every'] == datetime.timedelta(seconds=10)
    assert conf['buffer_time'] == datetime.timedelta(minutes=15)

    assert conf['es_host'] == 'elasticsearch'
    assert conf['es_port'] == 9200

    assert conf['es_username'] == 'elastic'
    assert conf['es_password'] == 'password_from_env'

    assert conf['writeback_index'] == 'elastalert_status'

    assert conf['alert_time_limit'] == datetime.timedelta(days=2)
    assert conf['allow_queries_on_degraded_indices'] is False


def test_config_esql_limit():
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    conf = load_conf(test_args)
    assert conf['max_query_size'] == 10000
    assert conf['esql_limit'] is None

    conf = load_conf(test_args, overrides={'max_query_size': 5000})
    assert conf['esql_limit'] == 5000


def test_config_defaults():
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    conf = load_conf(
        test_args,
        defaults={
            'new_key': 'new_value',
            'rules_folder': '/new/rules/folder'
        }
    )

    assert conf['new_key'] == 'new_value'
    assert conf['rules_folder'] == '/opt/elastalert/rules'


def test_config_overrides():
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    conf = load_conf(
        test_args,
        overrides={
            'new_key': 'new_value',
            'rules_folder': '/new/rules/folder'
        }
    )

    assert conf['new_key'] == 'new_value'
    assert conf['rules_folder'] == '/new/rules/folder'


def test_config_loads_ea_execption():
    with pytest.raises(EAException) as ea:
        os.environ['ELASTIC_PASS'] = 'password_from_env'

        test_args = mock.Mock()
        test_args.config = ''
        test_args.rule = None
        test_args.debug = False
        test_args.es_debug_trace = None

        load_conf(test_args)

    assert 'No --config or config.yaml found' in str(ea)


@pytest.mark.parametrize('config, expected', [
    ('/example.config.type_error.run_every.yaml', 'Invalid time format used: '),
    ('/example.config.type_error.buffer_time.yaml', 'Invalid time format used: ')
])
def test_config_loads_type_error(config, expected):
    with pytest.raises(EAException) as ea:
        os.environ['ELASTIC_PASS'] = 'password_from_env'
        dir_path = os.path.dirname(os.path.realpath(__file__))

        test_args = mock.Mock()
        test_args.config = dir_path + config
        test_args.rule = None
        test_args.debug = False
        test_args.es_debug_trace = None

        load_conf(test_args)

    assert expected in str(ea)


@pytest.mark.parametrize('config, expected', [
    ('/example.config.not_found.run_every.yaml', 'must contain '),
    ('/example.config.not_found.es_host.yaml', 'must contain '),
    ('/example.config.not_found.es_port.yaml', 'must contain '),
    ('/example.config.not_found.writeback_index.yaml', 'must contain '),
    ('/example.config.not_found.buffer_time.yaml', 'must contain ')
])
def test_config_loads_required_globals_error(config, expected):
    with pytest.raises(EAException) as ea:
        os.environ['ELASTIC_PASS'] = 'password_from_env'
        dir_path = os.path.dirname(os.path.realpath(__file__))

        test_args = mock.Mock()
        test_args.config = dir_path + config
        test_args.rule = None
        test_args.debug = False
        test_args.verbose = None
        test_args.es_debug_trace = None

        load_conf(test_args)

    assert expected in str(ea)


def test_config_loads_debug(caplog):
    caplog.set_level(logging.INFO)
    os.environ['ELASTIC_PASS'] = 'password_from_env'
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = True
    test_args.verbose = None
    test_args.es_debug_trace = None

    load_conf(test_args)

    expected_msg = 'Note: In debug mode, alerts will be logged to console but NOT actually sent.\n'
    expected_msg += '            To send them but remain verbose, use --verbose instead.'
    assert ('elastalert', logging.INFO, expected_msg) == caplog.record_tuples[0]


def test_config_loads_debug_and_verbose(caplog):
    caplog.set_level(logging.INFO)
    os.environ['ELASTIC_PASS'] = 'password_from_env'
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = True
    test_args.verbose = True
    test_args.es_debug_trace = None

    load_conf(test_args)

    expected_msg = 'Note: --debug and --verbose flags are set. --debug takes precedent.'
    assert ('elastalert', logging.INFO, expected_msg) == caplog.record_tuples[0]


def test_config_loads_old_query_limit():
    os.environ['ELASTIC_PASS'] = 'password_from_env'
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.old_query_limit.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    conf = load_conf(test_args)

    assert conf['rules_folder'] == '/opt/elastalert/rules'
    assert conf['run_every'] == datetime.timedelta(seconds=10)
    assert conf['buffer_time'] == datetime.timedelta(minutes=15)
    assert conf['es_host'] == 'elasticsearch'
    assert conf['es_port'] == 9200
    assert conf['es_username'] == 'elastic'
    assert conf['es_password'] == 'password_from_env'
    assert conf['writeback_index'] == 'elastalert_status'
    assert conf['alert_time_limit'] == datetime.timedelta(days=2)
    assert conf['old_query_limit'] == datetime.timedelta(days=3)


def test_config_loads_logging(capfd):
    os.environ['ELASTIC_PASS'] = 'password_from_env'
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.logging.yaml'
    test_args.rule = None
    test_args.debug = True
    test_args.verbose = True
    test_args.es_debug_trace = None

    load_conf(test_args)

    expected1 = 'Note: --debug and --verbose flags are set. --debug takes precedent.'
    expected2 = 'Note: In debug mode, alerts will be logged to console but NOT actually sent.\n'
    expected3 = '           To send them but remain verbose, use --verbose instead.\n'
    out, err = capfd.readouterr()
    assert expected1 in err
    assert expected2 in err
    assert expected3 in err


def test_config_loads_logging2(caplog):
    os.environ['ELASTIC_PASS'] = 'password_from_env'
    dir_path = os.path.dirname(os.path.realpath(__file__))

    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = True
    test_args.verbose = False
    test_args.es_debug_trace = None

    load_conf(test_args)

    expected1 = 'Note: In debug mode, alerts will be logged to console but NOT actually sent.'
    expected2 = '            To send them but remain verbose, use --verbose instead.'
    user, level, message = caplog.record_tuples[0]
    assert expected1 in message
    assert expected2 in message


@pytest.mark.parametrize('key, value, expected', [
    ('silence_check_interval', 30, 30),
    ('silence_check_interval', 1.5, 1.5),
    ('silence_check_interval', 31536000, 31536000),
    ('silence_check_interval', 'run_every', 'run_every'),
    ('silence_check_cache_size', 500, 500),
    ('writeback_batch_lines', 100, 100),
    ('writeback_batch_lines', 1000, 1000),
    ('es_pool_maxsize', 64, 64),
    ('es_pool_maxsize', 1000, 1000),
])
def test_config_loads_tuning_options(key, value, expected):
    dir_path = os.path.dirname(os.path.realpath(__file__))
    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    conf = load_conf(test_args, overrides={key: value})

    assert conf[key] == expected


@pytest.mark.parametrize('key, value, expected', [
    ('writeback_batch_lines', 'lots', 'writeback_batch_lines must be a whole number'),
    ('writeback_batch_lines', '100', 'writeback_batch_lines must be a whole number'),
    ('writeback_batch_lines', True, 'writeback_batch_lines must be a whole number'),
    ('writeback_batch_lines', 2.7, 'writeback_batch_lines must be a whole number'),
    ('writeback_batch_lines', -1, 'writeback_batch_lines must be a whole number from 0 to 1000'),
    ('writeback_batch_lines', 1001, 'writeback_batch_lines must be a whole number from 0 to 1000, got 1001'),
    ('es_pool_maxsize', 1.5, 'es_pool_maxsize must be a whole number'),
    ('es_pool_maxsize', True, 'es_pool_maxsize must be a whole number'),
    ('es_pool_maxsize', 1001, 'es_pool_maxsize must be a whole number from 0 to 1000, got 1001'),
    ('es_pool_maxsize', 1000000, 'es_pool_maxsize must be a whole number from 0 to 1000, got 1000000'),
    ('silence_check_cache_size', 0, 'silence_check_cache_size must be a whole number at least 1'),
    ('silence_check_cache_size', 1000.0, 'silence_check_cache_size must be a whole number'),
    ('silence_check_interval', 'lots', 'silence_check_interval must be a number'),
    ('silence_check_interval', '30', 'silence_check_interval must be a number'),
    ('silence_check_interval', True, 'silence_check_interval must be a number'),
    ('silence_check_interval', -1, 'silence_check_interval must be a number from 0 to 31536000'),
    ('silence_check_interval', float('nan'), 'silence_check_interval must be a number from 0 to 31536000'),
    ('silence_check_interval', float('inf'), 'silence_check_interval must be a number from 0 to 31536000'),
    ('silence_check_interval', 1e12, 'silence_check_interval must be a number from 0 to 31536000'),
])
def test_config_loads_tuning_option_error(key, value, expected):
    dir_path = os.path.dirname(os.path.realpath(__file__))
    test_args = mock.Mock()
    test_args.config = dir_path + '/example.config.yaml'
    test_args.rule = None
    test_args.debug = False
    test_args.es_debug_trace = None

    with pytest.raises(EAException) as ea:
        load_conf(test_args, overrides={key: value})

    assert expected in str(ea)
