"""The write matrix: scenarios for the write path's buffering, threading and parallel work.

A committed set of small, eyeballable scenarios, ordered from the situations most likely in real
use to the rare ones, for three areas (``MATRIX.md`` is the table):

A. the buffered per-operation write engine (req-grid-service-batch-setbased rules 15, 16 and 18);
B. parallel import inside a run (req-tap-cares-collector-parallel), not built yet;
C. cancel and deadline during a run (req-tap-cares-cancel-parallel-import, -threads), in build.

The shape is the batch playground's (``tap_grid/batch_corpus``, Issue# 603 - tap) crossed with the
scheduler fault matrix's (``tap_cares/tests/test_scheduler_fault_matrix.py``): scenarios are data,
each names its dimensions and what must hold, a hand-authored expectation must agree with an
independent reference model at load, and a scenario that waits on something says what it waits on.
The core assertion of area A is differential: the same scenario under
``TAP_GRID_WRITE_ENGINE=per_row`` and under ``auto`` leaves the same results and the same rows in
every table, generated ids and write-time timestamps excepted. Part of Issue# 1600 - tap.

This package holds the scenario files, their schema, the loader and the reference model, none of
which touches the database. The kit that runs a scenario is ``tap_grid/tests/write_matrix_kit.py``.
"""
