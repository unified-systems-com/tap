# TAP On One AWS Instance: Configuration On The Host

Part of the single-instance AWS deployment. The deployment's philosophy, goals, build order, sources,
conflicts, future and open decisions live in [`spec-tap-deploy-aws.md`](spec-tap-deploy-aws.md); this spec holds what the
Ansible playbook does on the host. The Terraform launch runs all of it. The Marketplace appliance runs it
too, except where its own spec's difference table
([`spec-tap-deploy-aws-marketplace.md`](spec-tap-deploy-aws-marketplace.md#philosophy)) says otherwise.
Its requirements moved here unchanged from that spec on 2026-12-22 (Issue# 2109 - tap); their
identifiers are unchanged.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-aws-host-config | [Configured On The Host By Ansible](#configured-on-the-host-by-ansible) | Proposed | First boot runs the playbook locally at a pinned commit; every later change is the pipeline pushing it over the declared channel |
| req-tap-aws-image-only | [The Image Is The Only TAP Artifact](#the-image-is-the-only-tap-artifact) | Backlog | Later hardened phase (aws-box Q96b; Issue# 1661 - tap, Issue# 1665 - tap): TAP's code only from the image. Phase 1 runs a checkout ([`req-tap-aws-runtime`](#the-staging-runtime)) |
| req-tap-aws-boot-record | [Booting A Customer Record](#booting-a-customer-record) | Proposed | A required `boot_record` variable: a git commit and sha256, a private repo's token named beside it; fetched, verified, bind-mounted; not hermetic |
| req-tap-aws-secrets | [Secrets From Secrets Manager, In Memory Only](#secrets-from-secrets-manager-in-memory-only) | Proposed | The record's `secrets` section points at Secrets Manager; values live only in TAP's memory; a scoped container-credentials endpoint |
| req-tap-aws-runtime | [The Staging Runtime](#the-staging-runtime) | Proposed | A staging definition of the reference compose under one systemd unit; images by digest, no build, durable Postgres; TAP's code from a checkout on the data volume, venv and cache as stamped named volumes |
| req-tap-aws-staging | [Working On The Staging Box](#working-on-the-staging-box) | Proposed | People and agents sign in over the declared channel and change code, restart, commit, push and update packages; GitHub credentials and reconciling with `main` are the operator's |
| req-tap-aws-data-volume | [The Data Volume](#the-data-volume) | Proposed | Fixed layout on a separate encrypted EBS volume; refuse to start on the root volume |
| req-tap-aws-first-boot | [First Boot Mints Everything](#first-boot-mints-everything) | Proposed | No credential in anything the box is built from; bootstrap DB password per box; identity declared by the record (`grid_id: mint`, `secret_key` a Secrets Manager pointer) and kept by the initializer |
| req-tap-aws-first-admin | [The First Admin Comes From The Identity Provider](#the-first-admin-comes-from-the-identity-provider) | Proposed | `TAP_FIRST_ADMIN_LINK=none`; the first admin comes from the IdP; break-glass is `enroll_admin` in a native Session Manager shell |
| req-tap-aws-idp | [Identity Provider At First Boot](#identity-provider-at-first-boot) | Proposed | The record's `auth` section declares an `openid_connect` provider; the box boots ready to sign in through it; proved on Okta first |
| req-tap-aws-access | [Declared Access Channels](#declared-access-channels) | Proposed | `access.channels` from `ssm`, `ssh`, `teleport`, no default; `ssm` is Run Command with no pushed key, `ssh` and `teleport` are SSH with short-lived keys; nothing on 22 from outside unless `ssh` is declared |
| req-tap-aws-tls-edge | [The TLS Edge (`tap-nginx`)](#the-tls-edge-tap-nginx) | Proposed | `tap-nginx`, a buffering terminator in front of gunicorn, inside the crypto-BOM; FIPS cipher policy |
| req-tap-aws-tls-renewal | [Renewal Is Watched](#renewal-is-watched) | Backlog | Deferred 2026-12-03 to Issue# 1522 - tap |
| req-tap-aws-logs | [Structured Logs Leave The Box](#structured-logs-leave-the-box) | Backlog | Deferred 2026-12-03 to Issue# 1521 - tap |
| req-tap-aws-siem | [SIEM Ingestion](#siem-ingestion) | Backlog | Deferred 2026-12-03 to Issue# 1523 - tap |
| req-tap-aws-health-metrics | [Health, Metrics And Alarms](#health-metrics-and-alarms) | Backlog | Deferred 2026-12-03 to Issue# 1524 - tap |
| req-tap-aws-backup | [A Local Dump And Locked Snapshots](#a-local-dump-and-locked-snapshots) | Proposed | A nightly `pg_dump` on the data volume, inside AWS Backup snapshots under Vault Lock; no S3 bucket |
| req-tap-aws-restore-test | [Restores Are Tested On A Schedule](#restores-are-tested-on-a-schedule) | Backlog | Deferred 2026-12-03 to Issue# 1525 - tap |
| req-tap-aws-app-update | [Updating TAP On The Box](#updating-tap-on-the-box) | Proposed | Replace the app containers in place from the pipeline: verify, dump, snapshot, initializer and migrations, health gate, rollback |
| req-tap-aws-db-update | [Updating The Database Container](#updating-the-database-container) | Proposed | Replace the `db` container on its own, inside one Postgres major and the running release's supported range |
| req-tap-aws-os-update | [Updating The Host](#updating-the-host) | Proposed | Locked Amazon Linux release versions, patches by the playbook in a declared window, kernel reboots, engine updates |
| req-tap-aws-pg-major | [Postgres Major Upgrades](#postgres-major-upgrades) | Proposed | Detected and refused in place; dump and restore by a deliberate act |
| req-tap-aws-fips | [FIPS On The Box](#fips-on-the-box) | Proposed | Host FIPS mode set by the playbook; TAP's own provider in the containers; a stated boundary per hop |
| req-tap-aws-postgres | [Postgres In The Shipped Container](#postgres-in-the-shipped-container) | Proposed | The shipped `tap-db` container as shipped; no box-specific tuning |
| req-tap-aws-support-bundle | [Support Bundles](#support-bundles) | Retired | Retired 2026-12-03: moved to the backlog (Issue# 1510 - tap) |
| req-tap-aws-agent | [Agent Operation](#agent-operation) | Retired | Retired 2026-12-03: not built in this deployment; operator access is the declared channels |

### Configured On The Host By Ansible
----
RID: `req-tap-aws-host-config`

Status: `Proposed`

Terraform stops at the instance boundary: HashiCorp removed its configuration-management provisioners
in 0.15 and documents the rest as a last resort. So what happens on the instance is one Ansible
playbook in the deploy repository, run two ways (ruled 2026-12-03):

- **First boot, locally.** User-data runs `ansible-pull` against the pinned commit, before any access
  channel exists. The playbook validates the declaration, prepares the data volume, installs the
  engine, Compose and the host tools, pulls the images, clones the tap checkout onto the data volume
  ([`req-tap-aws-runtime`](#the-staging-runtime)), fetches and verifies the boot record, and starts the
  stack ([`req-tap-aws-first-boot`](#first-boot-mints-everything)).
- **Every later change, started by the pipeline.** Over `ssh` or `teleport` the CLI runs
  `ansible-playbook` from the pipeline's runner over the declared channel; over `ssm` the CLI hands
  the box its inputs through Run Command and the box runs the play locally, as at first boot
  ([`req-tap-aws-access`](#declared-access-channels)). Either way it is the same playbook, at a new
  pinned commit, with the play for the operation asked for. Ansible is idempotent,
  so a re-run converges the box to what the environment repository says rather than drifting it.

**One play at a time on the host.** Every play, first-boot `ansible-pull` included, takes an exclusive
host-side execution lock before its first task and holds it for the whole operation. The lock file lives
on the root filesystem (`/var/lock/tap-deploy.lock`), outside every mount the play manages: preparing
the data volume is itself a task, so a lock on the data volume could be taken on the root filesystem by
one run and on the mounted volume by another, and the two would not exclude each other. The installation
lock TAP's initializer takes in the database is separate and keeps its own purpose. A
pushed play that finds first boot still running waits for it; it never runs beside it. This is the host
half of the pipeline's one-operation rule ([`req-tap-aws-pipeline`](spec-tap-deploy-aws.md#driven-by-a-pipeline)): Ansible does
no coordination between concurrent invocations of its own.

**Convergence is proved by running, not by simulating.** Check mode is a
simulation, and a module that does not support it reports nothing, so `--check --diff` cannot show that a
second run changes nothing. The evidence is a real second execution at the same commit, after which the
installation identity (grid id), the schema version, the container start times (no restart) and the
queue's job activity (nothing ran because of the play) are unchanged, as well as the reported changed
count being zero.

**Interrupted runs.** An update can be cut off by the runner dying, the connection dropping or the host
rebooting. Ansible's `rescue` and `always` blocks do not run for an unreachable host, so recovery cannot
live in them: it lives in the update journal on the data volume
([`req-tap-aws-app-update`](#updating-tap-on-the-box)), which the next play reads first and either
completes or rolls back from.

The OS-specific steps (installing the engine and the Compose binary, the release-version lock, the FIPS
kernel flag, the agents) sit in one role, so moving between AL2023 and AL2027 changes that role and
nothing else.

Updates are in place: TAP, the database container and host packages change on the running instance
through their plays ([`req-tap-aws-app-update`](#updating-tap-on-the-box),
[`req-tap-aws-db-update`](#updating-the-database-container), [`req-tap-aws-os-update`](#updating-the-host)).
Replacing the instance is kept for a dead host, a move between Amazon Linux major releases, and
recovery ([`req-tap-aws-replacement`](spec-tap-deploy-aws.md#replacing-the-instance) (deferred, Issue# 1526 - tap)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-host-config-1 | Pinned Bootstrap | Proposed | User-data names one deploy-repository commit and installs `ansible-core` by version and hash; a branch or tag in its place is refused. | |
| req-tap-aws-host-config-2 | Converges | Proposed | A second real run of the playbook at the same commit reports no change, and the grid id, schema version, container start times and queue job activity are the same before and after it. | Not check mode: a real execution |
| req-tap-aws-host-config-3 | One OS Role | Proposed | Every task that differs between AL2023 and AL2027 lives in the OS role, and the rest of the playbook runs unchanged on both. | A test over the playbook |
| req-tap-aws-host-config-4 | One Play On The Host | Proposed | A play pushed while first-boot `ansible-pull` (or another play) holds the execution lock waits for it and does not run any task until the lock is released; the lock file is on the root filesystem, outside every mount the play manages, and is held from before the first task (data-volume preparation included) to the end of the operation. | |
| req-tap-aws-host-config-5 | Interrupted Run Recovers | Proposed | Killing the runner, dropping the connection, and rebooting the host, each at the named boundaries of an update (after the dump, after the image pull, mid-migration, after the health gate), leaves a box the next play completes or rolls back to a healthy release, with the journal recording which. | `rescue`/`always` alone do not satisfy this |

### The Image Is The Only TAP Artifact
----
RID: `req-tap-aws-image-only`

Status: `Backlog`

**Later hardened phase, not phase 1 (aws-box Q96b, 2026-12-04).** Phase 1 is a staging box whose TAP
code is a git checkout bind-mounted into the app image ([Phase 1 Is Staging](spec-tap-deploy-aws.md#phase-1-is-staging),
[`req-tap-aws-runtime`](#the-staging-runtime)), so the property this requirement names, that the image
is the only TAP artifact, does not hold there and is not claimed. It returns with the hardened
product-image phase, whose parked pieces are Issue# 1661 - tap (a declared writable package layer) and
Issue# 1665 - tap (baking from a record with no plugins). What phase 1 keeps of it: TAP runs only inside
containers, never in the host's own Python ([`req-tap-aws-staging-2`](#working-on-the-staging-box)), every
image is named by digest ([`req-tap-aws-runtime-6`](#the-staging-runtime)), and the record's plugins are
pinned by commit (below). The text that follows is the hardened phase's.

TAP code runs on the box only inside containers: the release's app image (`tap-web` by digest,
unmodified), `tap-db`,
`tap-nginx` ([`req-tap-aws-tls-edge`](#the-tls-edge-tap-nginx)), and the plugins the customer's boot
record installs into the app container at boot
([`req-tap-aws-boot-record`](#booting-a-customer-record)), into the declared writable package layer
of Issue# 1661 - tap. The playbook never runs `pip`, `uv` or a plugin install of TAP on the host, and
the host has no Python environment holding TAP. Its only host Python is Ansible's own.

**The box is not hermetic (ruled 2026-12-02).** A customer arrives with their own boot record, which
they may write with an assistant's help, and the box boots it, pulling its plugins from the internet
at their pinned commits. A baked product image with every plugin inside, and the strict-egress mode
that depends on it, are a later road for buyers who need them, not the default.

Three properties ride on running TAP only in containers, and a host install would lose each one:

1. **The FIPS boundary.** The images run crypto through the pinned OpenSSL FIPS provider with
   system-wide activation, and `tap.fips` refuses to start unless the declared mode is the enforced
   one (`Dockerfile` header, `docker/activate-fips-system-wide.sh`, `req-fips-pedantic-install`).
2. **The verified-digest chain.** Every image is attested by its build workflow and scanned
   (`publish-images.yml`, `trivy-nightly.yml`, `req-tap-bake-attest`).
3. **Pinned plugins, checked at boot.** Pre-boot installs each plugin at the 40-hex commit its record
   entry names, so a re-pointed tag cannot change what boots
   ([`req-boot-bootstrap-install-commit-pin`](spec-tap-boot-bootstrap.md)), and the crypto-BOM gate
   runs over everything installed before TAP serves (`tap/crypto_bom.py`). A baked product image's
   install manifest (`req-tap-bake-product-image-3`) is the stronger form, on the later road.

Running containers costs little on one host. The measurable cost is the bridge network's NAT on the
request path. Whether host networking removes enough of it to be worth binding Postgres and gunicorn
to loopback on the host's own namespace is [open decision D11](spec-tap-deploy-aws.md#open-decisions), to be settled by
measurement, not assumed.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-image-only-1 | No Host TAP | Backlog | The host's file system contains no TAP or plugin Python distribution outside the container engine's image store and the app container's writable package layer. | Later hardened phase (Issue# 1661 - tap); phase 1 holds the weaker `req-tap-aws-staging-2` |
| req-tap-aws-image-only-2 | Digest Or Refuse | Backlog | The runtime refuses to start a TAP container referenced by tag only; every image reference on the box is `name@sha256:…`. | Backlog with its requirement; phase 1 holds the same rule through `req-tap-aws-runtime-6` |

### Booting A Customer Record
----
RID: `req-tap-aws-boot-record`

Status: `Proposed`

The box boots one boot record ([`spec-tap-boot-v0.md`](spec-tap-boot-v0.md)) that the customer
provides: plugins, auth, population and the secrets it needs, in TAP's own validated format. For the
first pass the customer writes a full record. Layered overlays on a product record are deferred.

The record lives in its own git repository ([`req-tap-aws-repos`](spec-tap-deploy-aws.md#three-repositories)), and the
deployment names it in a required `boot_record` variable with no default (ruled 2026-12-03): the
repository URL, the record's path, a 40-hex commit and the record's sha256. A branch or tag is refused,
because it can move while the variable stays the same. For a private repository, `boot_record.credential`
names a Secrets Manager secret (under the declared prefix) holding a read-only token for that one
repository. Because it sits under the app prefix, TAP's scoped identity can read it, the same identity
stage-0 uses to fetch the record. That is accepted under the trust-inside-TAP rule: the token only reads
one repository, and TAP's own code already holds the app's data access. The credential sits **beside** the pointer, never inside the record, which breaks the cycle
of a record that must be fetched before its own `secrets` section can be read. S3 is not a boot-record
source.

The fetch is the built stage-0 fetcher (`tap/boot_pointer.py`), run inside the app image on the host
(`docker run --rm <app image digest> python -m tap.boot_pointer …`), so nothing of TAP is installed on
the host. Today stage-0 reads a credential only from a `*.secret.json` file (`_resolve_token`), which
would put the token on disk. The box needs one core change: stage-0 accepts a pointer envelope and
resolves it in memory through `aws-secrets-source` under the scoped container identity
([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)), the same mechanism every other
secret uses, one step earlier (Issue# 1512 - tap). So `aws-secrets-source` is installed and the scoped
container-credentials service is running **before** the fetch, not after it
([`req-tap-aws-first-boot`](#first-boot-mints-everything), steps 3 and 4).

The playbook runs the fetch before the stack starts. It compares the record's canonical sha256
(`tap/boot_records.py`) with the declared one and refuses on a mismatch, keeps the verified copy at
`box/boot/<id>.boot.json` on the data volume, and the runtime definition bind-mounts it read-only at
`/app/boot/<id>.boot.json` with `TAP_BOOT_PROFILE=<id>`. That is the staging `spawn-session --boot-file`
and `--from` already do. Every later start uses the kept copy and re-checks its digest. A new record is
a change to `boot_record` in the environment repository, applied by an update run that fetches,
verifies and re-boots TAP on it, never picked up at start and never by replacing the instance.
`TAP_BOOT_FROM` ([`req-boot-bootstrap-command`](spec-tap-boot-bootstrap.md)) is not used on the box;
it remains the road for hosts without this machinery.

Pre-boot installs the record's plugins at their pinned commits into the venv volume at every start, as
on a development stack ([`req-tap-aws-runtime`](#the-staging-runtime)), resolving any private-repo credential
from the record's `secrets` section first ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)).
The record's plugin sources (the git hosts and the package index) are egress the box needs
([`req-tap-aws-network`](spec-tap-deploy-aws.md#ingress-and-egress)).

**What the commit pin does not cover.** Pre-boot runs `uv pip install git+<url>@<commit>`
(`tap/preboot.py`, `_uv_install_args`), so each plugin's own code is fixed by its commit, and core's
dependencies are fixed by the image's `uv.lock`. A plugin's **additional** transitive dependencies are
resolved from the package index at boot against the version ranges in its `pyproject.toml`, without hashes.
Plugin repos deliberately carry no lockfile: a plugin's `[tool.uv.sources]` would let its author override
the operator's pins (`tap/dependency_snapshot.py`, tap#664). So a republished or compromised transitive
package can change what boots on this road. Three things bound it:

- each boot records the installed closure, every distribution with its version, in the boot run record
  (`tap/dependency_snapshot.py` walks it), and `TAP-Status` reports when the closure differs from the
  previous boot's;
- the crypto-BOM gate refuses an unaccounted crypto provider in whatever was installed, but it is not a
  package-integrity check and the spec does not treat it as one;
- a record that needs integrity-locked dependencies uses `wheelhouse` sources (`--no-index` from a
  directory of pre-built, digest-checked wheels, `req-tap-plugin-arch-sources-6`) or the baked product
  image road, whose install manifest pins every wheel digest (`req-tap-bake-product-image-2`).

A record may be public, so it must hold no secret value. The record format has no field for one: the
`secrets` section carries pointers only. But other sections hold free-form configuration, and nothing
structural stops a customer typing a password into one. The credential-pattern scanner runs over the
record before the stack starts and refuses recognizable credentials. It is a backstop, not a proof: a
secret in an unrecognized format passes it. So the usage instructions and the record-writing skill say
plainly that every credential belongs in Secrets Manager, named from the `secrets` section, and that
anything else in the record is published with it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-boot-record-1 | Digest Or Refuse | Proposed | A fetched record whose sha256 differs from the declaration's is refused before any container starts, naming both digests. | |
| req-tap-aws-boot-record-2 | Re-Checked At Every Start | Proposed | Altering the kept copy on the data volume makes the next start refuse, naming the mismatch. | |
| req-tap-aws-boot-record-3 | Changed Only By An Update Run | Proposed | Merging a new `boot_record` into the environment repository and rebooting the box, without an update run, leaves the box on the old record; the update run then boots the new one. | Same rule as `req-tap-aws-declaration-6` |
| req-tap-aws-boot-record-4 | Pinned Plugins Boot | Proposed | A record whose install entries pin commits boots with exactly those commits installed, and the crypto-BOM gate passes before TAP serves. | |
| req-tap-aws-boot-record-6 | Closure Recorded | Proposed | Each boot's run record lists every installed distribution with its version, and `TAP-Status` reports a closure that changed since the previous boot. | The integrity limit of index-resolved dependencies, made visible |
| req-tap-aws-boot-record-5 | Recognizable Values Refused | Proposed | A record containing a value the credential-pattern scanner flags is refused before any container starts. | A backstop; the scanner cannot prove a record holds no secret |
| req-tap-aws-boot-record-7 | Private Records From S3 | Retired | Retired 2026-12-03: S3 is not a boot-record source; `-8` replaces it. | |
| req-tap-aws-boot-record-8 | Private Repository Token Beside The Pointer | Proposed | A record in a private repository boots with `boot_record.credential` naming a Secrets Manager token, and after the fetch no file on the host or in any container holds the token. | Needs stage-0 to resolve a sourced envelope |
| req-tap-aws-boot-record-9 | Moving References Refused | Proposed | A `boot_record` naming a branch or tag instead of a 40-hex commit, or without a sha256, is refused by the CLI before `plan`. | |

### Secrets From Secrets Manager, In Memory Only
----
RID: `req-tap-aws-secrets`

Status: `Proposed`

Every credential the box needs is named in the record's `secrets` section, which grows out of
`required_secrets` (tap#1498). An entry carries scope, key, kind and a least-privilege note, plus
`source` (`aws_secrets_manager`, or `disk` on other hosts) and `secret_id`, a Secrets Manager **name**,
never an ARN, so a record works in any account and region and publishes no account id. The section
covers collector and emitter credentials, install credentials for private plugin repos
(`tap_plugins.source`), and auth providers' client credentials (`tap_auth`). Non-secret auth
configuration (issuer, domains, `initial_admins`) stays plain in the record's `auth` section.

**No value is written anywhere (ruled 2026-12-02).** At each start the host writes **pointer**
envelopes generated from the section into `/run/tap-secrets`: `data` empty, `metadata.source` and
`metadata.source_ref` naming the secret. They hold nothing secret, and they are regenerated every start,
never kept on the data volume. TAP resolves each value in its own memory through the secret-source seam
(`tap/secret_sources.py`, `tap/runtime_secrets.py`, [`req-tap-plugin-depres-sources`](spec-tap-plugin-dependency-resolution.md)).
Every secret consumer, CARES's startup loader and pre-boot's install-credential path included, resolves
sourced values this way rather than reading `data` from the file; the build audits each one.

**The provider is installed, never baked (ruled 2026-12-03).** `aws-secrets-source` (released through
the wheel lane as `aws-secrets-source-vX.Y.Z`, allow-listed by name in core) is bootstrap-tier
([`req-tap-plugin-depres-bootstrap`](spec-tap-plugin-dependency-resolution.md)): it must be present before
anything needs a secret, including stage-0's fetch of a private record. On the phase 1 staging box it
installs through the existing bootstrap hook in `docker/entrypoint.sh` (`TAP_SECRET_SOURCE_DISTS`, run
ahead of pre-boot), which the runtime definition feeds the hash-locked requirements file the deploy
release pins, installed with `--require-hashes`, into the venv volume (aws-box Q96d). A container that
runs stage-0's fetch before the stack's first start needs the same install first (ruled 2026-12-04,
aws-box Q97a): that one-off container installs the same pinned file with `--require-hashes` into a
throwaway venv outside the image's, runs the fetch with it, resolves the token in memory through the
scoped container-credentials service exactly as `web` does, and discards the venv. Nothing but the
fetched record is written to the data volume, and a hash that differs fails the fetch. It does not come through the record's plugin list, which installs
only after the record is fetched. It is never added to `tap-web`, and there is no AWS-only image, so
core ships no cloud SDK. Unlike the record's plugin dependencies, which resolve from the index without
hashes ([`req-tap-aws-boot-record`](#booting-a-customer-record)), this package is hash-locked, because
it handles credentials.

**The container gets a scoped identity, not the instance's.** A host service serves the app containers
short-lived credentials through the SDKs' standard container-credential provider
(`AWS_CONTAINER_CREDENTIALS_FULL_URI` and an authorization token), the mechanism ECS task roles and EKS
Pod Identity use. The credentials are for the app secrets role ([`req-tap-aws-iam`](spec-tap-deploy-aws.md#narrow-roles)),
which may only call `secretsmanager:GetSecretValue` on the declared prefix. `imds.containers` stays
`denied` ([`req-tap-aws-imds`](spec-tap-deploy-aws.md#imdsv2-only-hop-limit-declared)), so no container holds the instance
role, and a compromised plugin can read only what TAP itself could, never write a backup or read the
declaration.

**That guarantee holds only under `imds.containers: denied`.** Under `allowed` (open decision D3),
every process in `web` can also reach the instance role through IMDS, so a compromised plugin is no
longer limited to `GetSecretValue` on the prefix. A box declared `allowed` still resolves secrets in
memory, but `TAP-Status` reports that the scoped-identity boundary is not in force, and the usage
instructions say so. `req-tap-aws-secrets-3` is tested under `denied`; under `allowed` its test asserts
the warning instead.

The declaration's `secrets.prefix` names the Secrets Manager prefix (for example `tap/acme/`). A record
whose `secret_id` falls outside it is refused before the stack starts. A rotated value takes effect at the
next restart, with no record change; pointing an entry at a different secret is a new record.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-secrets-1 | No Value On Any Filesystem | Proposed | With a known secret value stored in Secrets Manager and in use, a scan of the root volume, the data volume and every container's filesystem finds no copy of it. | Swap off, as EC2 instances ship |
| req-tap-aws-secrets-2 | Prefix Enforced | Proposed | A record whose `secret_id` lies outside the declared prefix is refused before any container starts; the app secrets role is denied `GetSecretValue` outside it. | Policy simulator |
| req-tap-aws-secrets-3 | Scoped Role Only | Proposed | Under `imds.containers: denied`, the only AWS identity available inside `web` is the app secrets role, which can call nothing but `GetSecretValue` on the prefix, and an IMDS token request fails; under `allowed`, `TAP-Status` reports that the boundary is not in force. | |
| req-tap-aws-secrets-4 | Rotation At Restart | Proposed | After a secret's value changes in Secrets Manager, the next restart uses the new value with no record change. | |
| req-tap-aws-secrets-5 | Every Consumer In Memory | Proposed | Each secret consumer resolves a sourced value through the seam; a pointer envelope with empty `data` works for collectors, emitters, auth providers and install credentials. | The consumer audit |
| req-tap-aws-secrets-6 | Provider Installed Pinned, Never Baked | Proposed | No image the box runs contains `aws-secrets-source`; the venv volume holds exactly the version the deploy release's hash-locked requirements file pins, installed through the entrypoint's bootstrap hook with `--require-hashes`, and an install whose hash differs is refused before pre-boot. | Phase 1 staging (aws-box Q96d); the hardened phase's writable package layer is Issue# 1661 - tap |

### The Staging Runtime
----
RID: `req-tap-aws-runtime`

Status: `Proposed`

Phase 1 runs a **staging** runtime ([Phase 1 Is Staging](spec-tap-deploy-aws.md#phase-1-is-staging), aws-box Q96d,
2026-12-04): production-grade in its server, its database and its edge, and changeable in its code and
packages, the way a development stack is.

The development `docker-compose.yml` itself is never run on the box. Two things in it stay off the box
because they are wrong for a box holding a customer's data: its build sections, and Postgres with
`fsync=off`, `synchronous_commit=off` and `full_page_writes=off` (`docker-compose.yml:45-95`,
[`req-tap-serving-durability`](spec-tap-serving.md#durability-tuning-is-confined-to-disposable-databases)).
Two others come onto it deliberately, because they are what lets people change a staging box: the source
tree bind-mounted into `web`, and the writable venv and uv cache volumes with their image-stamped seed
([`req-dev-multisession-volumes-one-image`](spec-dev-multisession.md#the-cache-and-venv-belong-to-one-image)).
The hardened shape that drops those two, the image's own environment with a read-only root
([`req-tap-bake-immutable-env`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images)), is
the later phase, and [`req-tap-aws-runtime-1`](#the-staging-runtime) waits for it in Backlog.

**TAP's code is a checkout on the data volume.** First boot clones tap at the release tag of the core
version the declared release names into `src/tap/` on the data volume
([`req-tap-aws-data-volume`](#the-data-volume)). tap is a public repository, so this clone needs no
credential; pushing back is the operator's credential, never the box's. The runtime definition bind-mounts
the checkout read-write at
`/app` in every app container, as the development compose mounts a worktree. The image supplies the
runtime: the interpreter, the pinned FIPS provider, the system libraries and the wheel seed. The checkout
supplies TAP's code and its `uv.lock`. From then on the checkout belongs to the people who work on the
box ([`req-tap-aws-staging`](#working-on-the-staging-box)): the playbook does not converge it, drift
does not report edits in it, and only an update moves it
([`req-tap-aws-app-update`](#updating-tap-on-the-box)).

**The venv and the uv cache are writable named volumes**, mounted at `/app/.venv` and at the image's
`UV_CACHE_DIR`, and kept by the entrypoint exactly as on a development stack: the stamp check empties
both when the image changes, an empty cache is seeded from the image's verified wheel seed, `uv sync`
brings the venv to the checkout's lock, the bootstrap secret source installs through its hook
([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)), and pre-boot installs the
record's plugins ([`req-tap-aws-boot-record`](#booting-a-customer-record)), at every start. They are
named volumes on the root volume, not part of the data volume's state: everything in them is rebuilt
from the image, the checkout and the record at the next start. A person who changes the lock and
restarts gets the new packages; one who runs a plain `uv sync` by hand prunes the record's plugins until
the next start reinstalls them.

The reference compose in `rampart-20x-playground-tap` (`deploy/compose.yml`) is the right starting
shape: two services by digest, an `installation` volume, and the initializer's re-key of the bootstrap
password. The box runs a short **staging definition** of that shape, which differs from it in these
named ways and no others:

| Reference compose (as built) | Box runtime (new) |
| --- | --- |
| `POSTGRES_PASSWORD: bootstrap-replaced-at-first-start`, a constant in a public file | A random bootstrap password generated on the box at first boot ([`req-tap-aws-first-boot`](#first-boot-mints-everything)) |
| `TAP_SERVE_PROFILE: development` | `production` ([`req-tap-serving-delta`](spec-tap-serving.md#the-devprod-delta-is-enumerated)) |
| `/app/logs` on a 64 MB tmpfs | `/app/logs` on the data volume, because file logs and boot run records belong in a backup ([`req-tap-backup-logs`](spec-tap-backup.md#file-logs)) |
| Port published on loopback for a laptop | gunicorn reachable only from the TLS edge, the containers at fixed addresses on the declared app subnet (aws-box Q87); Postgres published nowhere |
| Named volumes in the engine's store | Installation state in bind mounts into the data volume's fixed layout ([`req-tap-aws-data-volume`](#the-data-volume)); only the venv and uv cache stay named volumes |
| TAP's code from the image's `/app` | The checkout at `src/tap/` on the data volume, bind-mounted read-write at `/app` (phase 1) |
| No venv or cache volume | Writable `venv` and `uv_cache` named volumes, with the image-stamped seed (phase 1) |
| No restart policy | Restart on failure for every service, and the whole stack under one systemd unit ordered after the data volume's mount and the engine |
| Writable root | `web`'s root is not made read-only in phase 1: it writes to the checkout, the venv and the cache. `/run/tap-gunicorn` stays a tmpfs as it is today. The read-only root (`req-tap-bake-immutable-env-1`) arrives with the hardened phase; the edge already runs read-only ([`req-tap-aws-tls-edge`](#the-tls-edge-tap-nginx)) |
| No logging section | The declared log driver ([`req-tap-aws-logs`](#structured-logs-leave-the-box) (deferred, Issue# 1521 - tap)) |
| `max_connections=162`, `max_locks_per_transaction=512` as literals | The shipped `tap-db` configuration, unchanged; no lock-table override after `tap#1348` ([`req-tap-aws-postgres`](#postgres-in-the-shipped-container)) |

**The app containers.** The containers that run TAP's code against the database are the **app
containers**. Today there is one, `web`, which runs gunicorn and the Steady Queue supervisor side by
side (`docker/entrypoint.sh`). Splitting the queue workers and the scheduler into their own containers
from the same image is `tap#632`, the next build after `tap#1348` (ruled 2026-12-02). So that the split
needs no rework here, every rule in this spec that stops, starts, updates, fences, rolls back or
restore-tests `web` applies to **every app container**: they all run the same release digest, stop
together before `db`, and start together after it. No step stops some of them while another keeps
writing. The edge is not an app container. It holds no database connection, and it keeps serving the
maintenance page while the app containers are stopped. Each app container carries a role label in the
runtime definition, and the plays act on that label, never on the service name `web`.

**The queue starts in stages.** An app container's Steady Queue work starts in three stages, on every
host, and only the trigger for the last one differs:

1. **Schema.** The schema-floor preflight and `migrate`. No queue process runs.
2. **Preflight lane, then boot and gunicorn.** One worker starts on a `preflight` queue, to which
   collector `self_test_only` runs are routed, and only once it is running does boot start. So
   boot's collector preflight, and later `TAP-Preflight`, have a worker, while no real job can run:
   a self-test authenticates to its source and lands no data. The scheduler and the `default` queue
   stay held, so jobs already waiting in the queue stay where they are.
3. **Full queue.** The scheduler and the `default` worker start. On a development host or a
   Codespace (`TAP_QUEUE_STAGE3_TRIGGER=entrypoint`) the entrypoint fires it itself, before any
   boot runs, because a boot's `fire-collector` steps wait on the `default` worker. On the box
   (`host`) the host fires it (`manage.py queue_stage fire`),
   and only after the start's health gate passes. **Firing stage 3 on the box includes confirming
   it**: within the gate's declared time, the scheduler and the `default` worker must be registered
   with Steady Queue and heartbeating. Every operation that fires stage 3 (app update, database
   update, replacement) treats a stage 3 that does not come up as a failed gate, and records
   nothing as running until it is confirmed.

**The box's boot-time collections run after stage 3 (ruled 2026-12-03, Q76a).** A boot's
`fire-collector` steps wait on the `default` worker, which on the box starts only after the gate.
So the box boots in two halves: before the gate, `manage.py boot --collections defer` runs every
phase, the collector preflight included, and records each fire step as deferred; once stage 3 is
confirmed, the host runs `manage.py boot --collections only`, which fires just those steps. The
second half is bound to the first (ruled 2026-12-03, Q78a, Issue# 1593 - tap): each `--collections defer` boot
first writes its run id onto the queue tmpfs as this launch's first half, then writes its record,
which is required: if it cannot be written the boot stops. `--collections only` reads exactly that
run's record and refuses unless it is an `ok` defer run of the same profile carrying this launch's
id. A first half whose record never got written, or cannot be read, therefore stops the second
half instead of letting an earlier success stand, and a failed second half names nothing, so it
can be retried. A later first-half attempt also displaces the named one when its own run id could
not be written: `--collections only` refuses if this launch has a `defer` or `run` record newer
than the named run, and a defer attempt that cannot clear the old name records itself as aborted
(Issue# 1596 - tap). If the record directory refuses that record too, the attempt goes unrecorded
and an earlier success can still satisfy a later `only`; the boot logs it and fails, and the
operator must not run the second half until a first half succeeds (a named residual, accepted 2026-12-04, Q80). The two halves never overlap: each holds an exclusive lock on the queue tmpfs
for its whole run, and a second `defer` or `only` boot refuses at once rather than waiting. The entrypoint writes the launch id onto the same tmpfs at each start, and every
boot record carries it. The binding matters because the second half does not repeat the first
half's seed and configuration steps, so a first half that failed must stop it. It also re-checks
rather than trusts: it runs the same pre-write gates every boot runs (posture, plugin data, the
file store, the typed tables' columns), refuses unless stage 3 is confirmed for this launch, and
runs the collector preflight again, skipping a collector that is not ready now. Stage 3 counts as confirmed only for queue processes on this host
that registered after this launch's stage-3 flag was written; the flag sits on the container's own
tmpfs, which a restart empties, so rows an earlier launch left behind never confirm a new one.
Every other host keeps `--collections run` (the default), and fires stage 3 before boot (Q76b).

**Restore-test mode runs no queue process at all**, not even the preflight lane
([`req-tap-aws-restore-test`](#restores-are-tested-on-a-schedule) (deferred, Issue# 1525 - tap)): a self-test executes restored
plugin code and authenticates as the real installation, which that mode exists to prevent. Boot
runs there with its collector preflight declared off and no `fire-collector` step.

So a release that fails its gate has run no scheduler tick and no `default`-queue job before a
rollback: no collection landed and nothing was emitted under it. Its only outbound contact is each
collector's self-test, which authenticates to the source, performs no collection and records only
its own result (`req-tap-cares-collector-self-test-16`). Built in tap#1488: the entrypoint runs
two Steady Queue supervisors. Stage 2's (`TAP_QUEUE_SUPERVISOR=preflight`) runs only the
`preflight` worker, with no dispatcher and no recurring scheduler. Stage 3's (`full`) starts when
the stage-3 flag appears on the container's `/run/tap-queue` tmpfs: `manage.py queue_stage fire`
writes it, and `manage.py queue_stage confirm` is the host's single check that the scheduler and
`default` workers, the dispatcher and the recurring scheduler are registered and alive (by Steady
Queue's own alive threshold). The host polls that check within its gate. It is a
contract row ([`req-tap-aws-contract`](spec-tap-deploy-aws.md#the-deployment-contract)), not a check for this deployment. The
`preflight` worker is one more queue process, so the derived connection budget
([`req-tap-aws-postgres`](#postgres-in-the-shipped-container)) counts it. After `tap#632`, stage 3 is starting the
worker and scheduler containers, which the host does only after the gate.

The systemd unit is the only way the stack starts. It starts on boot, stops `web` before `db` on
shutdown within the container stop allowance that
[`req-tap-serving-budgets`](spec-tap-serving.md#the-four-time-budgets) derives, and refuses to start
when the declaration is missing or invalid.

The definition is a Compose file run by the Docker Compose plugin, under one systemd unit that runs
`docker compose up` and `docker compose down` (ruled 2026-12-01). Compose is the same shape as the
reference compose, and it updates one service while the other keeps running (`docker compose up -d
--no-deps db` leaves `web` alone), which [`req-tap-aws-db-update`](#updating-the-database-container)
relies on.

Compose is not packaged in the AL2023 repositories (see [Development](spec-tap-deploy-aws.md#development)), so the playbook installs one
pinned release of the plugin, checks it against that release's published checksum, and lists it in the
host SBOM. Every service sets `pull_policy: never` and names its image by digest, so Compose makes no
network connection on the box: images reach the engine only through the playbook's pull, and Compose
starts what is already there. That keeps the plugin, a third-party Go binary, out of the TLS path, and
the crypto inventory records it as out of boundary for that reason.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-runtime-1 | No Development Shape | Backlog | The box's runtime definition has no build step, no volume at `/app/.venv`, no bind mount of source, and no `fsync`, `synchronous_commit` or `full_page_writes` override. | Later hardened phase (aws-box Q96b; Issue# 1661 - tap, Issue# 1665 - tap). Phase 1 is staging and keeps the source mount and venv volume on purpose; `-9` holds what survives |
| req-tap-aws-runtime-2 | Production Profile | Proposed | `web` runs with `TAP_SERVE_PROFILE=production` and `DEBUG=false`. | |
| req-tap-aws-runtime-3 | Survives Reboot | Proposed | After a reboot, the stack is serving again with no operator action and the same grid id. | |
| req-tap-aws-runtime-4 | Clean Stop | Proposed | A host shutdown stops `web` before `db`, and Postgres logs a clean shutdown. | |
| req-tap-aws-runtime-5 | Database Unpublished | Proposed | No port of `db` is reachable from outside the engine's network namespace. | |
| req-tap-aws-runtime-6 | Compose Pinned And Offline | Proposed | The box carries one Compose plugin version, checked against its published checksum at install and listed in the host SBOM; every service sets `pull_policy: never` and an image by digest. | Enforced by a test over the shipped runtime files |
| req-tap-aws-runtime-7 | App Containers Move Together | Proposed | Every container that runs TAP's code carries the app role label and the same release digest, and no play stops or starts an app container by service name or leaves one running while another is stopped, except that the queue-running containers start at stage 3 of the staged queue start. | A test over the runtime definition and the runbooks; holds unchanged after `tap#632` |
| req-tap-aws-runtime-9 | Staging Shape | Proposed | The box's runtime definition has no build step and no `fsync`, `synchronous_commit` or `full_page_writes` override; its only source mount is the checkout at `src/tap/` on the data volume, at `/app`; and its only named volumes are the venv at `/app/.venv` and the uv cache at the image's `UV_CACHE_DIR`. | Phase 1 (aws-box Q96d). Enforced by a test over the shipped runtime files |
| req-tap-aws-runtime-10 | Checkout At The Declared Release | Proposed | The deploy release pins the core tag AND the full commit it names, as images are pinned by digest. After first boot, `src/tap/` is a git checkout whose `HEAD` is that pinned commit; a tag that now names a different commit is refused before anything starts, naming both; and the update journal records the commit. | PR 1668 review: a moved tag must not change what a box runs under the same release |
| req-tap-aws-runtime-11 | Volumes Follow The Image | Proposed | On the box, starting `web` on a new image digest empties and re-seeds the venv and uv cache volumes by the development stack's stamp rules, and pre-boot reinstalls the record's plugins before TAP serves. | `req-dev-multisession-volumes-one-image` on the box |
| req-tap-aws-runtime-8 | Queue Starts In Stages | Proposed | Until stage 3 is fired, no scheduler tick and no `default`-queue job runs, even with jobs pending, while a collector self-test completes on the `preflight` queue; on a development host stage 3 fires in the entrypoint, before boot, with no host action; on the box a `--collections defer` boot runs the preflight and fires no collection, and `--collections only` after stage 3 fires them. | Seed a pending job before start. Core mechanism built (tap#1488); the box's proof is the proving run |
| req-tap-aws-runtime-12 | Workers Return Without A Play | Proposed | When the stack starts with no play holding the host execution lock (a reboot or a manual restart), the stack's unit fires stage 3 once `web` is ready and is not reported started until stage 3 is confirmed, within the plays' health-gate budget; when a play holds the lock, the unit leaves stage 3 to the play, which fires it after its record boot and health gate. | A x1 reboot came back with no scheduler or default workers (2026-12-07). Proved on x1 by reboot after the fix |

### Working On The Staging Box
----
RID: `req-tap-aws-staging`

Status: `Proposed`

A phase 1 box is a staging server that people work on (aws-box Q96, 2026-12-04). A person reaches it
over the declared access channel ([`req-tap-aws-access`](#declared-access-channels)) and gets a normal
git checkout of tap to work in ([`req-tap-aws-runtime`](#the-staging-runtime)). In that session they, or
an agent they run there, may:

- read and edit TAP's code in the checkout;
- restart the stack through its systemd unit, which is how an edit takes effect, since gunicorn runs
  the production serve profile and does not reload;
- change TAP's dependencies in the checkout's `pyproject.toml` and `uv.lock`, which the next start's
  sync applies to the venv volume;
- commit, and push fixes to GitHub to be reviewed and merged like any other change.

**The operator's responsibility (addendum, 2026-12-04).** What the box provides is the checkout and the
access to it. Everything about how that work travels is the operator's, the same as on any developer's
machine, and TAP builds nothing for it:

- **GitHub credentials.** How a person or agent on the box authenticates to GitHub to fetch and push
  is up to them. No credential for it is in the declaration, the record or the Terraform module.
- **Keeping local changes visible against `main`.** Whether the box's changes are committed, pushed,
  or opened as pull requests, and how anyone else learns of them, is up to the people working there.
- **Reconciling with `main`.** Rebasing, merging or dropping local work before or after an update is the
  operator's decision.

The one guarantee the deployment makes about that work is that an update never discards it silently
([`req-tap-aws-app-update-15`](#updating-tap-on-the-box)).

**What does not change.** The box's declared shape (the declaration, the record, the release, the
network, the roles) is still changed, in the supported workflow, only through the pipeline
([`req-tap-aws-pipeline`](spec-tap-deploy-aws.md#driven-by-a-pipeline)). A person on the box who edits the kept boot record
has changed nothing the box will run, because its digest is re-checked at every start
([`req-tap-aws-boot-record-2`](#booting-a-customer-record)); an edit to the kept declaration, a file the
playbook owns, is reported by the next drift run ([`req-tap-aws-pipeline-4`](spec-tap-deploy-aws.md#driven-by-a-pipeline)).
TAP still runs only inside containers. The
production-grade parts listed in [Phase 1 Is Staging](spec-tap-deploy-aws.md#phase-1-is-staging) are not relaxed for a person
on the box.

A person's shell carries root on the host, so an agent run there reaches whatever that person can,
including a running container's memory. That is the accepted residual of a staging box, and it is why
the session is logged ([`req-tap-aws-access-4`](#declared-access-channels)). TAP itself grants the agent
nothing ([`req-ai-readonly-v0`](spec-ai-integration.md)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-staging-1 | Change, Restart, Serve | Proposed | A person in a session over the declared channel edits a file in the checkout, restarts the stack through its systemd unit, and the box serves the change, with the grid id unchanged and readiness passing. | |
| req-tap-aws-staging-2 | No Host Install | Proposed | The host's own Python environments hold no TAP or plugin distribution; TAP's code on the host is the checkout on the data volume, and its installed packages are in the venv volume, used only inside the app containers. | The phase 1 form of `req-tap-aws-image-only-1` |
| req-tap-aws-staging-3 | Packages Update At Start | Proposed | A dependency change committed to the checkout's `uv.lock` is installed in the venv volume at the next start, and the record's plugins are installed again by pre-boot before TAP serves. | |
| req-tap-aws-staging-4 | Commit And Push Possible | Proposed | In a session on the box, `git commit` in the checkout succeeds, and with a GitHub credential the operator supplies, `git push` to a branch succeeds over outbound 443. | The credential is the operator's, never the deployment's |
| req-tap-aws-staging-5 | Declared Shape Not Changed By Hand | Proposed | Editing the kept boot record on the box and restarting makes the start refuse, naming the digest mismatch; a start reads the declaration only from the last applied copy the pipeline wrote, never from the environment repository's working files; on a staging box the everyday role holds host root, so nothing on the box can stop that role changing the copy (a boundary staging gives up, stated in Phase 1 Is Staging), and the next drift run fails naming any change to it; and editing a file in the checkout does neither. | Builds on `req-tap-aws-boot-record-2`, `req-tap-aws-declaration-6` and `req-tap-aws-pipeline-4` |

### The Data Volume
----
RID: `req-tap-aws-data-volume`

Status: `Proposed`

The data volume is a separate EBS volume, encrypted with the installation's KMS key
([`req-tap-aws-kms`](spec-tap-deploy-aws.md#encryption-keys-are-declared)), mounted by filesystem label at
`/var/lib/tap`. Its layout is fixed. One row, `plugin-data/`, is not a directory of this volume: it is
the mount point of the plugin data volume (below), which the containers bind like any other row.

| Path | Holds | Mounted as |
| --- | --- | --- |
| `postgres/` | The Postgres data directory | `tap-db` `PGDATA` |
| `installation/` | The initializer's state store: identity, progress, minted secrets | `TAP_INSTALLATION_DIR` ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)) |
| (none) | Secret envelopes are not kept here: pointer envelopes are regenerated at every start into `/run/tap-secrets`, and values never leave TAP's memory ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)) | `TAP_SECRETS_ROOT` (`/run/tap-secrets`, `tap/settings.py:330`) |
| `files/` | The file store | `TAP_FILES_ROOT` ([`spec-tap-file-store.md`](spec-tap-file-store.md)) |
| `plugin-data/` | Plugin data directories, on the plugin data volume mounted here (below) | `TAP_PLUGIN_DATA_ROOT` |
| `logs/` | File logs and boot run records | `/app/logs` |
| `tls/` | Certificates, keys and ACME account state | the TLS edge |
| `box/backups/` | The nightly dumps and their `.digest` files, kept to the declared count ([`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots)) | host tools only; no container mounts it |
| `src/tap/` | The git checkout of tap that the app containers run (phase 1, staging) | `/app` in every app container, read-write ([`req-tap-aws-runtime`](#the-staging-runtime)) |
| `staging/` | Scratch space for host tools | host tools only |
| `box/` | The declaration copy, the verified boot record (`box/boot/`), the dumps (`box/backups/`), the running release, the update journal | host tools; `box/boot/<id>.boot.json` bind-mounted read-only into the app containers |

Plugin data has its own volume (aws-box ruling, 2026-12-06): a second encrypted EBS volume, with the
same key and sizing rules as the data volume, mounted by filesystem label at `/var/lib/tap/plugin-data`
inside the data volume. This way a plugin's corpus, such as a vulnerability database, can neither fill
the installation's own state nor set the data volume's size. Its size is a required launch setting with
no default ([`req-tap-aws-sizing`](spec-tap-deploy-aws.md#sizing-and-vertical-scaling)), chosen from the installed plugins' declared
data needs. Core's mount gate (`req-tap-plugin-datadir-mount-gate`) accepts it as it accepts any
mounted root.

The engine's image store stays on the root volume. Images are replaceable from the release, and
keeping them off the data volume keeps its snapshots to the installation's own state.

The box refuses to start the stack when `/var/lib/tap` is not a mount of a volume other than the root
volume, so a missing attachment can never put a new, empty installation on the root disk. Whether it
also refuses when the volume's grid id differs from one the declaration names is
[open decision D17](spec-tap-deploy-aws.md#open-decisions).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-data-volume-1 | Not On Root | Proposed | With the data volume detached, the stack does not start, and the box logs that `/var/lib/tap` is not a separate mount. | |
| req-tap-aws-data-volume-2 | Layout Fixed | Proposed | Every container state path in the table is a bind mount of its row's path on the host (for `plugin-data/`, the plugin data volume's mount point), and no state path is a named volume in the engine's store; the venv and uv cache, which every start rebuilds from the image, the checkout and the record, are the only named volumes. | Phase 1 staging adds the checkout row and the two volumes |
| req-tap-aws-data-volume-3 | Encrypted | Proposed | The Terraform module creates the data volume and the plugin data volume encrypted with the installation's KMS key, and refuses a customer-supplied unencrypted volume for either. | Plugin data volume added 2026-12-06 (tap#1765) |
| req-tap-aws-data-volume-4 | Plugin Data Separate | Proposed | `/var/lib/tap/plugin-data` is a mount of the plugin data volume, not a directory of the data volume; with it detached the stack does not start. The Terraform module creates it encrypted with the installation's KMS key, at a size the declaration sets. | aws-box ruling 2026-12-06 |

### First Boot Mints Everything
----
RID: `req-tap-aws-first-boot`

Status: `Proposed`

Nothing the box is built from holds a credential of any kind: not the stock image, the user-data, the
deploy repository, the environment repository, the Terraform plan or state, or the pipeline's logs. No
password (hashed or not), no private key, no SSH authorized key, no token, no AWS access key. That is
TAP's rule ([`req-tap-bake-installation-identity`](spec-tap-baked-instance.md#identity-belongs-to-the-installation):
nothing installation-specific is baked), applied to every input of this deployment.

First boot is the user-data bootstrap running the playbook locally
([`req-tap-aws-host-config`](#configured-on-the-host-by-ansible)), in this order, each step recorded in
the update journal on the data volume:

1. **Validate the declaration.** Undeclared or invalid: stop here.
2. **Prepare the data volume, then the plugin data volume.** Format each only when it carries no
   filesystem at all; a volume with a filesystem but no TAP layout or label is refused, never formatted.
   The host mounts the data volume at `/var/lib/tap`, then the plugin data volume by its label at
   `/var/lib/tap/plugin-data`, and checks that this is a mount of its own, not a directory of the data
   volume. The stack's unit requires both mounts and checks them again before Compose starts
   ([`req-tap-aws-data-volume-4`](#the-data-volume)). Core's mount gate cannot do this check: inside the
   container, a bind of a plain directory also looks like a mounted volume.
3. **Install the host's pieces**: the engine, Compose, the host tools and the agents for the declared
   channels, each pinned by the deploy release; pull the release's images by digest from the declared
   registry; and clone tap at the declared release's core tag into `src/tap/` on the data volume
   ([`req-tap-aws-runtime`](#the-staging-runtime)). `aws-secrets-source` is not a host piece: it
   installs into the venv volume through the entrypoint's bootstrap hook, pinned and hash-checked
   ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)).
4. **Start the scoped container-credentials service**
   ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)), so a private record's token
   can be resolved in memory by the fetch that follows.
5. **Fetch and verify the boot record**, keep it in `box/boot/`, and write the pointer envelopes its
   `secrets` section names ([`req-tap-aws-boot-record`](#booting-a-customer-record)). The record
   declares the installation's identity
   ([`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity),
   tap#1731): the box's record declares `grid_id: "mint"` and points `secret_key` at a `secrets` entry
   (`{"secret": "tap.installation:secret_key"}`, kind `django_secret_key`, source
   `aws_secrets_manager`, `secret_id` under the deployment's prefix, such as `tap-ami-x1/secret-key`).
   A record without the block stops the start.
6. **Generate the bootstrap database password** from the kernel's CSPRNG into a root-only file on the
   data volume. The reference compose's constant `bootstrap-replaced-at-first-start` never appears on
   the box. The initializer re-keys the database away from it on its first run, as it does today
   (`req-tap-bake-installation-identity-1`), and the file is then emptied.
7. **Obtain the TLS certificate** for the declared mode ([`req-tap-aws-tls`](spec-tap-deploy-aws.md#tls-modes)). The box
   does not serve TAP over plain HTTP while it waits.
8. **Start the stack**, with `TAP_FIRST_ADMIN_LINK=none` (`req-tap-bake-initializer-10`) and
   `TAP_INSTALLATION_DIR` naming `installation/`. Because the record declares a value the initializer
   keeps, the `web` container's start runs the initializer (`python -m tap.initialize run`,
   `docker/entrypoint.sh`) before pre-boot, in the plain tap-web image the box runs: the image type
   decides nothing. It activates the installation: a new grid id and role passwords, minted from
   `secrets` and written to `installation/` (`tap/initialize.py`). The secret key is not minted on the
   box: every process resolves it into memory from Secrets Manager through the pointer, at each start,
   and it is never written to the data volume. Pre-boot then installs the record's plugins, and boot
   runs under the installation lock.
9. **Issue no first-admin link.** With an identity provider declared, the first admin signs in through
   it ([`req-tap-aws-idp`](#identity-provider-at-first-boot)); without one, the link is minted on request,
   as [`req-tap-aws-first-admin`](#the-first-admin-comes-from-the-identity-provider).

The instance id is never the trigger for minting. A replacement instance given the same data volume
finds an activated installation and mints nothing
([`req-tap-bake-installation-identity`](spec-tap-baked-instance.md#identity-belongs-to-the-installation)).
A replacement record may name the kept grid id instead of `mint`; it is adopted only where the data
volume's installation and database already carry it, and any other id refuses the start, naming both.

**A secret key is shared only for replacement.** Two live boxes whose records point at the same
`secret_key` accept each other's sessions, CSRF tokens and signed links. Each box gets its own Secrets
Manager entry; a replacement points at the box it replaces, and the replaced box is stopped first.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-first-boot-1 | No Credential In What Builds The Box | Proposed | The credential-pattern scanner and a search for private keys, `authorized_keys` content and password hashes over the rendered user-data, the Terraform plan and state, the deploy and environment repositories and the pipeline run's logs find nothing. | Run in the sandbox end-to-end; the scanner is a backstop, not a proof |
| req-tap-aws-first-boot-2 | Two Boxes Share Nothing | Proposed | Two boxes applied from one deploy release have different bootstrap passwords, `SECRET_KEY`s (each record points at its own Secrets Manager entry), role passwords and grid ids. | Extends `req-tap-bake-installation-identity-2` to this deployment |
| req-tap-aws-first-boot-3 | Bootstrap Retired | Proposed | After first boot completes, the bootstrap password no longer authenticates to Postgres and its file is empty. | |
| req-tap-aws-first-boot-4 | Replacement Mints Nothing | Proposed | A new instance attached to an activated data volume starts with the existing grid id and secrets, and its initializer reports `skipped` or `finish`, never `activated`. | |
| req-tap-aws-first-boot-5 | Never Formats Data | Proposed | First boot refuses a data volume that has a filesystem without the TAP layout, and does not format it. | |
| req-tap-aws-first-boot-6 | Credentials Before Fetch | Proposed | On a box whose record lives in a private repository, the journal shows the container-credentials service started before the record fetch, and the fetch succeeds with no token written to disk. | |
| req-tap-aws-first-boot-7 | Does Useful Work And Survives A Reboot | Proposed | After first boot, a collector that needs no customer credentials collects a small source, the result shows on a page, the host is rebooted, and afterwards the grid id and the collected result are unchanged. | Part of X1 (ruled 2026-12-03) |

### The First Admin Comes From The Identity Provider
----
RID: `req-tap-aws-first-admin`

Status: `Proposed`

Today the initializer's Finish prints a one-time admin enrolment link to stdout on first activation,
valid for an hour (`tap/initialize.py`, `[i1a6]`). On a laptop that is fine. On the box, stdout is a log
other people read, so the link, a bearer credential for the first admin, must not be printed there.

On the box the initializer issues **no** link: the box declares `TAP_FIRST_ADMIN_LINK=none`
(`req-tap-bake-initializer-10`). The first admin comes from the identity provider
instead ([`req-tap-aws-idp`](#identity-provider-at-first-boot)): the record's `initial_admins`, or a
`group_roles` mapping to `tap_admin`, makes the right person an admin on their first sign-in, and a group
mapping counts as a declared admin path for TAP's last-admin rule (Issue# 1514 - tap). There is no
first-admin secret, no enrolment play and no Secrets Manager grant for one (ruled 2026-12-03).

**Break-glass.** When the identity provider is broken or misconfigured, an operator opens a native Session
Manager shell (the break-glass path, [`req-tap-aws-access`](#declared-access-channels)), runs
`manage.py enroll_admin --if-admin-exists add --print-token` inside `web`, redeems the link immediately,
then confirms it is spent (a second use is refused). The link is single-use and short-lived. It does appear in that session's recorded transcript, which is
accepted: by the time anyone could read the transcript, the link is used or expired. Further admins are
invited inside TAP by an admin.

A passkey enrolled on the box, through break-glass or later by an admin, is bound to the declared
`hostname` as its relying-party ID, and the IdP's redirect URI is registered for it too. Changing the hostname later orphans every passkey, so the
declaration's `hostname` is a field the box refuses to change once a passkey exists
([`req-tap-aws-declaration`](spec-tap-deploy-aws.md#the-box-declaration)).

**A box with no identity provider (George, Q135 a, 2026-12-07; Backlog: no deployment needs it yet).**
A box may run with passkeys only: the boot record's `auth` section declares no provider and
`local_password_enabled: false`, and the declaration's `login_url` names TAP's passkey page
(`/auth/passkey/login/`). TAP closes self-registration on every install (`is_open_for_signup` is false),
so on such a box a person gets an account only from a one-time passkey invitation.

The first admin's road is then a declared choice, never inferred from the record: when this is built,
the declaration gains a required `first_admin`, with no default (it is not in the first-pass schema and
not in [the declaration's field table](spec-tap-deploy-aws.md#the-box-declaration) until then), which is `idp` (the first admin comes from the identity
provider, as above) or `operator-link`. With `operator-link`, the box still declares
`TAP_FIRST_ADMIN_LINK=none`, so no link is ever printed to a log. After first boot an operator opens a
native Session Manager shell and runs `manage.py enroll_admin --email <them> --if-admin-exists refuse
--print-token` inside `web`. The person opens the printed one-time link on the declared hostname,
registers a passkey and lands as admin. `--if-admin-exists add` mints further admins the same way. The
link is single-use and short-lived, and it appears in that session's transcript, accepted on the same
reasoning as break-glass: by the time anyone could read it, it is used or expired. The pipeline does not
mint it: `TAP-EnrollFirstAdmin` stays retired, because its output would carry the link.

What is missing before this is useful beyond admins: TAP has the gated invitation mint
(`tap_auth.invitations.mint_invitation`, behind `auth.manage_users`) but nothing calls it, so an admin
cannot yet invite a non-admin user. That is a TAP feature (an admin's "Invite user" with a chosen role),
not a deployment change, and it is not filed while no deployment needs it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-first-admin-1 | Not In The Log | Proposed | After first boot, no enrolment token appears in the container log or the journal. | Search for the token's shape |
| req-tap-aws-first-admin-2 | Minted On Request | Retired | Retired 2026-12-03: the first admin comes from the IdP; `TAP-EnrollFirstAdmin` is removed. | |
| req-tap-aws-first-admin-3 | Not In The Pipeline's Output | Retired | Retired 2026-12-03 with `TAP-EnrollFirstAdmin`. | |
| req-tap-aws-first-admin-5 | Secret Removed | Retired | Retired 2026-12-03: there is no `first-admin-link` secret. | |
| req-tap-aws-first-admin-6 | Read By Operator Only | Retired | Retired 2026-12-03: there is no `first-admin-link` secret. | |
| req-tap-aws-first-admin-7 | First Admin Only | Retired | Retired 2026-12-03 with `TAP-EnrollFirstAdmin`; break-glass uses `--if-admin-exists add` deliberately. | |
| req-tap-aws-first-admin-8 | Break-Glass Works | Proposed | With the IdP made unreachable, an operator in a native Session Manager shell mints a link with `enroll_admin --if-admin-exists add --print-token`, enrols a passkey on the declared hostname, and lands as an admin; a second use of the same link is refused. | |
| req-tap-aws-first-admin-4 | Hostname Locked | Proposed | An apply refuses a changed `hostname` on an installation that has any enrolled passkey, naming the consequence. | |
| req-tap-aws-first-admin-9 | First-Admin Road Declared | Backlog | A declaration without `first_admin`, or with a value other than `idp` or `operator-link`, is refused, naming the field. `idp` with a boot record that declares no provider, or `operator-link` with one whose `login_url` is not the passkey page, is refused at first boot, naming both. | Q135 a |
| req-tap-aws-first-admin-10 | Operator Link Stays Out Of Logs | Backlog | On an `operator-link` box, after first boot no enrolment token appears in the container log, the journal, the pipeline run's log or the Run Command history; the only link is the one an operator mints in a native Session Manager shell, and a second use of it is refused. | |
| req-tap-aws-first-admin-11 | Passkey Box Signs In | Backlog | On a box with no provider, an anonymous request to `/` lands on the passkey page, the operator-minted link enrols a passkey bound to the declared hostname, and that person signs in as admin with no password path offered. | |

### Identity Provider At First Boot
----
RID: `req-tap-aws-idp`

Status: `Proposed`

The box boots ready for people to sign in through the customer's identity provider, with no step after
boot (ruled 2026-12-03). The boot record's `auth` section declares one `openid_connect` provider: allauth's
stock OpenID Connect app, configured, not TAP code (Issue# 1513 - tap). Its entry names:

- `server_url`, the IdP's issuer, required, with no default;
- `scopes`, the scopes the sign-in asks for, required, with `openid` and no default
  (`req-tap-auth-google-oidc-13`). Okta releases its reserved `groups` claim only when `groups` is
  requested; a custom token claim (the sandbox's `tap-groups`) is not tied to a scope;
- `domain_source` (`hd` or `email`), required whenever `allowed_domains` is set, with `email_verified`
  mandatory either way;
- `groups_claim`, the claim that carries group membership, required whenever `required_groups` or
  `group_roles` is set (Issue# 1514 - tap);
- `required_groups` (a login needs at least one) and `group_roles` (IdP group to human-assignable TAP
  roles, re-evaluated at every login, so a group removal removes the role at the next sign-in);
- `initial_admins`, add-only, as the first-admin path
  ([`req-tap-aws-first-admin`](#the-first-admin-comes-from-the-identity-provider)).

The client credential is a Secrets Manager pointer in the record's `secrets` section
([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)), filled by the operator. The
Terraform module outputs the exact redirect URI to register at the IdP, derived from the declared
`hostname`, and the box reaches the IdP over the first pass's outbound 443
([`req-tap-aws-network`](spec-tap-deploy-aws.md#ingress-and-egress)). The provider's boot self-test runs with
`critical_for_boot`, so a misconfigured IdP stops boot rather than the first login.

**The login page is declared (George, 2026-12-06).** The declaration's `login_url` is required, with no
default, and reaches `web` as `TAP_LOGIN_URL`, which sets both where the login wall sends a visitor and
where logout lands (`tap/settings.py`). A box whose only sign-in is the IdP names the provider's start
page, for example `/auth/oidc/okta/login/`, so nobody is offered TAP's passkey page, which such a box does
not use. The provider page keeps its one Continue click: TAP starts external sign-ins on POST only
(`SOCIALACCOUNT_LOGIN_ON_GET=False`), which guards against login forgery.

**Okta first.** X1 is proved against an Okta Workforce Identity org (ruled 2026-12-03): the customer's
recipe is an OIDC web application with the printed redirect URI, user or group assignments, and a groups
claim. The pipeline's unattended sign-in uses a dedicated test user whose password is a CI secret and
who is in `tap-viewers` only and keeps MFA on, with a TOTP factor whose seed is a CI secret (aws-box Q128b, 2026-12-06). A Cognito user pool, which each run can
create and destroy, is added for ongoing CI only after Okta is demonstrated.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-idp-1 | Signs In Through The IdP | Proposed | On a fresh box whose record declares the provider, a user in `initial_admins` (or a mapped admin group) signs in through the IdP and lands as an admin, with no step after boot. | Okta first |
| req-tap-aws-idp-2 | Redirect URI Printed | Proposed | The module's output names the redirect URI, and it is the one allauth expects for the declared hostname and provider id. | |
| req-tap-aws-idp-3 | Bad IdP Stops Boot | Proposed | A record whose `server_url` does not answer discovery, or whose client credential is missing, stops boot with the provider named. | |
| req-tap-aws-idp-4 | Group Removal Takes Effect | Proposed | Removing the test user from the mapped admin group in the IdP removes the admin role at that user's next sign-in. | |
| req-tap-aws-idp-5 | Login Page Declared | Proposed | A declaration without `login_url`, or with one that is not a local path (one or more non-empty segments, each ending in `/`, with no scheme, no host and no `//`), is refused, so the login wall can never redirect off the box; on a box that declares the IdP's start page, an anonymous request to `/` redirects there, and so does logout. | Proved on x1 2026-12-07 |

### Declared Access Channels
----
RID: `req-tap-aws-access`

Status: `Proposed`

How the pipeline and people reach the box is a declared list, `access.channels`, drawn from `ssm`,
`ssh` and `teleport`, with no default (ruled 2026-12-03). At least one is required, several may be
enabled together (a common pair is `teleport` for people and `ssm` for the pipeline), and each refuses
to apply without its settings. `ssh` and `teleport` are SSH, and Ansible runs over them as a pushed
play (ruled 2026-12-03). **`ssm` is not SSH (aws-box Q131, 2026-12-07):** the CLI sends the play's
inputs through SSM Run Command and the play runs **on the box**, as first boot does. The first build
pushed over SSH tunnelled through `AWS-StartSSHSession` with an EC2 Instance Connect key, and on AL2027
SELinux refuses the Instance Connect helper inside sshd, so every login failed (Issue# 1802 - tap):

| Channel | How SSH reaches the box | Keys | Box side | Needs |
| --- | --- | --- | --- | --- |
| `ssm` | No SSH: SSM Run Command (`AWS-RunShellScript`) hands the box the declaration and the pinned deploy commit, and the box runs the play locally; the CLI follows the run's log to its recap | None: no key is pushed and none persists | The SSM agent; unless `ssh` is also declared, sshd (if present) listens on localhost only and there is no security-group rule for 22 | IAM only: `ssm:SendCommand` with `AWS-RunShellScript` on the instance and `ssm:GetCommandInvocation`; no network path from the runner |
| `ssh` | Direct to port 22 | Short-lived certificates signed by a declared user CA (`TrustedUserCAKeys`), or declared authorized keys; passwords off | sshd on 22, open only to declared source CIDRs | A runner or bastion inside the network: a hosted runner cannot reach an internal box |
| `teleport` | Through the customer's Teleport proxy, with the SSH configuration Machine ID (`tbot`) writes | Short-lived certificates from the cluster; the pipeline's `tbot` joins through Teleport's GitHub OIDC join method | A pinned Teleport agent, checked against its hash, joining with the IAM join method (no static join token), carrying declared labels; sshd stays off, since Teleport brings its own SSH service | The proxy address, the join token's name, the agent version and the labels |

Nothing is reachable on TCP 22 from outside the box unless `ssh` is declared. The Teleport path is built
from Teleport's own documentation and proved in the field later (ruled 2026-12-03).

**What runs over a channel.** The pipeline runs only the deploy repository's allow-listed operations,
each a play in the playbook behind one CLI subcommand
([`req-tap-aws-pipeline`](spec-tap-deploy-aws.md#driven-by-a-pipeline)). The set is:

| Operation | CLI | Does | Changes state |
| --- | --- | --- | --- |
| `TAP-Status` | `deploy status` | Declaration validity, running release, container states, `manage.py health --set readiness --json`, last backup | No |
| `TAP-Preflight` | `deploy preflight` | The boot record's collector and secret preflight | No |
| `TAP-Apply` | `deploy apply` | Apply a reviewed declaration change ([`req-tap-aws-declaration`](spec-tap-deploy-aws.md#the-box-declaration)) | Yes |
| `TAP-BackupNow` | `deploy backup` | [`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots) | Writes a dump and starts a snapshot |
| `TAP-Update` | `deploy update-tap` | [`req-tap-aws-app-update`](#updating-tap-on-the-box) | Yes |
| `TAP-UpdateDatabase` | `deploy update-db` | [`req-tap-aws-db-update`](#updating-the-database-container) | Yes |
| `TAP-UpdateHost` | `deploy update-host` | [`req-tap-aws-os-update`](#updating-the-host): patches in the window, or a move to a newer release version the release index lists | Yes |
| `TAP-GrowVolume` | `deploy grow-volume` | [`req-tap-aws-sizing`](spec-tap-deploy-aws.md#sizing-and-vertical-scaling): grow the data volume's filesystem after an EBS resize | Yes |
| `TAP-InstallCertificate` | `deploy install-certificate` | [`req-tap-aws-tls`](spec-tap-deploy-aws.md#tls-modes) | Yes |
| `TAP-Restart` | `deploy restart` | Restart the stack through its systemd unit | Yes |

Each operation's parameters are typed and pattern-checked by the CLI before a play runs; none accepts
a free-form command. The table is the complete first-pass set: a requirement that needs another
operation adds it here. `TAP-Replace` and `TAP-RestoreTest` arrive with instance replacement and
restore testing (Issue# 1526 - tap, Issue# 1525 - tap); until then the CLI refuses them, naming the
issue. State-changing operations run only behind the pipeline's approval gate.

This table bounds what the pipeline *asks* the box to do. It does not bound what the apply role *can* do
once it holds a session: that role is a privileged host administrator, and its protections are the ones
[`req-tap-aws-pipeline`](spec-tap-deploy-aws.md#driven-by-a-pipeline) names, around the session rather than inside it.

**What is recorded, honestly (ruled 2026-12-03; `ssm` revised 2026-12-07).** On the `ssm` channel,
Systems Manager records each Run Command invocation, its principal and the commands it ran; the play
writes its full output to a per-run log on the box (`/var/log/tap-deploy-update-<run>.log`), and the CLI
prints each task and the recap into the pipeline run's log. `AWS-RunShellScript` runs any shell, so the
apply role is a privileged host administrator on this channel exactly as on the others
([`req-tap-aws-pipeline`](spec-tap-deploy-aws.md#driven-by-a-pipeline)).

**What the command carries.** The Run Command's script is built by the CLI only from validated values:
the 40-hex deploy commit, the declaration after schema validation (sent base64-encoded, with its
sha256), and fixed paths. No operator-supplied text reaches the shell
([`req-tap-aws-access-3`](#declared-access-channels)).

**Preparing an update takes the host lock.** Before the play starts, the CLI's Run Command writes the
declaration under review and checks out the pinned deploy commit, both under a non-blocking hold of the
host execution lock ([`req-tap-aws-host-config-4`](#configured-on-the-host-by-ansible)). If a play already holds the
lock the command changes nothing and refuses, so no running play has its checkout or declaration swapped.
The lock is released between that preparation and the play taking it, so the play closes the gap: under
the lock, before anything else, it refuses unless the pushed declaration has the sha256 the CLI sent and
the checkout is at the pinned commit. Of two overlapping updates, at most one proceeds, on its own
inputs.

**A shell for a person** uses a separate role or Teleport role, assumed through a logged path the
customer controls (for example MFA and a ticket). On a phase 1 staging box it is the ordinary way people
work on the box, not only break-glass: they sign in, change the checkout, run an agent, restart the
stack and push fixes ([`req-tap-aws-staging`](#working-on-the-staging-box)). On an `ssm` box it is a **native**
Session Manager shell (not SSH), whose transcript Session Manager does record, to CloudWatch Logs with
KMS session encryption. A deployment that needs audited interactive sessions beyond that uses the
`teleport` channel, which records sessions. An `ssh` session's authentication lands in the journal,
which ships with the host's logs.

**Port forwarding** to the TLS edge, for a box with no route from the user's network, is a diagnostic
road: a passkey enrolled through it is bound to `localhost`, not to the declared hostname. On the
Marketplace appliance it is the supported road to TAP
([`req-tap-aws-appliance-access`](spec-tap-deploy-aws-marketplace.md#ssm-only-access)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-access-1 | Nothing On 22 Unless Declared | Proposed | On a box without `ssh` declared, a port scan from outside the instance finds nothing on TCP 22, and sshd (where the `ssm` channel runs it) listens on loopback only. | |
| req-tap-aws-access-2 | Shell Only For Pipeline And Break-Glass | Proposed | Only the pipeline's apply role and the break-glass role may start a session, send a command or push a key to the box; every other role the module or account set-up creates is denied `ssm:StartSession`, `ssm:SendCommand` and `ec2-instance-connect:SendSSHPublicKey` on it. | IAM policy simulator |
| req-tap-aws-access-3 | Typed Parameters | Proposed | Every operation's parameters carry a pattern or an allowed list; a parameter containing a shell metacharacter is rejected by the CLI before any play runs. | |
| req-tap-aws-access-4 | Sessions Logged | Proposed | A native Session Manager break-glass shell's transcript (`ssm`) or a recording (`teleport`) lands in the declared destination; an `ssm` update's Run Command invocation and principal are recorded, its play output is in the per-run log on the box, and its tasks and recap are in the pipeline run's log; an `ssh` login's authentication record reaches the shipped logs. | No transcript is claimed for an `ssm` update beyond the Run Command record and the play's own output |
| req-tap-aws-access-5 | Table Is The CLI | Proposed | The CLI's state-changing subcommands are exactly the operations in this table. | A test compares the CLI with the table |
| req-tap-aws-access-6 | Channel Declared | Proposed | A declaration without `access.channels`, with an unknown channel, or with a channel missing its settings is refused, naming what is missing. | |
| req-tap-aws-access-7 | No Standing Key | Proposed | On an `ssm` or `teleport` box, no `authorized_keys` entry persists after a pipeline run; an `ssm` update pushes no key at all. | |
| req-tap-aws-access-8 | SSM Update Runs On The Box | Proposed | On an `ssm` box, `deploy update-tap` opens no SSH connection and needs only `terraform` and the AWS CLI on the runner; it exits with the play's result, read from the recap; it fails when the play ends without one, when the recap shows a failed or unreachable host, or when any of its Run Command invocations ends in a status other than success. | aws-box Q131; Issue# 1802 - tap. Proved on x1 2026-12-07 (`ok=83 failed=0`) |
| req-tap-aws-access-9 | Overlapping Updates Do Not Mix | Proposed | An `ssm` update sent while a play holds the host execution lock changes neither the deploy checkout nor the pushed declaration, and refuses naming the lock; of two updates submitted back to back, a play whose prepared declaration or checkout was replaced before it took the lock refuses before any other task, naming which. | Code review of tap-deploy-aws PR 2, 2026-12-07 |

### The TLS Edge (`tap-nginx`)
----
RID: `req-tap-aws-tls-edge`

Status: `Proposed`

gunicorn's sync workers handle one request at a time, which is what makes TAP's connection budget a
derivation ([`req-tap-serving-server`](spec-tap-serving.md#the-production-server)). It is also why
gunicorn should not face the network directly: a slow client holds a worker for as long as it likes.
So TLS terminates in a **buffering edge** in front of gunicorn on the box, which also enforces the
request size and header time limits, sets HSTS, and redirects HTTP. The edge is the `tap-nginx`
container (named `tap-edge` until 2026-12-02).

**Behind an ALB the edge stays (ruled 2026-12-02).** An ALB routes on host and path, so it reads a
request's headers before it opens anything to a target; whether it buffers a slow request body is not
documented by AWS. `tap-nginx` buffers the whole request by default. It also serves the maintenance
page while an update has the app containers stopped (an ALB with no healthy target answers 502), is
the HTTPS endpoint the ALB re-encrypts to, answers the ALB's health check, and keeps one shape for boxes
with and without an ALB. `req-tap-aws-tls-edge-3` is run through the ALB with and without `tap-nginx`,
and the result recorded in [Development](spec-tap-deploy-aws.md#development), so the slow-body question is settled by measurement.

The edge is a crypto provider, so it falls under the FIPS standing filter: every provider that can
execute in the artifact is the validated module, a validated equivalent, proven unreached, or
explicitly out of boundary ([`spec-fips.md`](spec-fips.md)). And the serving spec forbids a server that
introduces a crypto provider ([`req-tap-serving-server-crypto`](spec-tap-serving.md#the-server-introduces-no-crypto-provider)).
That rules out an edge written in a language that brings its own TLS stack unless its module is
accounted for.

Two placements satisfy this, a third was weighed. **Option 1 is ruled (2026-12-02, D2).**

1. **A TAP-built edge image**: nginx on the same pinned Wolfi base with the same pinned OpenSSL FIPS
   provider and system-wide activation, scanned by the crypto-BOM gate and attested like `tap-web`.
   One crypto module for every TLS hop on the box.
2. **Host nginx from Amazon Linux**, using the host's OpenSSL, which is FIPS-validated when the host runs in
   FIPS mode. No new image, but TLS then runs outside TAP's crypto-BOM and on a second module.
3. **gunicorn terminating TLS itself** with the container's FIPS OpenSSL. Listed because it was asked
   about, but it does **not** satisfy this requirement: with no buffering, `-tls-edge-1` and `-3`
   cannot pass. Choosing it means replacing this requirement, not picking an option within it.

Open-source nginx needs no commercial edition for this. NGINX Plus is sold as FIPS-compliant only
because it uses the operating system's OpenSSL in FIPS mode; nginx does no cryptography of its own in
either edition. Probed 2026-12-02: Wolfi's `nginx-mainline` 1.31.10, built against the shared OpenSSL 4.0.3
libraries `tap-web` already ships, was run on `tap-web` with `ssl_ciphers ALL`. The library and the
FIPS module are versioned separately: Wolfi's current libssl and libcrypto (4.0.3) load TAP's frozen
FIPS provider (3.5.9, `fips.so`, see [FIPS On The Box](#fips-on-the-box)), which `openssl list
-providers` in that image reports as active. In that run a non-FIPS client was refused
ChaCha20-Poly1305 (TLS 1.2 and 1.3), X25519 and X448, while AES-GCM, P-256 and `X25519MLKEM768`
were accepted, and both nginx processes mapped `fips.so`. So the edge inherits `tap-web`'s FIPS claim
word for word: covered by the pinned provider's certificate (CMVP #5586 at 3.5.9), or "not
CMVP-validated as shipped" whenever the pin moves to an uncertified version (D17).

The edge image is `tap-nginx`, built from the same digest-pinned Wolfi base, the same `ossl-builder`
stage (`docker/build-openssl-fips.sh`) and the same activation script
(`docker/activate-fips-system-wide.sh`) as `tap-web`, with nginx and the ACME client added and nothing
else: no Python, no TAP code.

The TLS policy is fixed by the edge, not by each mode: TLS 1.2 and 1.3 only, and the policy printed
by `TAP-Status`. The published image is the FIPS build, and its suites are pinned to the
FIPS-approved AES-GCM ones whatever the mode (ECDHE-ECDSA AES-GCM for TLS 1.2, `TLS_AES_*_GCM_*` for
TLS 1.3). Its key-exchange groups are the commercial profile: the ML-KEM hybrids `X25519MLKEM768`
and `SecP384r1MLKEM1024`, then P-384 and P-256. The `cnsa2` profile (`SecP384r1MLKEM1024` and P-384
only) is Issue# 1492 - tap. As built, the edge pins OpenSSL 4.0.4 (all three packages), newer than
the 4.0.3 probed above.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-tls-edge-1 | Gunicorn Not Exposed | Proposed | gunicorn's port is reachable only from the edge. | |
| req-tap-aws-tls-edge-2 | Provider Accounted | Proposed | The edge's crypto provider appears in the box's crypto inventory with its validation status, and in FIPS mode a non-approved suite offered by a client is refused. | Executes a handshake and observes the refusal, per `spec-fips.md` |
| req-tap-aws-tls-edge-3 | Slow Client Bounded | Proposed | A client that sends headers one byte per second, and one that sends a request body one byte per second, does not hold a gunicorn worker. | Run direct and through the ALB, with and without `tap-nginx`; record all four |
| req-tap-aws-tls-edge-4 | HSTS And Redirect | Proposed | Responses carry HSTS, and a plain HTTP request is redirected to HTTPS. | |
| req-tap-aws-tls-edge-5 | Edge Built Like Web | Proposed | `tap-nginx` is built from the same base digest, `ossl-builder` stage and activation script as `tap-web`, with no Python and no TAP code, and its SBOM lists nginx. | A test over the Dockerfiles |
| req-tap-aws-tls-edge-6 | Edge Crypto Inventory | Proposed | The edge's crypto-BOM finds no provider other than the FIPS module and OpenSSL's own, and, once an ACME mode is built, its SBOM lists the ACME client. | Split from `-5` (PR 1637 review): the first image carries no ACME client (ruled 2026-12-04, Q85a; added by name with an ACME mode), and the crypto-BOM scan of the edge image is Issue# 1644 - tap |

### Renewal Is Watched
----
RID: `req-tap-aws-tls-renewal`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1522 - tap. Certificate expiry becomes a metric with an alarm, read from the served certificate, and a renewal reloads without a restart. In the first pass the ALB's ACM certificate renews itself and the `tls-self-issued` backend certificate is re-minted at every start, so nothing on the box needs renewing.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-tls-renewal-1 | Served, Not Stored | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1522 - tap. | |
| req-tap-aws-tls-renewal-2 | Expiry Alarmed | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1522 - tap. | |
| req-tap-aws-tls-renewal-3 | Reload Not Restart | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1522 - tap. | |
| req-tap-aws-tls-renewal-4 | ACM Renewal Applied | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1522 - tap. | |

### Structured Logs Leave The Box
----
RID: `req-tap-aws-logs`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1521 - tap. TAP's JSON log lines leave the box for a declared destination (CloudWatch Logs first), so evidence and incidents outlive the box. Until it is taken up, logs stay in the container engine's journal on the box, reachable over the declared channel.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-logs-1 | JSON On The Box | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1521 - tap. | |
| req-tap-aws-logs-2 | Same Object, Same Scrub | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1521 - tap. | |
| req-tap-aws-logs-3 | Declared Lever | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1521 - tap. | |
| req-tap-aws-logs-4 | Delivered | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1521 - tap. | |
| req-tap-aws-logs-5 | Never Blocks | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1521 - tap. | |

### SIEM Ingestion
----
RID: `req-tap-aws-siem`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1523 - tap. The box's logs and TAP's reserved security signals route to a customer SIEM (a CloudWatch subscription, OpenTelemetry, syslog or Splunk HEC), with the reserved signals as routable fields. It depends on logs leaving the box (Issue# 1521 - tap).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-siem-1 | Signal Metrics | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1523 - tap. | |
| req-tap-aws-siem-2 | Splunk Route Works | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1523 - tap. | |

### Health, Metrics And Alarms
----
RID: `req-tap-aws-health-metrics`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1524 - tap. Host probes publish the `manage.py health` verdict and host and Postgres metrics to CloudWatch, with a shipped alarm set. In the first pass the image's `HEALTHCHECK` runs the readiness set ([`req-tap-aws-runtime`](#the-staging-runtime)) and the pipeline checks health over the declared channel.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-health-metrics-1 | Readiness Published | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1524 - tap. | |
| req-tap-aws-health-metrics-2 | Missing Is Breaching | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1524 - tap. | |
| req-tap-aws-health-metrics-3 | Auto Recovery | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1524 - tap. | |
| req-tap-aws-health-metrics-4 | No Unauthenticated Endpoint Added | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1524 - tap. | |

### A Local Dump And Locked Snapshots
----
RID: `req-tap-aws-backup`

Status: `Proposed`

The box takes two kinds of backup, because they answer different failures, and keeps both without an
S3 bucket (ruled 2026-12-03). This is GitLab's own pattern for a single server: a local backup archive,
uploading it optional, and EBS snapshots documented as the alternative (see [Development](spec-tap-deploy-aws.md#development)).

**Layer 2: a nightly application-consistent dump, on the data volume.** On a declared cadence a host
timer (a systemd unit the playbook installs) produces the full-backup archive of
[`spec-tap-backup.md`](spec-tap-backup.md) (`create`, with the forensic default and a reason) into
`box/backups/`, with its `.digest`, and keeps the declared number of them. Until the backup command is
built, the box runs the same primitive the archive's database member uses (`pg_dump -Fc`,
[`req-tap-backup-database`](spec-tap-backup.md#the-database)) and writes a manifest in the archive's
shape. No container mounts `box/backups/`, so only a host process writes a dump. This layer survives a
Postgres major-version change and a move to another installation, and is the portable copy a snapshot
cannot give.

**Layer 1: AWS Backup snapshots of the data volume and the plugin data volume, under Vault Lock.** An
AWS Backup plan snapshots both volumes on a declared cadence, timed after the dump, into a vault with
Vault Lock and the installation's KMS key. The plugin data volume is included because the plugins that
use it declare their data `durability=state` (grype and vuln_mosaic), and nothing on it is excluded
from backup. Each snapshot is point-in-time for its own volume. The two volumes are not one point in
time, so plugin data restores as of its own snapshot, and nothing newer than that snapshot is promised
(see [the failure model](spec-tap-deploy-aws.md#the-single-host-failure-model)). The data volume's snapshot carries Postgres's data directory, the file store, the
installation's identity and the latest dump, all at once:
the live database crash-consistent, and the dump application-consistent. Postgres with `fsync` on (which
[`req-tap-aws-runtime`](#the-staging-runtime) guarantees) recovers from a crash-consistent copy the
way it recovers from a power cut. AWS Backup offers application-consistent snapshots only for Windows
VSS; on Linux the dump is what supplies application consistency, which is why the two are scheduled
together. Snapshots are taken by AWS Backup's own role, which neither the instance nor the pipeline can
act as, and Vault Lock stops anyone deleting a recovery point early. The module also turns on EBS's
account-level block on public snapshot sharing, so a snapshot cannot be made public by mistake.

Layer 1 is the **frozen-containers tier** that [`req-tap-backup-tiers`](spec-tap-backup.md#three-tiers-one-name-each)
names and leaves to a later spec, built for one box: it restores the machine, down to the Postgres
data-file format, and it carries secrets. It is encrypted with the declared key and is treated
as secret-bearing everywhere it is copied.

The dump obeys the backup spec's secret rules: a scheduled backup never includes secret values
([`req-tap-backup-periodic-1`](spec-tap-backup.md#scheduled-backups)). Restoring from it alone therefore
needs the customer to re-provision credentials (the `provision-secrets` procedure), which the restore
procedure states. Credentials kept in AWS Secrets Manager survive regardless.

**A gap in the backup spec this exposes.** The full-backup archive layout
([`spec-tap-backup.md`](spec-tap-backup.md), Archive Layout) has members for the database, boot
profile, identity, plugins, secrets and logs, and none for the **file store** or **plugin data
directories**. The seed format already carries both
([`req-tap-bake-seed`](spec-tap-baked-instance.md#the-seed)), and graph rows without their file bytes
"would look valid and be broken". Layer 2 needs both members; this spec asks the backup spec to add
them rather than inventing its own.

**Who triggers it.** The backup spec puts scheduled backups on the grid as a TAP schedule
([`req-tap-backup-periodic`](spec-tap-backup.md#scheduled-backups)). On the box the trigger is the host
timer, so the dump and the snapshot run in one known order. See [Conflicts](spec-tap-deploy-aws.md#conflicts-and-gaps-with-existing-specs).

**Before every update** both layers run, and the update waits for both
([`req-tap-aws-app-update`](#updating-tap-on-the-box)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-backup-1 | Snapshot Restores | Proposed | A new box given a volume made from a data-volume snapshot taken under write load starts, Postgres recovers, the grid id matches, and every entity-type row total lies between the totals committed just before the snapshot was requested and just after it was created. | Bracketed, since a crash-consistent snapshot is not a transaction boundary |
| req-tap-aws-backup-2 | Dump Kept With Digest | Proposed | Each scheduled dump lands in `box/backups/` with its `.digest`, `verify --expected-digest` on it passes, and only the declared number are kept. | |
| req-tap-aws-backup-3 | No Secrets In The Dump | Proposed | A scheduled dump contains no secret value; the backup spec's leak gate runs on it. | `req-tap-backup-secrets-1` |
| req-tap-aws-backup-4 | Failure Is Loud | Backlog | Deferred 2026-12-03 with health metrics and alarms; see Issue# 1524 - tap. In the first pass, `deploy status` reports the last dump and snapshot and their outcome. | |
| req-tap-aws-backup-5 | Files Carried | Proposed | A box restored from Layer 2 alone serves every file entity's bytes. | Depends on the backup spec adding the members |
| req-tap-aws-backup-6 | No Overwrite | Retired | Retired 2026-12-03 with the S3 bucket; `-7` and `-8` replace it. | |
| req-tap-aws-backup-7 | Dump In Every Snapshot | Proposed | The newest recovery point's volume holds the newest dump that completed before it was taken, and that dump verifies against its `.digest`. | |
| req-tap-aws-backup-8 | No Public Snapshot, No Container Writer | Proposed | The account's public snapshot sharing is blocked, and no container's mounts include `box/backups/`. | |

### Restores Are Tested On A Schedule
----
RID: `req-tap-aws-restore-test`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1525 - tap. A scheduled pipeline run restores the latest snapshot into a confined scratch box and records a verifiable pass or fail, bootstrapping from a recovery artifact set in the declared registry and running in an inspection mode with no live credentials, so it works with the original git and package services unavailable.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-restore-test-1 | Checks Recorded | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-2 | Catches A Bad Backup | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-6 | Archive Sandboxed | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-3 | Acts On Nothing | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-4 | Cleans Up | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-5 | GovCloud Too | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-7 | Scratch Box Confined | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-9 | Restores Without Origin Services | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |
| req-tap-aws-restore-test-8 | Dump Restored Offline | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1525 - tap. | |

### Updating TAP On The Box
----
RID: `req-tap-aws-app-update`

Status: `Proposed`

An update moves a box from one release manifest to another. It is the `TAP-Update` operation
(`deploy update-tap`), a pipeline run of the playbook over the declared channel behind the approval gate,
never a person typing commands, and every step is written to the update journal on the data volume
before and after it runs, the way the initializer records its phases
([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)).

**The journal's authority is off the box.** A rollback that applied a migration replaces the data
volume from the pre-update snapshot, which erases every journal entry written after it. And anything on
the box can be rewritten by whatever ran on it, so a host-side copy cannot be what a rollback trusts. The
authority is the pipeline's own run record: before each step runs, the play writes the journal entry to
the pipeline run (an entry in the run's log and a run artifact the CI system keeps, which the box cannot
alter), and only then to the data volume and to an advisory mirror on the root volume. A re-run first
fetches the previous run's journal artifact for this installation. It uses the box's copies only where
they agree with it; any disagreement (a `rollback-complete` the pipeline never recorded, a missing
`rollback-started`) stops the run and asks a human, naming both records. A re-run whose authoritative
journal shows `rollback-started` without `rollback-complete` finishes the rollback; it never retries the
update.

Updating TAP is replacing its `web` container in place; the host is only where it runs, and is
patched on its own ([`req-tap-aws-os-update`](#updating-the-host)). Replacing the instance is not an
update road ([`req-tap-aws-replacement`](spec-tap-deploy-aws.md#replacing-the-instance) (deferred, Issue# 1526 - tap)). Ruled 2026-12-01.

**On a phase 1 staging box the checkout moves with the release.** The app containers run the checkout
on the data volume ([`req-tap-aws-runtime`](#the-staging-runtime)), so an update that changes the core
version also moves the checkout to the target release's core tag, and a rollback returns it to the
commit it ran before. People may have changed that checkout
([`req-tap-aws-staging`](#working-on-the-staging-box)), so before step 3 the run checks it: when the
checkout has uncommitted changes, untracked files, or commits not contained in the target release, the
update **stops** before any state changes, names what it found, and changes nothing. It never discards
local work on its own, by reset, checkout, stash or clean. What happens next is the operator's decision:
they commit, push, move or drop the work, and run the update again (aws-box Q96 addendum, 2026-12-04). A
boot-record-only bump does not move the checkout, and is not stopped by local changes.

New images always come from the declared registry by digest
([`req-tap-aws-registry`](spec-tap-deploy-aws.md#images-from-a-declared-registry)); a box that cannot reach a public registry
uses the customer's mirror. The same holds for `db` updates. The run:

An update is also how a **boot-record bump** reaches the box: a change to the environment repository's
`boot_record` (a new commit and digest, with no new image) runs the same operation. Its activation point
is fixed: steps 1 to 4 as below (the new record is fetched and verified in step 2 and kept beside the
running one, never replacing it), then step 5 re-boots TAP on the new record, which installs its plugin
set; the gate and queue release follow unchanged. Until step 5, the box runs the previous record.

1. **Verify** the target manifest's attestation and signer, the required-stop rule, and that the
   running `tap-db` is inside the target's supported range. Refuse on any failure, before any state
   changes, naming the stop or the `tap-db` update to take first.
2. **Fetch** the images by digest from the declared registry, and check each digest after pulling.
   Nothing is retagged. For a record bump, fetch the new record, verify its digest and keep it beside the
   running one.
3. **Stop the app containers** (`web` today). Downtime starts here and the edge serves a maintenance
   page. `db` stays up. The Steady Queue supervisor runs only in app containers, so from here no
   request and no background job writes.
4. **Back up**: a Layer 2 dump, then a Layer 1 snapshot ([`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots)),
   waited on until both complete. Because the box takes a whole-volume snapshot here, TAP's own
   pre-migrate dump ([`req-boot-snapshot`](spec-tap-boot-v0.md#pre-migrate-snapshot)) is turned off
   on the box explicitly, in the runtime definition, with this reason; it is never left to a default.
5. **Start the app containers on the new digest** through stage 2 of the staged queue start (no
   scheduler, no `default` worker), and, if the target manifest names a different edge digest,
   replace the edge with it too, keeping the previous edge image for rollback; a rollback restores both
   together. `web`'s start runs the schema-floor preflight, `migrate` under the
   installation lock, and boot's Finish, exactly as today (`docker/entrypoint.sh`). The journal records
   whether any migration applied.
6. **Gate on health**: readiness passes, the edge answers on the hostname, and `TAP-Preflight` passes
   on the `preflight` queue, within a declared time.
7. **Release the queue**: fire stage 3 only once the gate has passed, and wait, within the gate's
   declared time, until the scheduler and the `default` worker are registered with Steady Queue and
   heartbeating. Only then **record** the new release as running. If they do not come up, the update
   has failed and rolls back like a failed gate. The previous release's images stay on the box until the
   next update, for rollback.

**Rollback** depends on whether the schema moved, which the journal knows:

- **No migration applied**: start the app containers on the previous release identity, staged and gated
  the same way: the previous image digests **and** the previous boot record, with its plugins reinstalled
  from the closure recorded at the last good boot (the exact versions then installed), so a failed
  record-only bump runs the old record and its recorded closure again, not only the old image. The
  closure is exact versions, not hashes: transitive dependencies resolve from the index unhashed (ruled
  Q28), so a version republished upstream since the last good boot is not caught here.
- **A migration applied**: TAP does not promise that older code runs against a newer schema, and its
  migrations are forward-only. The run stops the stack, replaces the data volume with one made from
  step 4's snapshot, and starts the previous release. The replacement goes through Terraform, never out
  of band: the module keeps data volumes in a map keyed by generation, and the rollback run adds a new
  generation created from the step-4 snapshot, points the attachment at it by changing the active key,
  and applies; the previous generation's volume stays in the map, detached, until a later reviewed
  cleanup removes it. So the next plan after a rollback proposes no destroy or replace. Because `web` stopped before the backups were
  taken, nothing was written after the snapshot, so an immediate rollback loses nothing. A rollback after the box has served
  users on the new release loses what they wrote, and the run says so and waits for a reviewer's approval.

There is one release on the box, whose app containers start together and run `migrate` once under the
installation lock, so migrate-once-per-deploy (`tap#1017`) and the
multi-host initializer concerns do not arise here; they belong to the HA tier.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-app-update-1 | Verify Before Touch | Proposed | An update to a manifest with a bad attestation changes nothing on the box: same containers, same images, no snapshot. | |
| req-tap-aws-app-update-2 | Writes Fenced Before Backup | Proposed | The journal shows every app container (today `web`, with the queue supervisor inside it) stopped before either backup began, and both backups complete before any app container starts on the new digest. | |
| req-tap-aws-app-update-3 | Rollback Without Migration | Proposed | A release whose `web` fails readiness and applied no migration is rolled back to the previous digest automatically. | |
| req-tap-aws-app-update-4 | Rollback With Migration | Proposed | A release that applied a migration and then fails its gate is rolled back by restoring the step-4 snapshot, and the box serves the previous release with the pre-update entity counts. | |
| req-tap-aws-app-update-5 | Resumable | Proposed | Killing the run at any step and re-running it resumes from the journal and reaches either the new release or the old one, never a mix. | |
| req-tap-aws-app-update-6 | Offline Bundle | Retired | Retired 2026-12-03 with the bundle road; a customer registry mirror serves boxes with no public registry (`req-tap-aws-registry`). | |
| req-tap-aws-app-update-7 | Database Untouched | Proposed | A TAP update leaves `db` running on the same digest throughout, with no Postgres restart in its log. | |
| req-tap-aws-app-update-8 | Road Required | Retired | Retired 2026-12-03 with `updates.tap_road`; `req-tap-aws-registry-1` requires the registry instead. | |
| req-tap-aws-app-update-11 | Queue Up Before Recorded | Proposed | An app update, a database update or a replacement whose scheduler or `default` worker fails to start after stage 3 is never recorded as running and is rolled back; a successful one's journal shows both registered before it was recorded. | Seed a worker that exits at start, once per operation |
| req-tap-aws-app-update-10 | Failed Gate Ran No Job | Proposed | A release that fails its gate, with jobs pending in the queue and a schedule due, ran no scheduler tick and no `default`-queue job before its rollback, and its journal shows stage 3 never fired. | Seed a pending job and a due schedule |
| req-tap-aws-app-update-9 | Rollback Survives A Kill | Proposed | Killing the run after the volume is replaced and before the previous release passes its gate, then re-running it, completes the rollback without retrying the update, guided by the pipeline's journal artifact, and the volume's journal afterwards records the failed update and the rollback. | |
| req-tap-aws-app-update-12 | Journal Trusted Off The Box | Proposed | With the root-volume mirror edited on the box to claim `rollback-complete`, a re-run that the pipeline's journal artifact shows as mid-rollback stops and asks a human, naming both records, rather than trusting the box. | |
| req-tap-aws-app-update-13 | Record Bump Rolls Back Whole | Proposed | A boot-record-only bump whose new plugin set fails the gate is rolled back, and the box runs the previous record again with its plugins reinstalled at the exact versions recorded at the last good boot, with the same image digests throughout. | |
| req-tap-aws-app-update-15 | Local Changes Stop The Update | Proposed | On a box whose checkout has an uncommitted change, an untracked file, or a commit not contained in the target release, `deploy update-tap` to a new core version stops before any state changes, names each, and leaves the checkout byte-for-byte as it was; no update run resets, stashes, cleans or checks out over local work. The check runs again at the moment the checkout moves, after downtime has begun: work that appeared since the first check, a new local commit included, stops the update there, and the stack is started again on the checkout exactly as the operator left it; the update never moves, resets or rewrites it. | Phase 1 staging (aws-box Q96 addendum); seed one case of each, including one made during the update; PR 1668 review |
| req-tap-aws-app-update-16 | Checkout Moves With The Release | Proposed | A successful update on a clean checkout leaves `HEAD` equal to the full core commit the target release pins (`req-tap-aws-runtime-10`), never a tag resolved again at update time, and a rollback leaves it at the commit it ran before the update. | Phase 1 staging |
| req-tap-aws-app-update-14 | Volume Restore Stays In Terraform | Proposed | After a rollback that restored the data volume from the step-4 snapshot, the next `terraform plan` proposes no destroy or replace, and the restored volume and its attachment are resources in state. | |

### Updating The Database Container
----
RID: `req-tap-aws-db-update`

Status: `Proposed`

`db` is updated on its own, by the `TAP-UpdateDatabase` operation (`deploy update-db`) from the
pipeline, journaled like an app update. A `tap-db` release is a new image digest for the same Postgres major; it carries a
Postgres minor release, a base-image fix, or both. The run:

1. **Verify** the `tap-db` manifest's attestation and signer, that its Postgres major equals the data
   directory's `PG_VERSION`, and that the running TAP release lists it inside its supported range.
   A different major is refused and pointed at [`req-tap-aws-pg-major`](#postgres-major-upgrades); an
   image outside the range is refused, naming the TAP release that supports it.
2. **Fetch** by digest from the declared registry and check the digest after pulling.
3. **Stop the app containers** (the maintenance page serves, and the queue supervisor stops with them).
4. **Back up**: a Layer 2 dump, then a Layer 1 snapshot, waited on until both complete.
5. **Stop `db`** within its stop allowance, so Postgres logs a clean shutdown, then **start `db` on
   the new digest**, then the app containers on the digest they were already running, through stage 2.
6. **Gate on health** as for an app update, then fire and confirm stage 3; a stage 3 that does not come
   up rolls `db` back like a failed gate.
7. **Record** the new `tap-db` as running and keep the previous image for rollback.

**Rollback** is starting `db` on the previous digest. Postgres minor releases within a major do not
change the on-disk format, so the data directory serves either image and no restore is needed.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-db-update-1 | Web Digest Unchanged | Proposed | After a database update, `web` runs the digest it ran before. | |
| req-tap-aws-db-update-2 | Major Refused | Proposed | A `tap-db` image of another Postgres major is refused before `db` stops. | |
| req-tap-aws-db-update-3 | Range Enforced | Proposed | A `tap-db` image outside the running release's supported range is refused before any state changes. | |
| req-tap-aws-db-update-4 | Clean Stop | Proposed | Postgres logs a clean shutdown before the new image starts. | |
| req-tap-aws-db-update-5 | Rollback Without Restore | Proposed | A `tap-db` that fails its gate is restarted on the previous digest, with the pre-update entity counts and no restore. | |

### Updating The Host
----
RID: `req-tap-aws-os-update`

Status: `Proposed`

Amazon Linux (AL2023, and AL2027 after it) locks an instance to the repository release version it was
launched from; `dnf` updates within that version until the box is moved to a newer one with
`dnf upgrade --releasever=<version>`, which then becomes the default. That makes OS updates
deterministic: a box at a given release version gets the packages that version names and no others.
The box uses that property directly, through the `TAP-UpdateHost` operation (`deploy update-host`):

- **Every deploy release records the release versions it was tested on**, per Amazon Linux release,
  in its host SBOM and the release index, and `TAP-Status` reports the box's own.
- **Security patches inside the release version** are applied by the playbook in the declared
  maintenance window (`updates.window`), from a scheduled pipeline run. Which updates it takes
  (security only, or security and bug fixes, and after what delay) is
  [open decision D9](spec-tap-deploy-aws.md#open-decisions).
- **Moving to a newer release version** is the same operation with a target version, which takes a
  Layer 1 snapshot first and moves only to a version the release index lists as tested.
- **Reboots** are declared, `updates.reboot`: `if-needed` (the play reboots when a kernel or core
  library changed) or `never` (updates wait as installed-pending-reboot and the box reports it until a
  reboot in a later window). The stack comes back on its own
  ([`req-tap-aws-runtime-3`](#the-staging-runtime)). Each reboot is downtime on a single box and the
  usage instructions say so.
- **Kernel live patching** is a declared option where the release offers it (AL2023 does, at no charge,
  patching each kernel for three months on a best-effort basis); a reboot onto a newer kernel is still
  required at least that often.
- **The container engine** updates from the same repositories, and an engine restart restarts the
  stack, so engine updates run only inside the maintenance window.

**Between major releases** (AL2023 to AL2027) the host is not upgraded in place: the instance is
replaced from the new release's stock image, configured by the playbook, keeping the data volume
([`req-tap-aws-replacement`](spec-tap-deploy-aws.md#replacing-the-instance) (deferred, Issue# 1526 - tap)). AL2023's standard support ends 2027-06-30 and
its maintenance support 2029-06-30; AL2027 is in preview (since 2026-09-03), and this deployment leads
with it while AL2023 stays in the end-to-end matrix (ruled 2026-12-03).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-os-update-1 | Release Version Recorded | Proposed | `TAP-Status` reports the box's Amazon Linux release and release version and whether the release index lists it as tested. | |
| req-tap-aws-os-update-2 | Patches In The Window | Proposed | The host-update play installs nothing outside the declared maintenance window. | |
| req-tap-aws-os-update-3 | Reboot Returns Service | Proposed | After a patch run that reboots, readiness passes again within the declared time, with no operator action. | |
| req-tap-aws-os-update-4 | Untested Version Refused | Proposed | `TAP-UpdateHost` refuses a release version the release index does not list. | |

### Postgres Major Upgrades
----
RID: `req-tap-aws-pg-major`

Status: `Proposed`

`tap-db` runs one Postgres major version (18 today, `docker/postgres/Dockerfile`), and a data directory
belongs to the major version that created it. The cluster is also initialized with `--locale=C`, so a
change of base image cannot change text collation (same file). When a release moves `tap-db` to a new
major version, an update that started the new image on the old data directory would fail at start, so
the box checks first: the update run compares the data directory's `PG_VERSION` with the release
manifest's major version and refuses to start the new `tap-db` on a mismatch.

A major-version move is a declared, separate act: Layer 2 dump, new empty data directory, restore from
the dump through the backup spec's restore, health gate, with the old data directory kept until the
customer removes it. The backup spec's restore refuses any Postgres major mismatch without `--force`
([`req-tap-backup-restore-2`](spec-tap-backup.md#restore)); a dump loads into a newer major, so that gate
needs a forward-major exception for this act rather than a `--force`. See [Conflicts](spec-tap-deploy-aws.md#conflicts-and-gaps-with-existing-specs).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-pg-major-1 | Mismatch Caught Early | Proposed | An update to a release with a different Postgres major version, not declared as a major upgrade, refuses before `db` stops. | |
| req-tap-aws-pg-major-2 | Upgrade Round Trip | Proposed | A declared major upgrade ends with the same grid id and the same entity-type counts, and the old data directory still present. | |

### FIPS On The Box
----
RID: `req-tap-aws-fips`

Status: `Proposed`

Two FIPS boundaries meet on the box, and the box states which one covers each hop rather than
claiming "FIPS" for the whole.

**Inside the containers (as built).** `tap-web` and `tap-db` run crypto through TAP's self-built
OpenSSL FIPS provider, pinned at 3.5.9, which `docker/build-openssl-fips.sh` records as CMVP #5586
(FIPS 140-3 level 1). Its tested operational environments are Ubuntu, not Wolfi, and the derived
posture says so (tap#1389, decision D20 in that file). Activation is system-wide in the image, the module
is installed pedantic, `tap.fips` proves the declared mode is enforced, and the crypto-BOM gate refuses
an unaccounted provider at boot under `TAP_FIPS_MODE=1` ([`spec-fips.md`](spec-fips.md)). None of that
changes on the box.

**On the host (new).** When the declaration sets `fips: true`, first boot's OS role enables FIPS mode
and reboots once before the stack starts: on AL2027 by setting the `fips=1` kernel argument with
`grubby` (`fips-mode-setup` is no longer shipped), on AL2023 with `fips-mode-setup --enable`. The box
verifies `/proc/sys/crypto/fips_enabled` reads `1` at every start. AL2023's FIPS modules (kernel crypto
API, OpenSSL, NSS, GnuTLS, libgcrypt) are listed by AWS as FIPS 140-3 validated; the certificate numbers
are to be confirmed on the CMVP site before any document quotes them. AWS noted in 2025 that AL2023's
kernel 6.12 with `fips=1` was unsupported; until a later note lifts that, an AL2023 FIPS box pins the
6.1 kernel line. AL2027's preview carries no validated modules yet (AWS states they arrive before
general availability), so until then an AL2027 box's host modules are reported as not validated.

**Per hop:**

| Hop | Crypto | Covered by |
| --- | --- | --- |
| Browser to edge | TLS | The edge's module ([`req-tap-aws-tls-edge`](#the-tls-edge-tap-nginx), D2) |
| Browser to ALB (`terraform-alb`) | TLS | AWS-LC under the ALB's FIPS security policy; AWS's module, listed as outside TAP's |
| ALB to `tap-nginx` (`tls-self-issued`) | TLS | The edge's module |
| Edge to gunicorn, `web` to `db` | None; plain traffic inside the host's container network | Not crypto; stays inside one instance |
| Plugin clients to the systems they collect from | TLS from inside `web` | TAP's provider and the crypto-BOM gate |
| Host tools (AWS CLI, Ansible) to AWS and git hosts | TLS | The host's OpenSSL in FIPS mode |
| SSM agent, Teleport agent, CloudWatch agent, container engine | Go's own TLS | Not TAP's or the host's OpenSSL. Their FIPS posture is AWS's and Go's to state; the boundary document lists them as providers outside TAP's module |
| Data at rest | EBS encryption and the AWS Backup vault | AWS KMS |

The Go-built host agents are exactly the kind of provider the FIPS standing filter says to account for
("a Go binary … carries crypto that ignores `OPENSSL_CONF`"). They are not TAP's artifact, but they are
on TAP's box, so the box's crypto inventory lists them with their versions and their stated status, and
does not let the containers' certificate stand in for them. Where AWS publishes FIPS endpoints the
agents are pointed at them; in GovCloud the endpoint tables list no separate `-fips` hostnames for
CloudWatch Logs, ACM or Private CA (S3 and AWS Backup have them).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-fips-1 | Host Mode Checked | Proposed | With `fips: true`, `TAP-Status` fails unless `/proc/sys/crypto/fips_enabled` reads `1`, and reports the host modules' validation status for the box's release. | |
| req-tap-aws-fips-2 | Containers Unchanged | Proposed | On a FIPS box, `tap.fips` and the crypto-BOM gate run and pass exactly as on any other host. | |
| req-tap-aws-fips-3 | Inventory Covers The Host | Proposed | The box's crypto inventory lists every host binary that carries its own crypto, with version and stated validation status, and the boundary document prints it. | |

### Postgres In The Shipped Container
----
RID: `req-tap-aws-postgres`

Status: `Proposed`

The box runs Postgres in the shipped `tap-db` container with the configuration that image ships, its data directory on the data volume ([`req-tap-aws-data-volume`](#the-data-volume)). The deployment adds no box-specific tuning **except two declared settings** (George, 2026-12-06): `postgres.max_connections` and `postgres.max_locks_per_transaction`, both required in the declaration with no default and passed to `tap-db` as server options. The lock table is declared because building the schema for a record's whole plugin set runs in one transaction, and the default of 64 ran out of shared memory on x1's 15-plugin record; x1 declares 512. `max_connections` must cover TAP's production connection budget plus import workers and admin sessions; x1 declares 150. Nothing is derived from the instance and no memory setting is computed; any other change to the database's configuration is a change to the `tap-db` image, released like any other.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-postgres-1 | Shipped Container As Shipped | Proposed | The box's `db` service runs the release's `tap-db` image digest with no tuning parameter added by the deployment except the two the declaration's `postgres` names (beyond the credentials and data path the runtime always sets); `SHOW max_connections` and `SHOW max_locks_per_transaction` return the declared values, and `SHOW fsync`, `SHOW synchronous_commit` and `SHOW full_page_writes` return `on`. | |
| req-tap-aws-postgres-2 | Budget Derived | Retired | Retired 2026-12-03: the box uses the shipped `tap-db` configuration with no box-specific tuning. | |
| req-tap-aws-postgres-3 | Follows A Resize | Retired | Retired 2026-12-03: the box uses the shipped `tap-db` configuration with no box-specific tuning. | |
| req-tap-aws-postgres-4 | Lock Pressure Visible | Retired | Retired 2026-12-03: the box uses the shipped `tap-db` configuration with no box-specific tuning. The lock table became a declared setting on 2026-12-06 (above); visibility stays retired. | |
| req-tap-aws-postgres-5 | Override Recorded | Retired | Retired 2026-12-03: the box uses the shipped `tap-db` configuration with no box-specific tuning. | |

### Support Bundles
----
RID: `req-tap-aws-support-bundle`

Status: `Retired`

Retired 2026-12-03: support bundles moved to the backlog (Issue# 1510 - tap) and are out of this
deployment's first pass. The earlier draft collected a redacted bundle into the customer's S3 bucket;
whatever replaces it uses no bucket.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-support-bundle-1 | Nothing Secret | Retired | Retired 2026-12-03 with the requirement; see Issue# 1510 - tap. | |
| req-tap-aws-support-bundle-2 | Self-Describing | Retired | Retired 2026-12-03 with the requirement; see Issue# 1510 - tap. | |

### Agent Operation
----
RID: `req-tap-aws-agent`

Status: `Retired`

Retired 2026-12-03: agent operation is not built into this deployment. Operator access is the declared access channels ([`req-tap-aws-access`](#declared-access-channels)), `ssm` in the first pass; an agent with access does what an operator with access does.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-agent-1 | Proposes Only | Retired | Retired 2026-12-03 with the requirement. | |
| req-tap-aws-agent-2 | Reads Enough | Retired | Retired 2026-12-03 with the requirement. | |
| req-tap-aws-agent-3 | Skill Exists | Retired | Retired 2026-12-03 with the requirement. | |
