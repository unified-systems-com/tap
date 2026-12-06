"""validation_sample — minimal fixture plugin for the validate_plugin test suite.

Ships one unconstrained BaseModel (``validation_sample__sample_node``), one
wildcard-endpoint edge (``SAMPLE_LINK__validation_sample``), and one no-op
collector. Its first job is to be a real, installable, package-mode plugin that
``tap_plugins.validate.service.validate_plugin`` can validate at all three levels
(structure / loads / runs) now that every domain plugin lives in its own repo.

It also ships the sample action, ``validation_sample:hello`` (``actions/hello.py``), with the
two node types it writes: ``validation_sample__sample_greeting``, the result each run mints, and
``validation_sample__sample_standing_greeting``, the persistent node it maintains. The sample is
the reference an action's author copies (req-tap-cares-action-sample).
"""
