.. _exposingrulemetrics:

Exposing Rule Metrics
=====================

Configuration
-------------
Running ElastAlert with ``--prometheus_port`` configuration flag will expose ElastAlert 2 Prometheus metrics on the specified port. Prometheus metrics are disabled by default.

To expose ElastAlert rule metrics on port ``9979`` run the following command:

.. code-block:: console

    $ elastalert --config config.yaml --prometheus_port 9979 

The ``--prometheus_addr`` configuration flag can also be used to bind the Prometheus metrics server to a different host address.

.. code-block:: console

   $ elastalert --config config.yaml --prometheus_port 9979 --prometheus_addr "::"

Rule Metrics
------------

The metrics being exposed are related to the `ElastAlert 2 metadata indices <https://elastalert2.readthedocs.io/en/latest/elastalert_status.html>`_. The exposed metrics are in the `Prometheus text-based format <https://prometheus.io/docs/instrumenting/exposition_formats/#text-based-format>`_. Metrics are of the metric type `counter <https://prometheus.io/docs/concepts/metric_types/#counter>`_ or `gauge <https://prometheus.io/docs/concepts/metric_types/#gauge>`_ and follow the `Prometheus metric naming <https://prometheus.io/docs/practices/naming/>`_. 

In the standard metric definition, the metric names are structured as follows:

.. code-block:: console

     elastalert_{metric}_{unit}

Where:

- ``{metric}`` is a unique name of the metric. For example, ``hits``.
- ``{unit}`` is the unit of measurement of the metric value. For example, ``total`` is a counter type metric and ``created`` is a gauge type metric.

All metrics except ``elastalert_errors_{unit}`` have values that apply to a particular rule name. In the exported metrics, these can be identified using the ``rule_name`` `Prometheus label <https://prometheus.io/docs/concepts/data_model/#metric-names-and-labels>`_.

Find below all available metrics:

+---------------------------------------+-----------------+---------------------------+---------------+
|    METRIC                             |  Type           |  Description              |  Label        |
+=======================================+=================+===========================+===============+
| ``elastalert_scrapes_{unit}``         | Counter, Gauge  | Number of scrapes         | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_hits_{unit}``            | Counter, Gauge  | Number of hits            | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_matches_{unit}``         | Counter, Gauge  | Number of matches         | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_time_taken_{unit}``      | Counter, Gauge  | Time taken in seconds     | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_alerts_sent_{unit}``     | Counter, Gauge  | Number of alerts sent     | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_alerts_not_sent_{unit}`` | Counter, Gauge  | Number of alerts not sent | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_alerts_silenced_{unit}`` | Counter, Gauge  | Number of silenced alerts | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_errors_{unit}``          | Counter, Gauge  | Number of errors          |               |
+---------------------------------------+-----------------+---------------------------+---------------+
| ``elastalert_rule_silenced_until``    | Gauge           | Silence end time, partial | ``rule_name`` |
+---------------------------------------+-----------------+---------------------------+---------------+

``elastalert_rule_silenced_until`` is the Unix time when a rule's ``elastalert --silence`` ends. ElastAlert 2 reads it
from the silence index every ``run_every`` (one search for all rules), so it includes silences set before a restart and
silences that no match has run into yet. Rules that are not silenced have no value.

If a read fails, the last result is kept and a warning is logged. Until the first read works, for example while
Elasticsearch/OpenSearch is still starting, the metric is empty and the read is tried again every 5 seconds (or every
``run_every``, if that is shorter).

.. warning::

   This metric is **partial**: ``--silence_qk_value`` and ``realert`` silences are not listed, because the silence index
   cannot tell the two apart. A rule with no value may still be silencing some of its query key values.

   It follows the index. After ``--unsilence``, or after you delete a ``--silence`` record by hand, the rule's value
   goes away at the next read, and a running process stops applying that silence when the rule next has a match.

To show the seconds each silence has left::

    elastalert_rule_silenced_until - time()
