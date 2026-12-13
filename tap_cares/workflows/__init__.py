"""Workflows: a CARES component kind that starts other CARES components (tap#1894).

A workflow copies the action declaration checks and owns the copy (it does not import them from
``tap_cares.registry``); see ``spec-tap-cares-workflow.md``, "A Separate Kind".
"""
