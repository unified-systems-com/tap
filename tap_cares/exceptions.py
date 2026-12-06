"""tap_cares exceptions."""


class TapCaresError(Exception):
    """Base class for tap_cares-specific exceptions."""

    pass


class CollectorNotFoundError(TapCaresError):
    """Raised when a Collector's registry key cannot be resolved in collector_registry."""

    pass


class EmitterNotFoundError(TapCaresError):
    """Raised when an Emitter's registry key cannot be resolved in emitter_registry."""

    pass


class ActionNotFoundError(TapCaresError):
    """Raised when an Action's registry key cannot be resolved in action_registry."""

    pass


class InvalidCollectorRegistryKeyError(TapCaresError):
    """Raised when a scope or key fails the collector_registry format validator."""

    pass


class CollectorNotReadyError(TapCaresError):
    """Raised by the run-task body when phase-1 self-test is not runnable.

    The job has already been terminal-patched FAILED with the self-test
    summary and full `self_test` detail (standard collector failure mode,
    req-tap-cares-collector-failure-mode). This exception is then raised so
    Django Tasks' own failure machinery sees the failure
    (req-tap-cares-collector-failure-mode-5). It carries no secret-bearing
    detail — only the operator-facing self-test summary.
    """

    pass


class GriftRejectedError(TapCaresError):
    """Raised by `CollectorBase.submit_grift` when GRIFT rejected a batch.

    GRIFT validates/applies each batch atomically; a hard error (e.g. a
    duplicate `entity_id`) rejects the whole batch. Rejected before it runs,
    it is in neither `result.imported_batches` nor `skipped_batches`, only
    `result.errors`; rejected while it runs, it keeps an `imported_batches`
    entry with `landed` false, which is never claimed (-13).
    Under the default `on_rejection="abort"`, `submit_grift` records a
    structured `GRIFT_BATCH_REJECTED` error and raises this so the run
    fails loudly via the standard collector failure mode rather than
    silently losing the collection (req-tap-cares-collector-grift-import-9).

    Raised by `submit_grift_batches` too, under `on_rejection="abort"`, once every document core
    took has its outcome. `outcomes` then carries them, in input order, and says the call stopped
    early (req-tap-cares-collector-parallel rules 2 and 5). It is None from `submit_grift`.
    """

    def __init__(self, message: str, *, outcomes: object | None = None) -> None:
        super().__init__(message)
        self.outcomes = outcomes


class EffectInsideTransaction(TapCaresError):
    """An action called a mutating context method inside a database transaction it opened itself.

    `ctx.record_effect`, `ctx.submit_grift` and each `ctx.files` call commit the announcement of an
    effect before the effect is made (req-tap-cares-action-context-4). Inside a transaction the
    action opened, that announcement would be a savepoint: not committed when the call returns, and
    rolled back with the action's transaction. The call is refused before anything is counted,
    listed or written. Make the call outside the transaction.
    """


class ParallelImportRefused(TapCaresError):
    """`submit_grift_batches` refused to run, or refused one document, before importing it.

    The component does not declare `PARALLEL_IMPORT = True`, the configuration declares no
    `import_workers`, `on_rejection` was not stated, or a document is not one batch
    (req-tap-cares-collector-parallel rules 1 and 11). Nothing of the refused document was
    written. `outcomes` carries the documents the call had already imported, if any.
    """

    def __init__(self, message: str, *, outcomes: object | None = None) -> None:
        super().__init__(message)
        self.outcomes = outcomes


# ---------------------------------------------------------------------------
# Secrets (spec-tap-cares-secrets.md)
# ---------------------------------------------------------------------------


class SecretError(TapCaresError):
    """Base class for tap_cares secrets subsystem errors."""

    pass


class SecretLoadError(SecretError):
    """Raised at startup when a `*.secret.json` file fails to load.

    Covers malformed JSON, missing required fields, basename/key mismatch,
    and any other structural problem detected during registration.
    """

    pass


class SecretDuplicateError(SecretLoadError):
    """Raised when two secret files declare the same `scope:key`."""

    pass


class SecretNotFoundError(SecretError):
    """Raised at runtime when a capability resolves a SecretRef that is not registered."""

    pass


class SecretValidationError(SecretError):
    """Raised by consumer-side validation when a resolved secret does not match
    the kind or schema the consumer requires."""

    pass


class InvalidSecretRegistryKeyError(SecretError):
    """Raised when a scope or key fails the secret_registry format validator."""

    pass
