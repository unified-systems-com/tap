"""tap_cares: collectors, emitters, actions, runs and their run configurations.

`NOT_CONFIGURABLE` is re-exported here because the spec names it `tap_cares.NOT_CONFIGURABLE`
(req-tap-cares-runconfig-schema): a not-configurable component declares
`RUN_CONFIGURATION = NOT_CONFIGURABLE`.
"""

from tap_cares.run_configuration import NO_SECRETS, NOT_CONFIGURABLE

__all__ = ["NOT_CONFIGURABLE", "NO_SECRETS"]
