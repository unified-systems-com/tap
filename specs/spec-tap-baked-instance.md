# TAP Baked Instances

## Philosophy

A TAP instance should be ready the moment someone launches it. Today every launch builds itself
from nothing: it installs its plugins from git, builds about 2,100 tables, and runs every population
step. The rampart-20x-playground Codespace (`rampart-20x-playground-tap`) shows the cost. Measured on
a real Codespace on 2026-11-21, with tap 0.4.2 and the schema already built from the models, it served
its site 403 s after creation:

| Phase | Time |
| --- | ---: |
| Machine, clone and image pull, before the web container starts | 170 s |
| Installing 15 plugins from git | 68 s |
| Crypto-BOM gate | 12 s |
| Schema (`migrate_from_models` is 32 s of it) | 59 s |
| 11 population steps | 90 s |

Most of that work produces the same result on every launch. Population imports static JSON with
fixed batch and entity ids. The schema is a function of the plugin set. The crypto-BOM scan is a
function of the image's bytes. None of that depends on who launched the instance or where. The first
impression matters most for a demo: a visitor who waits seven minutes is entitled to doubt the rest.
And for an operator replacing a compromised instance, rebuild time is time spent exposed.

This spec moves that work from launch time to build time. It describes one lifecycle, the same on
every host:

**build artifacts → initialize an installation once → start serving processes cheaply → upgrade
deliberately.**

- **Build**, once, in CI. It produces a **product image**: an immutable environment with the record's
  plugins already installed. It also produces a **seed**: the database, plugin data and stored files
  of an instance that has just finished the bakeable part of its boot. Neither artifact holds a
  secret or anything that belongs to one installation.
- **Initialize**, once per logical installation, by a single serialized initializer. It loads the
  seed and **activates** the result as a new installation with its own identity and secrets. Then it
  runs whatever part of boot belongs after activation.
- **Serve.** Serving processes check that the installation is initialized and start Django. They
  never mint identity, load data or migrate, so a replica or a replacement host starts in the time
  Django takes to start.
- **Upgrade**, deliberately, through the initializer, as today's migrate path does.

Five convictions shape the requirements below.

**Nothing installation-specific is baked.** A value made at build time is shared by everything made
from the artifact. AWS Lambda SnapStart documents this for restored snapshots ("content generated
during initialization might not be unique"). Windows sysprep and cloud-init exist for the same
reason. So the build mints no secret, and an installation never trusts a secret it did not mint.

**Identity belongs to the installation, not the machine.** A Codespace is one host and one
installation. A hosted TAP behind several replicas is one installation on many hosts, and a host
replaced after a failure is still the same installation. Hosts come and go; an installation's grid
id, secrets and roles stay until someone deliberately changes them.

**A seed is not a backup restore.** [`spec-tap-backup.md`](spec-tap-backup.md) keeps restoring an
instance's own data a deliberate human act, and this spec does not weaken that rule. A seed is a
reviewed, pinned artifact that new installations start from. It is closer to an image than to a
backup.

**Both roads always work, and neither leaves debris.** A seed that fails any check is set aside,
loudly, and the installation is initialized the full way, as today. An initialization interrupted at
any point resumes or starts over cleanly, across every store it writes. It never leaves an
installation whose database says one thing and whose files say another.

**One lifecycle, every host.** The same artifacts and the same initializer serve a Codespace, a local
session stack, a hosted installation on AWS, and replicas behind a load balancer. Only how the
artifacts reach the host, and where the installation keeps its secrets, differ. Nothing in build,
initialize or serve names a product.

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Launch In Seconds | A baked installation serves within a measured budget, and the playground Codespace's budget is under 2 minutes from creation, once the measurements in [`req-tap-bake-launch-budget`](#the-launch-is-timed) show it is reachable. |
| 2. | Nothing Shared Between Installations | No secret, credential, session or person crosses from the build into an installation, and every installation has its own identity and roles. |
| 3. | Proven Artifacts | The image and the seed are attested in CI, keyed to exactly what built them, and checked before an installation trusts them. |
| 4. | Always A Way Up | A refused seed falls back to the full initialization, and an interrupted one resumes or restarts cleanly; both are recorded and visible. |
| 5. | Any Product, Any Host, Any Scale | Build and initialize take a boot record as input and name no product; one installation may have many serving processes. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-bake-lifecycle | [Build, Initialize Once, Serve](#build-initialize-once-serve) | Proposed | The lifecycle and its names; where a seed sits beside export, backup and frozen containers |
| req-tap-bake-product-image | [The Product Image](#the-product-image) | In Development | `FROM tap-web@digest`; a manifest ties each source commit to its wheel digest and installed distribution |
| req-tap-bake-immutable-env | [The Deployed Environment Is The Image's](#the-deployed-environment-is-the-images) | In Development | Deployments run the image's venv directly, with no venv volume; development keeps today's |
| req-tap-bake-bakeable | [What May Be Baked](#what-may-be-baked) | Proposed | Each population step is bakeable or post-activation; completion is recorded in the database and read before preflight |
| req-tap-bake-seed | [The Seed](#the-seed) | Proposed | Database dump, plugin data and file store from a CI instance, with fixed recorded subtractions |
| req-tap-bake-seed-key | [The Seed Key](#the-seed-key) | Proposed | Record digest, image digest and Postgres major; a seed loads only where all three match |
| req-tap-bake-attest | [Attested Artifacts](#attested-artifacts) | In Development | Detached attestations bound to final digests; the deploy config pins the seed |
| req-tap-bake-initializer | [One Initializer Per Installation](#one-initializer-per-installation) | In Development | Serialized, staged, with durable progress; interruption at any phase resumes or restarts cleanly |
| req-tap-bake-activate | [Activating A New Installation](#activating-a-new-installation) | In Development | Separate from loading: new grid id, lineage, secrets and per-installation roles, for a seed load or a clone |
| req-tap-bake-restore | [Restoring An Installation](#restoring-an-installation) | Retired | Retired 2026-12-29 (owner ruling Q415): `tap.backup restore` loads directly under this initializer's lock |
| req-tap-bake-installation-identity | [Identity Belongs To The Installation](#identity-belongs-to-the-installation) | In Development | Secrets live in the installation's store; replicas and replacement hosts consume them, never rotate them |
| req-tap-bake-identity-declared | [The Record Declares The Identity](#the-record-declares-the-identity) | Implemented | Every boot record's required `identity` block: grid id `mint`, a named UUIDv7 or `environment`; secret key `mint`, a `secrets` pointer or `environment`. A named grid id is adopted only by its own installation. Nothing inferred from the image (tap#1731, aws-box Q113) |
| req-tap-bake-minted-secrets | [The Install Mints What It Can Generate](#the-install-mints-what-it-can-generate) | In Development | **Owner ruling 2026-12-13, Q79b.** A `secrets` entry may declare `source: "mint"` for a kind that declares a generator; the initializer makes it once and keeps it in the installation volume (tap#1904) |
| req-tap-bake-crypto-bom | [The Crypto Verdict Travels With The Image](#the-crypto-verdict-travels-with-the-image) | Proposed | Scan at build, attested against the final image digest and the policy inputs; runtime self-check kept |
| req-tap-bake-startup | [Django Starts Once](#django-starts-once) | Proposed | One initializer process instead of several; import cost profiled; preloading decided deliberately |
| req-tap-bake-hosts | [One Lifecycle, Every Host](#one-lifecycle-every-host) | Proposed | Codespaces, `spawn-session.sh`, dedicated managed Postgres, shared clusters, replicas |
| req-tap-bake-launch-budget | [The Launch Is Timed](#the-launch-is-timed) | Proposed | Every phase timed; the Codespaces infrastructure phase is measured before the seed is built |

### Build, Initialize Once, Serve
----
RID: `req-tap-bake-lifecycle`

Status: `Proposed`

This spec uses these names and no others:

- **Build** (or bake): the CI job that turns a boot record and a tap image digest into a product image
  and a seed.
- **Product image**: the tap-web image plus the record's plugins and its manifest
  ([`req-tap-bake-product-image`](#the-product-image)).
- **Seed**: the archive of a freshly built instance that new installations start from
  ([`req-tap-bake-seed`](#the-seed)).
- **Installation**: one logical TAP instance. It has one grid id, one set of secrets and its own
  database roles, and any number of hosts serving it over its lifetime.
- **Initializer**: the single process that takes an installation from empty to ready
  ([`req-tap-bake-initializer`](#one-initializer-per-installation)). It has three parts:
  - **Load**: placing the seed's contents into the installation's empty stores.
  - **Activate**: making the loaded or cloned state a new installation
    ([`req-tap-bake-activate`](#activating-a-new-installation)).
  - **Finish**: the post-activation part of boot.
- **Serving process**: a gunicorn worker, queue worker or similar. It reads the installation's state
  and never changes its identity.

[`req-tap-backup-tiers`](spec-tap-backup.md#three-tiers-one-name-each) names three ways to carry an
instance: export, full backup and frozen containers. A seed uses the full-backup archive format, so
it shares that tier's manifest, integrity rules and leak gate. Its boot is a road of the initializer,
not a fourth tier: a seed and a clone activate a new identity. A restore is not a road of the
initializer: `tap.backup restore` loads with the stack stopped and keeps the archived identity
([`req-tap-backup-restore`](spec-tap-backup.md#restore), owner ruling Q415).
The backup spec's archive reader, manifest and restore are still Proposed, so this spec depends on
building them. The shared part built first is the narrowest
one a seed needs: the checked reader, the manifest schema, the database member, and the plugin-data
and file-store members. Restore and clone can come later.

The build runs the normal boot to produce the seed, stopping where
[`req-tap-bake-bakeable`](#what-may-be-baked) says the bakeable part ends. No population path exists
only for the build, and the build does nothing a real boot would not.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-lifecycle-1 | Same Boot, Earlier | Proposed | The build produces its seed by running `manage.py boot` on the record, through the bakeable steps only, with no step a full boot of the record does not also run. | A seed can only hold what a real boot writes |
| req-tap-bake-lifecycle-2 | No Product Named | Proposed | The build job, the initializer and the serving start-up take the record and the image digest as inputs, and no product name, slug or repository appears in their code. | Enforced by a test over those modules |
| req-tap-bake-lifecycle-3 | Archive Format Shared | Proposed | A seed validates against the full-backup manifest schema, and is read only through the backup spec's checked reader ([`req-tap-backup-safe-read`](spec-tap-backup.md#safe-archive-reading)). | That reader is built as part of this work |
| req-tap-bake-lifecycle-4 | Serving Never Initializes | Proposed | A serving process started against an uninitialized installation waits or exits, naming the initializer; it never loads, activates or migrates. | |

### The Product Image
----
RID: `req-tap-bake-product-image`

Status: `In Development`

A product image is built `FROM ghcr.io/unified-systems-com/tap-web@<digest>`, never from a tag. The
build makes a wheel from each plugin's pinned commit and resolves the whole dependency closure. It
installs all of it into the image's environment.

The image carries an **install manifest** that ties every plugin, and every distribution in the
closure, together as **source commit → wheel digest → installed distribution and version**. The image
also carries the boot record it was built from, and the record's digest.

Pre-boot today decides a git plugin is satisfied from the PEP 610 `direct_url.json` VCS commit of a
git install (`_installed_git_rev` in `tap/preboot.py`). A plugin installed from a wheel carries no
VCS metadata, so that check would reinstall correct code. In a product image, pre-boot decides
satisfaction from the install manifest instead. It checks each installed distribution's version and
`RECORD` hash against its manifest entry, and the manifest entry's commit against the record's pin.
The existing wheelhouse digest check (`_verify_wheelhouse_digest`) covers one wheel's bytes against
one coordinate. The manifest extends that to the closure.

Nothing about the image is product-specific apart from its record and the plugins that record
names. A product publishes its image under its own name, attested
([`req-tap-bake-attest`](#attested-artifacts)), and its deploy config pins it by digest.

**As built (tap#1322).**

- **Recipe.** `docker/product-image.Dockerfile` is shipped inside tap-web at
  `/app/docker/product-image.Dockerfile`. A product's build reads it from the base it builds on,
  so the recipe and the builder always come from the same release.
- **Bake stage.** It runs `docker/bake-product-image.sh` as the image's unprivileged user, in
  four steps:
  1. Verify the wheel-cache seed.
  2. Run `uv sync --frozen --all-packages`.
  3. Run `python -m tap.product_image build`, which fetches each plugin at its pinned commit and
     tag, builds a wheel, compiles the closure with hashes against the installed core, and
     installs both with `--no-deps`.
  4. Run pre-boot in product-image mode, so a record the image cannot satisfy fails the build.
- **What start checks.** Pre-boot checks every file of every record plugin against its RECORD and
  the manifest. The core, workspace and closure distributions are recorded too, but start does not
  hash them; they are protected by being root-owned in the image and by the entrypoint refusing any
  mount over `/app`, `/app/.venv` or `/app/tap-product`.
- **Final stage.** It copies the venv, the manifest and the record in, owned by root.
- **Publishing.** `.github/workflows/bake-product-image.yml` is a reusable workflow. It builds
  amd64 and arm64, tags the index `in-<inputs digest>` and `sha-<caller commit>`, and attests it.
- **Measured locally, 2026-11-22.** Product image against tap-web 0.4.5, both booting the
  playground's 15-plugin record on a fresh database on a 12-core host:
  - Start to listening: 92.9 s against 136.1 s. The environment phase fell from about 45 s to
    about 3 s.
  - `manage.py boot`: 57.6 s against 73.9 s.
  - The image's own build took 51 s, and it adds 346 MB to the base.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-product-image-1 | Pinned Base | Implemented | The product image's `FROM` line names tap-web by digest; a tag-only base is refused by the build. | `tap/product_image.py` `require_digest_ref`, run by the build and again by the reusable workflow |
| req-tap-bake-product-image-2 | Manifest Covers The Closure | Implemented | Every installed distribution in the image appears in the install manifest with its source commit (for plugins), wheel digest and version, and the build fails if any is missing or extra. | Core digests from `uv.lock`, the plugin closure's from a hashed `uv pip compile`, each plugin's wheel sha256 and commit; tap#1322 |
| req-tap-bake-product-image-3 | Satisfied By Manifest | Implemented | Pre-boot in a product image reports every record plugin satisfied from the manifest and installs nothing; changing one installed file's bytes makes it report that distribution unsatisfied. | The wheel-has-no-VCS-metadata gap; checked per file against RECORD, whose own digest is in the manifest |

### The Deployed Environment Is The Image's
----
RID: `req-tap-bake-immutable-env`

Status: `In Development`

A deployed product image runs the environment it ships, and its processes call that environment's
executables directly (`/app/.venv/bin/python`, `gunicorn`). No venv volume is mounted over it, and
`uv sync` and plugin installs don't run at start. This is uv's own recommended pattern for deploying
in containers.

Today's compose stack mounts a named, writable venv volume over `/app/.venv` (`docker-compose.yml`),
and the entrypoint keeps that volume honest at every start:

- it clears the volume when it was stamped by another image;
- it runs `uv sync --all-packages`, an exact sync that would remove packages installed outside the
  lock;
- pre-boot looks up each git plugin's tag over the network, even when the plugin is satisfied.

That machinery is right for development, where the source tree is bind-mounted and plugins change
under a running stack, and it stays there. A deployment profile turns all of it off. Each tag lookup
then happens once, at build time, and its result is recorded in the manifest.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-immutable-env-1 | No Venv Volume, Read-Only Root | Proposed | A deployment compose file or task definition for a product image mounts no volume at `/app/.venv` and no bind mount over application source, and runs the container with a read-only root filesystem; writable paths are named volumes or tmpfs. | Enforced by a test over the shipped deploy configs |
| req-tap-bake-immutable-env-2 | Nothing Installed At Start | Implemented | A deployed product image starts to serving without running `uv sync` or any package install. | Entrypoint product-image mode: no seed, clear or `uv sync`, `UV_NO_SYNC`, a venv mount refused; measured locally 2026-11-22, environment phase about 3 s against about 45 s |
| req-tap-bake-immutable-env-3 | No Network To Start | Proposed | A deployed product image starts to serving with outbound network denied, when its record's post-activation steps need none. | Proves the tag lookup moved to build |
| req-tap-bake-immutable-env-4 | Development Unchanged | Implemented | A session stack started by `spawn-session.sh` without a product image keeps the venv volume, the stamp check and the sync exactly as before. | The mode switches on the baked manifest alone, which no development tree has |

### What May Be Baked
----
RID: `req-tap-bake-bakeable`

Status: `Proposed`

The playground's population is the same on every launch, but TAP boot in general is not. A record can
fire collectors that use external credentials and observe one installation's world. Baking that
output would either hand one installation's observations to every other, or mark collection done for
an installation that never collected. So each population step in a record is one of two kinds:

- **Bakeable**: its result depends only on the record and the installed plugins. Seed-plugin GRIFT
  imports, vocabulary and schedule creation are bakeable.
- **Post-activation**: it observes, uses credentials, or reaches the network. It runs in the
  installation's Finish step, never in the build. `fire-collector` is post-activation unless its step
  declares `bakeable: true` and its collector declares itself local and credential-free. The
  playground's `fedramp_20x_vdr:vdr_max` qualifies on both counts.

A step's completion is recorded **in the database**, as a row the seed carries: the step's identity
within the record, the record digest, and when it completed. Run records don't serve, because the
seed drops them. Boot reads these rows **before** it resolves, preflights or parses anything for a
step. A completed bakeable step then costs one query: no collector preflight, no bundle read and no
GRIFT parse. Today's GRIFT idempotence prevents duplicate writes but still repeats the reading and
the preflight; this removes them.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-bakeable-1 | Every Step Classified | Proposed | Boot refuses a record used for a build if any population step's kind cannot be determined, naming the step. | |
| req-tap-bake-bakeable-2 | Observation Never Baked | Proposed | A build of a record with a credentialed or networked `fire-collector` step produces a seed with no output from that step, and that step runs in the installation's Finish. | |
| req-tap-bake-bakeable-3 | Completion Read First | Proposed | On a seeded installation, no completed bakeable step runs a collector preflight, opens a bundle file or parses GRIFT. | Asserted by instrumenting those three calls |
| req-tap-bake-bakeable-4 | Completion Survives The Seed | Proposed | Step-completion rows are in the database member of every seed, and are not removed by the seed's subtractions. | |

### The Seed
----
RID: `req-tap-bake-seed`

Status: `Proposed`

A seed is a full-backup archive ([`spec-tap-backup.md`](spec-tap-backup.md)) that the build takes from
an instance it has just taken through the bakeable steps, inside CI, on the product image. It holds
three stores:

- **The database**, as a `pg_dump -Fc`, never a Postgres data directory. A dump loads into a cluster
  that already holds the installation's own roles, is not tied to one Postgres build, and is the only
  form a managed database such as RDS or Aurora can load. (Ruled 2026-11-21: Q11 in the make-it-fast
  session.)
- **The plugin data directories**
  ([`spec-tap-plugin-data-directory.md`](../tap_plugins/specs/spec-tap-plugin-data-directory.md)),
  caches included, with each one's declared durability in the manifest. A cache the population
  filled is part of what a seed saves the launch from fetching.
- **The file store** ([`spec-tap-file-store.md`](spec-tap-file-store.md)): the OCFL storage root that
  holds the bytes of every file entity. Graph rows without their files would look valid and be
  broken, and neither schema parity nor entity counts would notice. Until the seed can carry the file
  store, the build **refuses** a record whose bakeable steps store any file, naming the step.

Every gap is declared ([`req-tap-backup-manifest`](spec-tap-backup.md#the-manifest)) still holds: a seed is a complete archive minus subtractions that are named and recorded in its
manifest, with `by: seed`. The subtractions are fixed, not chosen per build:

| Removed | Why |
| --- | --- |
| Every human account, external identity and passkey | A seed has no people; the first owner signs in to the new installation |
| Sessions | They belong to logins on the build instance |
| Task-queue executions, claims and process rows | They belong to the build's workers |
| Collection jobs, and each schedule's last-fired and enabled-at times | The installation's schedules start from its own activation |
| The cache table's rows | Derived, and keyed to the build's state |
| Secret values and the secrets inventory | No secret is ever in a seed |
| Run records and file logs | They describe the build, not the installation |

The built-in actors, groups and capabilities stay, because `sync_auth` writes the same ones on every
instance. The step-completion rows stay ([`req-tap-bake-bakeable`](#what-may-be-baked)).

The build then checks the result rather than trusting the steps that removed things. A seed that
still holds anything in the table is refused, and so is any member the repository's credential-pattern
scanner flags, plugin data and file store included. The seed build runs that scan itself: the backup's
own leak gate covers only the members typed on the host ([`req-tap-backup-env`](spec-tap-backup.md#environment)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-seed-1 | A Dump, Not A Data Directory | Proposed | The seed's database member is a `pg_dump -Fc` archive; no Postgres data directory is ever written into a seed or an image. | Ruled Q11 |
| req-tap-bake-seed-2 | Subtractions Are Fixed And Recorded | Proposed | Every seed's manifest lists each subtraction in the table as `omitted`, `by: seed`, and no other subtraction. | |
| req-tap-bake-seed-3 | Checked, Not Trusted | Proposed | A build whose instance still holds a human account, session, queue execution, secret value or run record after subtraction, or whose archive the leak gate flags, writes no seed and names what it found. | Seeded by a test that leaves one of each behind |
| req-tap-bake-seed-4 | Every Store Carried | Proposed | A seed holds the database, every plugin data directory and the file store of its build instance, each listed in the manifest. | |
| req-tap-bake-seed-5 | No Files Without Their Store | Proposed | Until the file-store member is built, a build whose bakeable steps hold any file entity refuses and names the step. | |
| req-tap-bake-seed-6 | Built-ins Kept | Proposed | After a seeded initialization, the built-in actors, groups and capabilities equal those of a full boot of the same record. | |

### The Seed Key
----
RID: `req-tap-bake-seed-key`

Status: `Proposed`

A seed is valid for one combination only, and its manifest records it:

- the canonical digest of the boot record (`tap/boot_records.py`),
- the digest of the product image it was built on,
- the Postgres major version of the build's database.

The initializer loads a seed only when all three match the installation being initialized. Matching
image digests is stricter than the backup spec's version gate, and simpler: the image fixes the TAP
version, every plugin's commit and every migration head together. A mismatch is not an error to
override. It means the seed was made for something else, and the installation is initialized the
full way.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-seed-key-1 | Key Recorded | Proposed | Every seed's manifest carries the record digest, the image digest and the Postgres major version it was built with. | |
| req-tap-bake-seed-key-2 | Any Mismatch Declines | Proposed | Changing any one of the three makes the initializer decline that seed, naming which part differed, and initialize the full way. | Three cases, one per part |
| req-tap-bake-seed-key-3 | No Override | Proposed | No flag or setting makes the initializer load a seed whose key does not match. | `--force` belongs to restore, not here |

### Attested Artifacts
----
RID: `req-tap-bake-attest`

Status: `In Development`

The build publishes the product image and the seed with signed build provenance: GitHub artifact
attestations, as `publish-images.yml` already does for tap-web and tap-db. The seed is published as an
OCI artifact beside the image, so the same registry, the same digests and the same verification
apply to both.

An image cannot contain its own final digest, because writing the digest in would change it. So
anything that must name the image's digest, such as the crypto verdict
([`req-tap-bake-crypto-bom`](#the-crypto-verdict-travels-with-the-image)), is a **detached**
attestation whose subject is the finished image. The same holds for the seed key's image digest: the
seed names the image, and the image does not name its seed.

Verification constrains **who** signed, not only which repository. Several workflows in a repository
can hold `id-token: write` (tap has four), and any of them could request an attestation. So an artifact
is accepted only when its attestation was issued by the one build workflow named for it
(`--signer-workflow`), from a protected ref: the default branch or a release tag. An attestation from
any other workflow or ref is treated as none.

Each artifact's trust anchor is a digest pinned in the deploy config: the compose file for a
Codespace or a session stack, the task definition or manifest for a hosted installation. Pinning a
digest is a reviewed change to that config. That pin is the human decision that lets a seed load
without a person present, in the same way the backup spec treats a supplied archive digest as its
anchor ([`req-tap-backup-integrity`](spec-tap-backup.md#member-hashes)). An artifact reached by tag
alone is never loaded.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-attest-1 | Both Attested By The Build | Proposed | Every build publishes provenance for the product image and the seed, and verification requires the named build workflow as signer and a protected source ref; an attestation for the same digest from another workflow or an unprotected ref fails verification. | |
| req-tap-bake-attest-2 | Detached, Not Embedded | Proposed | No file inside a product image claims to state that image's own digest; every image-digest binding is an attestation on the finished image. | |
| req-tap-bake-attest-3 | Digest Or Nothing | Proposed | An initializer given a seed reference with no digest declines it and initializes the full way. | |
| req-tap-bake-attest-4 | Wrong Bytes Decline | Proposed | A seed whose fetched bytes do not match the pinned digest is declined before any member is read. | |

### One Initializer Per Installation
----
RID: `req-tap-bake-initializer`

Status: `In Development`

One initializer takes an installation from empty to ready. It is the only thing that activates
or migrates, the only thing that loads at start, and only one runs per installation at a time. The one
other loader is `tap.backup restore` ([`req-tap-backup-restore`](spec-tap-backup.md#restore)), which
an operator runs with the stack stopped: it loads an archive into an empty database under this
initializer's lock and with its primitives, and stamps it, so the next start finds an active
installation and takes Finish (owner ruling Q415, 2026-12-29). A second initializer started meanwhile (a
second replica, or a restarted container) waits rather than racing it. Per-pod init containers don't
provide that on their own, because each pod would run its own.

**The lock lives outside the database it protects.** The initializer holds a session advisory lock,
keyed on the installation's database name, on a connection to the cluster's maintenance database
(`postgres`, which every cluster and managed service provides). It holds that lock for its whole run.
Dropping and recreating the installation's database, which recovering a failed load requires, cannot
happen while a session is connected to it, and closing that session would release a lock held there.
A lock held in the maintenance database survives the target being replaced.

**Progress is durable, and recorded before each phase starts as well as after it ends.** The
initializer writes its progress to the installation's state store, beside its secrets
([`req-tap-bake-installation-identity`](#identity-belongs-to-the-installation)). The record lives
there, not in the database, because the database is the thing a failed load discards. Each phase is
written as `started` before its first write and `done` after its last, for `load`, `files`,
`activate` and `finish`. A copy of the record goes into the database once activation completes, so
serving processes can check readiness without reading the state store. Every write that crosses
stores is staged:

1. **Load the database** into the empty database. Because the target is pristine, the load may run in
   parallel jobs. A load that fails part-way is discarded by dropping and recreating the database, so
   it stays all-or-nothing ([`req-tap-backup-restore-7`](spec-tap-backup.md#restore)) without a single
   transaction.
2. **Stage the files.** Each root (plugin data, the file store) is usually its own mounted volume, so
   the root itself can never be renamed: a mount point is busy, and its parent is another filesystem
   ([rename(2)](https://man7.org/linux/man-pages/man2/rename.2.html), `EBUSY` and `EXDEV`). Staging
   and publication therefore happen inside each root, on its own filesystem:
   - The root's contents are unpacked into `<root>/.tap-staging/` and verified against the manifest's
     hashes. That directory carries a marker, `.tap-seed`, naming the seed digest, the root, and the
     top-level entries it will publish.
   - Each top-level entry is then renamed from `.tap-staging/` into the root. A rename within one
     filesystem is atomic per entry, and the marker's list is what makes the root as a whole
     recoverable.
   - The progress record names each root as `done` once every entry is published and `.tap-staging/`
     is removed. The roots commit separately, because they are separate volumes.
   - A restart in `files` treats any root not marked `done` that holds a `.tap-seed` marker as a
     partial result of this load. It removes the entries the marker lists and the staging directory,
     then stages again. A root whose contents carry no marker is not the seed's, so the initializer
     refuses rather than delete it.
   - An integration test runs this against real compose named volumes, not directories on one disk.
3. **Activate** ([`req-tap-bake-activate`](#activating-a-new-installation)).
4. **Finish**: the post-activation steps and the rest of boot, which is idempotent against seeded
   data ([`req-boot-idempotent`](spec-tap-boot-v0.md#idempotent-re-apply)).

A restarted initializer reads the progress record and resumes after the last phase marked `done`.
A phase marked `started` but not `done` was interrupted: its partial writes are discarded and it
runs again. It never runs Finish against stores that disagree about what was loaded.

Before anything else the initializer classifies the stores, and each class has exactly one road. The
rows are read in order, and the first that matches is the road. A restore has no row: `tap.backup restore`
has already loaded and stamped the database before the start that follows it (owner ruling Q415):

| The stores hold | Road |
| --- | --- |
| Nothing (pristine, as the backup spec defines the word) | Seed load, or the full initialization if the seed is declined |
| A declared clone not yet activated | Activation, then Finish |
| Whatever the progress record names as `started` but not `done` | Discard that phase's partial writes and repeat it, on the road the progress record names (`seed` or `clone`): for `load`, drop and recreate the database, then load again from that road's source (the seed); for `files`, remove the staging directories, then stage again ([`req-tap-bake-initializer-2`](#one-initializer-per-installation)). |
| An activated installation, or a TAP installation made by a boot before this initializer existed | Finish only, which is today's boot of an existing installation |
| Anything else: objects but no TAP schema, or a partial TAP schema with no progress record naming a phase in flight | **Refuse, writing nothing**, and name what was found |

The seed is consulted only in the pristine row. A Codespace being restarted is in the activated-installation
row and goes straight to Finish. The progress record names its road from the first phase written, so a
seed load interrupted after it began is resumed as a seed load. A restore is not resumed here: one
that stops part-way leaves the target partly written, and the operator empties it and restores again
([`req-tap-backup-restore`](spec-tap-backup.md#restore)).

**Any refusal of the seed itself falls back to the full initialization of the pristine stores**:
pre-boot, schema and every population step, as today. A refusal is a bad digest, a key mismatch or a
refusal from the checked reader. A non-pristine target is never a reason to fall back: it is classified
above, and an unknown one is refused rather than initialized. The fallback writes a `TAP-WARN` line naming what declined and why,
and the run record carries the same reason. A fallback is never silent, and it never stops an
installation from coming up.

[`req-boot-snapshot-4`](spec-tap-boot-v0.md#pre-migrate-snapshot) and
[`req-tap-backup-restore`](spec-tap-backup.md#restore) keep a restore a human act. Seeding does not
contradict them, because it restores nothing of the installation's own. It is the first build of a
new installation from a reviewed, pinned artifact.

**As built, first slice (tap#1328).** `tap/initialize.py` is settings-free. The entrypoint runs it
before pre-boot whenever the boot record declares any identity value other than `environment`
([`req-tap-bake-identity-declared`](#the-record-declares-the-identity), tap#1731), in any image, against
the mounted volume `TAP_INSTALLATION_DIR`. Until tap#1731 it ran only in a product image, inferred from
the image's install manifest, so the phase 1 AWS box (the plain tap-web image run from a checkout) never
got an identity and stopped at migrate with `SECRET_KEY is not set`.

- **State store.** The volume holds `identity.json`, mode 0600: the secret key (only under
  `secret_key: mint`; a pointer's or the environment's key is never on the volume), the owner and search
  role passwords, the grid id, an activation id, a status and per-phase progress. The image prepares
  the mount point as `nonroot`, mode 0700, so a fresh named volume takes that owner and mode.
- **Classification.** The roads built so far are activate (an empty database with no identity),
  resume (a pending identity) and Finish (an active identity whose stamp matches the database).
  Everything else is refused, including a TAP database with no identity: adopting a database made
  without the initializer is not built yet. Activation stamps the database with its activation id
  and its grid id, as a database comment (`tap-installation:<activation id> grid:<grid id>`), so a
  volume and a database from different installations, or from different grids, are told apart. A
  stamp written before the grid id was part of it is matched by its activation id and rewritten with
  the volume's grid id on the next start.
  **Rollback (accepted, George 2026-12-06, Q120b):** that rewrite is one-way. An initializer from before
  tap#1731 compares the whole comment with `tap-installation:<activation id>` and refuses the rewritten
  stamp by name, so rolling back the image alone, against a database already started on this version,
  fails closed. A rollback restores a database snapshot taken before the new image's initializer
  first ran, whose comment is still the old form. Boot's own pre-migrate snapshot
  ([`req-boot-snapshot`](spec-tap-boot-v0.md#pre-migrate-snapshot)) does not qualify, because the
  entrypoint runs the initializer before boot. On the AWS box the qualifying snapshot is the update's
  step 4 backup, taken with the app containers stopped and before the new image starts
  ([Updating TAP On The Box](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#updating-tap-on-the-box)). No second stamp format
  is carried for compatibility.
- **The grid id.** Checked against both stores before anything is written
  ([`req-tap-bake-identity-declared-3`](#the-record-declares-the-identity)): a declared grid id that the
  volume or the database contradicts is refused, naming both ids.
- **The lock.** It covers activation, the entrypoint's schema steps (`tap.initialize locked --`)
  and Finish, so a second start waits rather than migrating, booting or issuing alongside the first.
- **The hand-off.** `/run/tap/installation.env` carries the owner's `DATABASE_URL`, the search role's
  password, the grid id and the activation id to the rest of the start. It carries no secret key:
  settings reads the key where the record declares it, in every process.
- **Finish.** `tap.initialize finish` runs `manage.py boot`, then records `finish: done`; a failed
  boot is fatal. On the first activation only, it records `issuing`, then prints a one-time
  `enroll_admin` link, so a crash can never issue a second one. Where an instance owner is named, as
  in a Codespace, it records `owner` and issues no link.
- **Not built yet.** The seed rows, clone activation and per-installation role names. The restore road
  ([`req-tap-bake-restore`](#restoring-an-installation)) is retired, not pending (owner ruling Q415).
- **Measured locally, 2026-11-22.** The playground's 15-plugin record, with no seed, on a compose file
  carrying only a bootstrap password. From `compose up` to HTTP 302, with one admin link printed: 107.6
  s on Docker and 113.5 s on rootless Podman, on a shared 12-core host.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-initializer-1 | One At A Time | In Development | Two initializers started together against one installation complete as one: one does the work, the other waits and then finds it done, including while the first drops and recreates the installation's database. | The lock is in the maintenance database; Two concurrent `tap.initialize run`s on one installation: one activated, one waited and took Finish (tap#1328); the drop-and-recreate case waits for the seed |
| req-tap-bake-initializer-8 | In-Flight Recorded First | Proposed | Killing the initializer after `pg_restore` has created some tables but before it finished, then restarting it, drops and reloads the database instead of refusing it, because the progress record names `load` as started. | The crash the classification would otherwise refuse |
| req-tap-bake-initializer-2 | Interrupted Anywhere | Proposed | Killing the initializer during each phase in turn (load, file staging, activation, Finish), then restarting it, yields an installation equal to an uninterrupted one. | One case per phase; the parity check of -4 |
| req-tap-bake-initializer-11 | Roots Are Mount Points | Proposed | With the file store and plugin data on separate compose named volumes, a seed publishes every root, and killing it at each entry's rename then restarting leaves each root holding exactly the archive's contents once. | Real volumes, not one disk |
| req-tap-bake-initializer-9 | Roots Commit Separately | Proposed | Killing the initializer after the first of several file roots is renamed into place, then restarting it, leaves every root holding exactly the seed's contents once; a root holding files without a `.tap-seed` marker is refused, not emptied. | |
| req-tap-bake-initializer-3 | Files Atomic | Proposed | After an interruption during file staging, each file root holds either nothing from the seed or all of it, verified against the manifest. | |
| req-tap-bake-initializer-4 | Same Installation Either Road | Proposed | A seeded and a full initialization of the same record produce the same Gryphon counts by entity type, the same schema (`tap.schema_parity`), the same recorded migrations, and the same file-store inventory and plugin-data hashes. | |
| req-tap-bake-initializer-5 | Fallback Is Loud And Complete | Proposed | For each seed refusal named above, the pristine installation initializes the full way and serves, and its run record and log name what declined and why. | One case per refusal |
| req-tap-bake-initializer-7 | Unknown Stores Refused | Implemented | Given a database holding an unrelated table, or a partial TAP schema with no progress row, the initializer exits non-zero naming what it found, and no migration, load or population write occurs. | `tap.initialize.classify`; on a real database an unrelated table was refused and the state volume left empty |
| req-tap-bake-initializer-6 | Restart Skips To Finish | Implemented | Starting an already-initialized installation runs neither load nor activation, and leaves its identity unchanged. | A restart took the Finish road with the same grid id and printed no second admin link |
| req-tap-bake-initializer-10 | First Admin Road Declared | Implemented | Every host that runs the initializer declares `TAP_FIRST_ADMIN_LINK`: `print` issues the one-time enrolment link at first activation, `owner` makes the named instance owner the first admin and refuses when `TAP_AUTH_INSTANCE_OWNER` names nobody, `none` issues no link. An unset or unknown value stops the initializer before anything is minted, naming the three. Nothing is inferred from the owner variable. `owner` is re-validated on every start. Once the first admin is settled as `owner` or `none`, a later `print` declaration issues no link on restart (it logs how to mint one by hand). | Issue# 1486 - tap; the AMI box declares `none` (`req-tap-aws-first-admin`); the playground declares `print` and its Codespace `owner` (playground PR 166) |

### Activating A New Installation
----
RID: `req-tap-bake-activate`

Status: `In Development`

Loading state and activating a new installation are separate steps. A seed load ends with an
unactivated installation, and so does a copy-on-write clone of an activated one: a clone holds its
source's grid id, lineage and role grants until it is activated. Activation is the one step that makes
the state somebody's. It applies to both:

| | Restore | Clone (backup spec) | Activation |
| --- | --- | --- | --- |
| Started by | A human, through `tap.backup restore` (owner ruling Q415) | Retired with `req-tap-backup-clone` (Q415); the column is kept as the record | The initializer, for a pinned seed or a declared clone |
| Grid id | Kept | New UUIDv7 | As the record declares: a new UUIDv7 (`mint`), or the named one ([`req-tap-bake-identity-declared`](#the-record-declares-the-identity)) |
| Lineage | — | `cloned_from` in the run record and a lineage batch | `seeded_from` or `cloned_from` (source digest or grid id, record digest, time) in the run record and a lineage batch |
| Entity ids | Kept | Kept | Kept |
| `SECRET_KEY` | Carried when the archive included it; otherwise as the record declares | Always new | New (`mint`), or the secret store's when the record points at one |
| Minted secrets | Carried when the archive included them; otherwise minted | Always new | Minted ([`req-tap-bake-minted-secrets`](#the-install-mints-what-it-can-generate)) |
| Database roles | The installation's own: the owner role takes the archived installation's password (`apply_owner_password`), and boot provisions the search role again (owner ruling Q415) | The installation's own, re-keyed | The installation's own, created or re-keyed for it |
| Users and passkeys | Kept | Kept | Seed: none. Clone: kept only when the operator declares the clone keeps people |
| Collector schedules | As captured | Paused | As the record declares for a seed; paused for a clone |

The installation's state records activation, with the grid id it minted. The initializer never
activates an installation twice.

**Activation is recoverable because it mints first and writes second.** Activation touches several
stores that commit independently: the grid id and lineage in the database, the role passwords in the
cluster, and the secrets in the secret store. So it never mints a value at the moment it writes one:

1. It mints every value at once (grid id, `SECRET_KEY`, role passwords, an activation id) and writes
   them to the installation's state store as `pending`, before anything else changes. From then on
   the state store is the source of truth for those values.
2. It applies each one idempotently from the stored value. Role passwords are set with `ALTER ROLE`
   to the stored password, and setting the same password again changes nothing. The grid id and the
   lineage batch are written insert-if-absent, keyed on the activation id. Secrets are copied to the
   secret store as the stored value.
3. It marks the values `active` and the phase `done`.

A restart that finds `activate: started` re-reads the pending values and re-applies them. It never
mints again, so an interruption between any two writes cannot leave a second password, a second grid
id or a duplicate lineage batch. A clone is declared, by the operator or the hosting tool that made
it, through the installation's initialization input. Its stores are not pristine, so declaring it is
how the initializer knows to activate it rather than treat it as initialized.

**Roles belong to the installation.** Postgres roles are cluster-wide. Several installations in one
cluster therefore never share the fixed `tap` and `tap_search_ro` role names, because re-keying one
installation's role would lock out its siblings. Each installation gets roles named for it, and
ownership is reassigned to them. A cluster that holds one installation, such as a Codespace's or a
dedicated RDS instance, may keep the plain names.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-activate-1 | New Identity | Proposed | After activation the grid id differs from the seed's or the clone source's, and a lineage batch names the source. | |
| req-tap-bake-activate-2 | Clones Activate | Proposed | A declared copy-on-write clone of an activated installation is activated by the initializer even though its stores are not pristine, and afterwards shares no grid id, secret or role password with its source. | |
| req-tap-bake-activate-3 | Once Only | Implemented | Re-running the initializer on an activated installation changes neither its grid id nor its secrets. |  |
| req-tap-bake-activate-5 | Interrupted Activation Reuses Its Values | In Development | Killing the initializer after each activation write in turn (role password, grid id, lineage, secret store), then restarting it, yields one grid id, one lineage batch, and role passwords and secrets that match the state store, with no value minted twice. | One case per write; The owner re-key is applied from the stored value and resumed without minting; the grid id, lineage and secret-store writes arrive with the seed |
| req-tap-bake-activate-4 | Siblings Unaffected | Proposed | Activating an installation in a cluster that hosts another leaves the other's roles, passwords and objects untouched. | |

### Restoring An Installation
----
RID: `req-tap-bake-restore`

Status: `Retired`

> **Retired 2026-12-29 (owner ruling Q415).** The restore road below, and the restore prepare that fed
> it, were never built. `tap.backup restore` now loads an archive directly, with the stack stopped,
> into an empty database, under this initializer's advisory lock and with its primitives; it sets the
> owner password and writes the stamp, and the next start takes the Finish road
> ([`req-tap-backup-restore`](spec-tap-backup.md#restore)). The text is kept as the record; nothing in
> it is to be built.

A restore brings an installation's own data back on a new host, under its own grid id
([`req-tap-backup-restore`](spec-tap-backup.md#restore)). It is a road of this initializer, because
this initializer is the only thing that loads a database. It runs at the first start after a human
has run restore prepare ([`req-tap-backup-restore-prepare`](spec-tap-backup.md#restore-prepare)). The
restore is still a deliberate human act, and nothing here starts one.

**Why it needs its own road.** A restored database cannot carry its stamp. The stamp is a database
comment (`COMMENT ON DATABASE`), and `pg_dump` without `--create` dumps no database-level properties;
`--create` cannot be combined with an all-or-nothing load (tested on Postgres 18.7, 2026-12-20). The
stamp also names the source's activation id, which no volume on the new host holds. So every road
built so far refuses a restored database: with no identity, as a TAP schema made without the
initializer; with a copied identity, as relations with no stamp from this installation.

**The pending identity.** Restore prepare writes `identity.json` with status `restore-pending`. It
holds the archived grid id, the archive digest, the mode, whether `--force` was declared, and the
secret key only when the archive included one and
the record declares `secret_key: "mint"`: a pointer's or the environment's key is never on the volume.
Restore prepare writes the file mode `0600`. It holds no role password, and no activation id of its own. Included minted
secrets are already in the volume's `secrets/`. The dump and the file members wait in a restore inbox
on the volume.

**The road**, under the installation lock, with progress recorded before and after each phase as for a
seed ([`req-tap-bake-initializer`](#one-initializer-per-installation)):

1. **Check.** Re-verify the inbox against the archive digest in the pending identity, and run the
   backup spec's version gate. Nothing has been written yet, so a refusal leaves every store as
   restore prepare left it.
   The database must be pristine, and each file root the archive carries must hold nothing but this
   restore's own staging. Anything else is refused: a restore never replaces an existing
   installation, and restoring in place is wipe, then restore (owner ruling Q306, 2026-12-20; in-place
   replacement is deferred to unified-systems-com/tap#2093). A root the archive omitted (`--only db`,
   `--skip`) is left exactly as it is.
2. **Load** the dump into the pristine database with
   `pg_restore --no-owner --no-privileges --exit-on-error`, as a seed is loaded: parallel jobs are
   allowed, and a failed load is discarded by dropping and recreating the database. `--no-owner` and
   `--no-privileges` make the owner role own every restored object and apply none of the source's
   grants, whose roles do not exist here. `--exit-on-error` stops the load at the first failing
   statement instead of carrying on and leaving a partial database. A failed load stops the start
   before Files, with the pending identity and the inbox in place.
3. **Files.** Stage the file store and plugin data from the inbox and rename them into place, with the
   same markers and per-root commits as a seed.
4. **Activate as a restore.** Mint a new activation id and new owner and search role passwords, and
   store them as `pending` before applying them. Keep the pending identity's grid id: the archived
   one for a restore, and for a clone the new one restore prepare minted, never the source's. The
   record's grid-id declaration is checked against it exactly as `check_grid_id` checks a named id, so a `mint`
   declaration adopts it, a named id must equal it, and an `environment` declaration's `TAP_GRID_ID`
   must equal it. Mint a secret key only where the record
   declares `mint` and none was carried. Leave carried minted secrets as they are, and mint any the
   record declares that were not carried. Re-key the owner role and write the stamp
   (`tap-installation:<new activation id> grid:<pending identity's grid id>`). Mark the identity `active` and
   record `restored_from` (archive digest, source grid id, time) in the identity and the run record.
5. **Finish**, as today, plus the restore's own steps
   ([`req-tap-backup-restore`](spec-tap-backup.md#restore)): clear sessions and claimed executions,
   and run `ANALYZE`. Then remove the restore inbox.

**A restore never falls back to the full initialization.** A seed that is refused falls back,
because a new installation loses nothing by being built the long way. A restore that is refused
would become a different, empty installation in place of the one the operator asked for. So a
refusal anywhere on the restore road stops the start, names why, and leaves the pending identity and
the inbox in place for the operator.

A clone takes the same road with the new grid id its pending identity carries, and activates as a
declared clone ([`req-tap-bake-activate`](#activating-a-new-installation)). Nothing on the road
substitutes the archive's grid id for it, because a clone holding its source's grid id is the two
live instances on one grid that the required mode exists to prevent.

The boot profile is never edited. A record declaring `grid_id: "mint"` restores correctly, because
under `mint` the initializer reads the grid id from the volume, and the restore put it there.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-restore-1 | Restored Database Accepted | Retired | A `restore-pending` identity and a pristine database complete the restore road, and the result is an active identity whose stamp names the archived grid id and a new activation id. | |
| req-tap-bake-restore-2 | Grid Id Kept, Roles Re-keyed | Retired | After the restore road under `--as-restore`, the grid id equals the archive's, and the owner and search role passwords differ from the source's and match the new identity. | |
| req-tap-bake-restore-11 | Clone Gets Its Own Grid Id | Retired | After the road under `--as-clone`, with a record declaring `grid_id: "mint"`, the grid id and the stamp's grid id equal the pending identity's new one and differ from the archive's. | |
| req-tap-bake-restore-3 | Interrupted Restore Resumes | Retired | Killing the initializer during each phase of the restore road in turn, then restarting it, yields the same installation as an uninterrupted restore, with no value minted twice. | One case per phase |
| req-tap-bake-restore-4 | Existing Installation Refused | Retired | A `restore-pending` identity with a database stamped by any activation, or with a file root the archive carries holding files the restore did not stage, is refused and nothing is dropped, moved or overwritten; a file root the archive omitted keeps its contents. | |
| req-tap-bake-restore-12 | Load Applies No Ownership And Stops On Error | Retired | A dump whose objects are owned by, and granted to, a role absent from the target loads with every object owned by the owner role and none of those grants; a dump with one failing statement stops the load at that statement, the database is dropped and recreated, and the start stops before Files with the pending identity and the inbox in place. | Fixes a fail-closed regression introduced by PR# 2091 - tap. Not `--single-transaction`, which the pre-#2091 text used: it cannot run with parallel jobs, and drop-and-recreate keeps the load all-or-nothing. |
| req-tap-bake-restore-8 | Replace Keeps The Old Database | Retired | Deferred with in-place replacement to unified-systems-com/tap#2093 (owner ruling Q306, 2026-12-20). | |
| req-tap-bake-restore-10 | Interrupted Prepare Refused | Retired | A start that finds a restore-prepare marker refuses, naming it, and neither loads a seed nor initializes a new installation, even when the database is pristine. | |
| req-tap-bake-restore-9 | Replace Authenticates | Retired | Deferred with in-place replacement to unified-systems-com/tap#2093 (owner ruling Q306, 2026-12-20). | |
| req-tap-bake-restore-7 | No Fallback | Retired | A restore refused at any phase, or interrupted after its load began and then restarted, never runs the full initialization: the start stops, naming why, or resumes as a restore with the archived grid id. | |
| req-tap-bake-restore-5 | Gate Before Writes | Retired | A version-gate refusal leaves the database, the file roots and the pending identity exactly as restore prepare left them. | |
| req-tap-bake-restore-6 | Mint Record Restores | Retired | A byte-identical record declaring `grid_id: "mint"` and `secret_key: "mint"` restores to the archived grid id, and to the archived key when it was included. | |

### Identity Belongs To The Installation
----
RID: `req-tap-bake-installation-identity`

Status: `In Development`

Activation mints the installation's secrets, each from a CSPRNG (`secrets`), and stores them in the
**installation's secret store**:

- `SECRET_KEY`, unless the record points it at a secret store instead
  ([`req-tap-bake-identity-declared`](#the-record-declares-the-identity));
- the installation's database role passwords (the owning role, and the search role
  [`req-boot-search-role`](spec-tap-boot-v0.md) re-keys on every boot);
- the grid id, through activation.

Where the store lives depends on the host:

- a volume private to the stack, for Compose and Codespaces;
- the platform's secret manager, for hosted installations (AWS Secrets Manager, Kubernetes Secrets);
- [`TAP_SECRETS_ROOT`](spec-tap-boot-v0.md) where an installation already keeps its secrets.

Every serving process, on every host, reads the secrets from that store. A replica joining the
installation, or a host replacing a failed one, consumes the existing secrets. It never rotates them,
and never mints a grid id. Rotation is a deliberate operator act, not a side effect of a new machine.

A host identity (`CODESPACE_NAME`, an EC2 instance id, a pod name) is therefore never the trigger for
minting. In a Codespace, host and installation coincide, so the Codespace's own first start is its
initialization. What keeps a prebuild from sharing secrets is that a prebuild does no
initialization: it pulls images and creates no installation state
([`req-tap-bake-hosts`](#one-lifecycle-every-host)).

Hostname-dependent values (`ALLOWED_HOSTS`, CSRF origins, `TAP_BASE_URL`) are not identity. They are
derived on each host at each start, as
[`req-tap-serving-codespace-5`](spec-tap-serving.md#the-one-click-codespace-is-the-first-deployment)
does in a Codespace today.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-installation-identity-1 | Minted By Activation | Implemented | The role passwords of an activated installation, and its `SECRET_KEY` where the record declares `secret_key: mint`, were created by its activation; no host-side command, image layer or repository file supplies them. A pointer- or environment-sourced key is supplied as [`req-tap-bake-identity-declared`](#the-record-declares-the-identity) says, and activation neither mints nor keeps one. | The deploy compose file carries only a bootstrap password, refused after the first start's re-key |
| req-tap-bake-installation-identity-2 | Two Installations Share Nothing | Implemented | Two installations initialized from the same image and seed have different `SECRET_KEY`s, role passwords and grid ids. |  |
| req-tap-bake-installation-identity-3 | Replicas Consume | Proposed | Starting a second serving host against an initialized installation changes no secret, role password or grid id, and both hosts serve the same sessions. | |
| req-tap-bake-installation-identity-4 | No Host Trigger | Implemented | Changing the host identity of an initialized installation (a new container, a new hostname, a new `CODESPACE_NAME`) causes no minting. | The initializer reads no host identity; a new container consumed the stored identity |

### The Record Declares The Identity
----
RID: `req-tap-bake-identity-declared`

Status: `Implemented`

An installation's identity is declared by its boot record, never inferred: not from the image type,
and not from whatever the environment happens to hold (aws-box Q113, tap#1731; explicit over silent
defaults). Every record carries a required `identity` block with two fields, neither of which has a
default:

| Field | Value | Meaning |
| --- | --- | --- |
| `grid_id` | `"mint"` | The initializer mints a UUIDv7 on the first start and keeps it in the installation volume. Every later start reads it back |
| | a UUIDv7 | Adopted only by an empty installation, or by one whose installation volume **and** database already carry that same id. Anything else refuses to start, naming both ids |
| | `"environment"` | `TAP_GRID_ID` from the environment: development and CI. Under the initializer it is adopted like a named id |
| `secret_key` | `"mint"` | Minted from a CSPRNG on the first start and kept in the installation volume. Under any other value no key is minted or kept there |
| | `{"secret": "<scope>:<key>"}` | Names an entry of the record's `secrets` section of kind `django_secret_key`, whose data holds the key as `secret_key` (convention: scope `tap.installation`, key `secret_key`). The value is resolved into memory at each process start, through the secret-source seam for `aws_secrets_manager`, and is never written to disk or logged |
| | `"environment"` | `SECRET_KEY` from the environment: development and CI |

The initializer runs whenever either field is anything but `environment`, whatever the image: a product
image declares too, and the image type no longer decides anything. It always mints the database role
passwords per installation; those are never declared. With both fields `environment` the initializer
does not run, and the environment supplies everything, as before. A record that declares a value the
initializer keeps, on a host that names no installation volume, refuses to start.

**Sharing a grid id is a choice, never an accident.** Every node stamps `originating_grid_id`
(`tap_grid/models.py`), so a restored database started under a fresh grid id would mix two grids. A
named grid id serves replacement and resurrection of an installation, and knowing a grid id ahead of
time. The database carries its grid id in the stamp activation leaves on it
([`req-tap-bake-initializer`](#one-initializer-per-installation)).

**Changing the `secret_key` declaration on a kept volume.** A volume that already holds a minted key
keeps it when the record moves to a pointer or `environment`: the key is left in place and never read,
so moving back to `mint` restores the same key and the sessions it signed. A volume activated without a
key, under a pointer or `environment`, gets one minted once on the first start whose record declares
`mint`, and keeps it.

**Sharing a secret key is for replacement only.** Two live installations sharing a `secret_key` accept
each other's sessions, CSRF tokens and signed links. A key is shared only to replace an installation,
never between two that run at once.

**Every process reads the declaration** (`tap/installation_identity.py`, called from `tap/settings.py`):
`mint` reads the installation volume, a pointer resolves the secret store, `environment` reads the
environment. A process started beside the server (`docker exec … manage.py`, the container's own health
check) therefore signs with the installation's key and stamps its grid id, not whatever the compose
file's environment holds. Where the initializer runs, the owning role no longer answers to the deploy
config's bootstrap password, so the same reader gives settings the kept owner and search-role passwords
too (the rest of `DATABASE_URL` stays the config's); before tap#1731 only the entrypoint's own children
had them, and a `docker exec` could not reach the database. Such a process never runs the initializer,
so settings checks a named (or environment) grid id against the one the installation volume keeps, and
refuses a mismatch naming both ids, as the initializer does. A pointer is resolved only from an
envelope that names the `source` (and, for `aws_secrets_manager`, the `secret_id`) its `secrets` entry
declares; a stray envelope of the same `scope:key` is refused before any value is fetched. The
entrypoint reads the declaration first, with the image's own interpreter (stdlib only, before any
venv), and stops with a `TAP-ABORT` on a record without the block. The validated loader
(`tap_boot.profile`) refuses the same record, and counts the secret-key pointer as the consumer of its
`secrets` entry.

Examples:

```jsonc
// The x1 AWS box: mint the grid id, keep the key in Secrets Manager.
"identity": {"grid_id": "mint", "secret_key": {"secret": "tap.installation:secret_key"}},
"secrets": [{"scope": "tap.installation", "key": "secret_key", "kind": "django_secret_key",
             "note": "The installation's Django signing key", "source": "aws_secrets_manager",
             "secret_id": "tap-ami-x1/secret-key"}]
// Development and CI.
"identity": {"grid_id": "environment", "secret_key": "environment"}
// A replacement for that box: the kept grid id named, the same key.
"identity": {"grid_id": "<the box's UUIDv7>", "secret_key": {"secret": "tap.installation:secret_key"}}
```

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-identity-declared-1 | Declared, Never Inferred | Implemented | A record without the `identity` block, or with a field missing or malformed, stops the entrypoint with a `TAP-ABORT` before anything is installed or minted, fails settings, and fails the validated load. | `tap/tests/test_installation_identity.py`, `tap_boot/tests/test_profile.py` |
| req-tap-bake-identity-declared-2 | Secret Key Pointer In Memory | Implemented | A `secret_key` pointer must name a `secrets` entry of kind `django_secret_key`; its value is resolved into memory at settings time, only from an envelope naming the source the entry declares, and TAP writes it to no file, hand-off or log line (where it rests is the entry's source: the store for `aws_secrets_manager`, the operator's own envelope for `disk`, which TAP reads and never creates); the initializer mints and keeps no key for a pointer or `environment`; and a pointer that resolves to no key refuses without printing a value. | Unit-tested through a `disk`-sourced envelope; the `aws_secrets_manager` source path is the existing seam (`tap.runtime_secrets.apply_source`) |
| req-tap-bake-identity-declared-3 | A Grid Id Is Adopted, Never Overwritten | Implemented | A named (or environment) grid id is adopted by an empty installation, or one whose volume and database both carry it; a volume or database carrying another id refuses the start, naming both ids, and writes nothing; settings refuses the same mismatch with the volume in any process, a `docker exec` included. | `tap.initialize.check_grid_id`; proven on a throwaway compose stack (tap#1731) |
| req-tap-bake-identity-declared-4 | Any Image | Implemented | The plain tap-web image run with the development entrypoint from a checkout, given a record declaring `grid_id: mint` and `secret_key: mint`, mints its identity, reaches migrate and serves health; a restart reads back the same grid id and key. | Proven on a throwaway compose stack (tap#1731) |

### The Install Mints What It Can Generate
----
RID: `req-tap-bake-minted-secrets`

Status: `In Development`

> **Built 2026-12-13 (tap#1904), short of one run.** `tap/minted_secrets.py` holds the generators and the create-if-absent write; `tap.initialize` calls it under the installation lock; `tap_boot.profile` and the schema accept and check `source: "mint"`; the minted envelopes are loaded from `<TAP_INSTALLATION_DIR>/secrets` beside `TAP_SECRETS_ROOT` (`tap.secrets_root.minted`, `tap_cares.secrets.loader.load_secrets(extra_roots=…)`, `tap_auth.idp_adapter`). Not yet run: a whole start of a product image whose record declares it (`-1`); the first is the playground's local compose stack.

Some secrets are issued by an outside party (an API token, a client secret). Others the installation can make for itself: its Django signing key already is (`secret_key: mint`), and the agent authorization server's RSA signing key (kind `oidc_signing_key`, `req-tap-auth-oauth-server`) could be, but today only the dev command `mint_dev_oidc_signing_key` makes one. So a record-defined install cannot turn that server on.

Owner ruling 2026-12-13, Q79, verbatim: "Q79: a yes, b yes, c yes, d yes, e explain more about what this entails? are we weakening / bypassing any security here?" Item b, as put to the owner: `mint` becomes a general secret source for kinds the install can generate itself (tap#1904).

```jsonc
"secrets": [{"scope": "auth", "key": "agent-oauth", "kind": "oidc_signing_key",
             "note": "The agent authorization server's signing key, made by this installation", "source": "mint"}]
```

#### Implementation

- **A source, beside `disk` and `aws_secrets_manager`.** `mint` is declared on a `secrets` entry. Core supplies it; it is not a plugin's source.
- **Stored as an ordinary envelope, in a second place.** The minted secret is a standard `<scope>/<key>.secret.json` envelope with inline data, under `<TAP_INSTALLATION_DIR>/secrets`, never under `TAP_SECRETS_ROOT`, which a stack mounts read-only and a compose stack may not have at all. The runtime loads both places. A `scope:key` present in both is refused, never chosen between: the loader records the second as a duplicate and the signing-key reader stops, naming it.
- **Every stored secret is checked before anything is written.** The initializer checks them first, under the lock, before it mints an identity, stores anything or changes a database password, so a damaged entry anywhere in the record stops the start with nothing written at all. A stored envelope that routes its value to a secret source is damaged too: a minted secret holds its value inline. A new envelope is staged in a file created exclusively, never through a link, under directories that are real. "Valid for its kind" includes the size floor the reader enforces (2048 bits for the signing key), so a key the reader would refuse is never reported found. A refusal names the field that is wrong and what was expected, never what the file holds.
- **What the runtime reads from the installation volume.** Only envelopes of kinds an installation can mint; any other kind there is recorded and skipped. The signing-key reader moves from the provisioned place to the minted one only when the provisioned place holds no file of that name; a file that is present and unusable is a refusal. The runtime reads only under a path the initializer would accept, by the one shared rule (`tap.minted_secrets.is_installation_dir`); any other value names no minted secrets.
- **A minted secret outlives its declaration.** Removing the `mint` entry from a record leaves the envelope in the volume, readable as before, as a minted secret key is left when the record moves to a pointer. Removing it is a deliberate act on the volume. A record that then declares the same `scope:key` with another source and provisions it has two, which is refused.
- **Only where an initializer runs.** A record whose identity is wholly `environment` runs no initializer, so a `mint` entry there is refused at profile load.
- **A kind opts in** by declaring a generator with its parameters. A record naming `mint` for a kind with no generator is refused at profile load, naming the kind. The one kind with a generator at first is `oidc_signing_key` (RSA, the size `mint_dev_oidc_signing_key` makes today and never below the 2048 bits `req-tap-auth-oauth-server` requires).
- **Not the Django secret key.** `django_secret_key` declares no generator: that key is minted only by `identity.secret_key: "mint"`, and an `identity.secret_key` pointer still resolves only through a `disk` or `aws_secrets_manager` envelope and keeps nothing (`req-tap-bake-identity-declared`). A pointer that names a `mint` entry is refused at profile load.
- **Create if absent, never replace.** Owner note 2026-12-13, verbatim: "it should not overwrite an existing secret if it was set on a previous boot." The initializer makes the secret on the first start whose record declares it, under the installation lock, and keeps it in the installation volume with the same file mode and reader as the minted secret key (`req-tap-bake-identity-declared`). On every later start it finds the stored secret, leaves it byte for byte as it is, and the initializer's log says "found", not "minted" (line `[i1c1]`, which names the entry and its kind and never its value). A valid secret of that kind already at that place is kept whoever put it there, an earlier boot or a person restoring a volume. So a second boot never invalidates what the first one's key signed.
- **A stored secret that cannot be read, or is not valid for its kind, stops the start (D8, decided).** Owner ruling 2026-12-13, Q86. The start stops, naming the file and why, and mints nothing: a replacement would silently invalidate every token the old key signed and hide the damage.
- **Not on the ladder.** A `secrets` entry's `source` is one entry of a list of objects, so it is the record's alone (`req-boot-record-operator`); no environment variable or flag turns minting on.
- **Never in a record, an image or a prebuild.** The value is created after the prebuild guard (`req-tap-bake-hosts-1`), so two Codespaces from one prebuild hold different keys.
- **Rotation is not designed (D6, decided as stated).** Owner ruling 2026-12-13, Q86. A minted key lives as long as the installation volume. When the volume is replaced, tokens signed with the old key stop verifying and clients sign in again. Stated, not solved.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-minted-secrets-1 | Minted At First Start | In Development | A record declaring an `oidc_signing_key` with `source: "mint"` and `auth.agent_oauth` enabled starts with the authorization server on, with no envelope placed and no command run; a second start uses the same key. | Owner ruling 2026-12-13, Q79b. |
| req-tap-bake-minted-secrets-2 | Two Installations Differ | Implemented | Two installations from one image and record hold different minted keys. | As `req-tap-bake-installation-identity-2`. Tested on the minting function with two installation directories, not by starting two images. |
| req-tap-bake-minted-secrets-3 | Only Kinds That Declare A Generator | Implemented | `source: "mint"` on a kind with no generator fails profile validation, naming the kind. | |
| req-tap-bake-minted-secrets-4 | A Prebuild Mints Nothing | Implemented | A Codespace prebuild's start creates no minted secret: the entrypoint's Codespace derivation, which fails in a prebuild for want of a name, runs before the initializer, and the initializer is minting's only caller. | `req-tap-bake-hosts-1`. Held by the order of the entrypoint, tested on its text; not observed in a real prebuild. |
| req-tap-bake-minted-secrets-5 | A Second Boot Keeps The Key | Implemented | After two starts of one installation the stored key is byte-identical, and the second start's initializer log says it was found. | Owner note 2026-12-13. |
| req-tap-bake-minted-secrets-6 | An Existing Secret Is Not Replaced | Implemented | A valid secret of the kind placed at the minted secret's place before the first start is kept unchanged, and nothing is minted. | Owner note 2026-12-13. |
| req-tap-bake-minted-secrets-7 | A Damaged Secret Stops The Start | Implemented | With the stored secret unreadable or invalid for its kind, the start stops naming it and the file is left as it was. | D8, owner ruling 2026-12-13, Q86. |

---

### The Crypto Verdict Travels With The Image
----
RID: `req-tap-bake-crypto-bom`

Status: `Proposed`

The crypto-BOM system gate
([`req-fips-crypto-bom-system-gate`](spec-fips.md#boot-time-system-gate)) reads every ELF file in the
venv and `/usr/bin`, and parses every core and plugin source file. Its static scan depends on those
bytes and on the waiver policy in the boot record, so the build runs it there. The verdict is a
detached attestation on the finished image ([`req-tap-bake-attest`](#attested-artifacts)), and it
names its inputs: the image digest, the install manifest's digest, and the digest of the record's
waiver policy.

**The scan reads the finished image, not a stage of its build.** The build pushes the image, then
starts a container from the **pushed digest** and runs the gate inside it, then attests the result
against that same digest. Nothing is built or pushed after the scan. Any layer added later produces
a different digest, which the attestation does not name, so the verdict cannot be carried onto bytes
it never read.

At start, a deployed product image ([`req-tap-bake-immutable-env`](#the-deployed-environment-is-the-images))
accepts the attested verdict instead of rescanning only when all of these hold:

- the running image's digest is the attested one;
- **nothing is mounted over any path the scan reads or the interpreter imports from**, by any mount
  type (bind, named volume or tmpfs). That covers the venv, `/usr/bin`, `/usr/lib`, the application
  source and every plugin's source. A deployment declares its writable paths (data directories,
  the file store, logs, `/tmp`), and the initializer refuses the attested verdict if any mount's
  destination is on, under or above a scanned path. A read-only root alone is not enough, because a
  mount replaces what is under it;
- the container's root filesystem is **read-only** (`read_only: true` in compose,
  `readOnlyRootFilesystem` in Kubernetes, `readonlyRootFilesystem` in ECS). An image digest
  authenticates the layers, not a container's writable upper layer, so without this the venv and
  source could change after the container was created;
- the record's waiver policy hashes to the attested digest.

Anything else runs the full gate as today: a development stack, a bind-mounted tree, a changed
waiver, or a verdict that does not verify. A writable venv's stamp is not evidence that the scanned
bytes are unchanged, so it never qualifies.

Two things do not move. The `tap.fips` self-check still runs on every start, because it observes the
live provider state, which no build-time scan can stand in for. And the gate's refusal rule is
unchanged: an unwaived non-validated provider still stops the instance.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-crypto-bom-1 | Verdict Attested | Proposed | Every product image build publishes a crypto-BOM verdict attestation naming the image digest, manifest digest and waiver-policy digest. | |
| req-tap-bake-crypto-bom-2 | Verified Inputs Only | Proposed | A deployed product image whose digest and waiver policy match the attested verdict, with a read-only root and no mount of any type on, under or above a scanned path, skips the rescan. Changing either digest, any such mount (a bind over `/usr/bin`, or a named volume over source included), or a writable root runs the full gate. | The mount check reads `/proc/self/mountinfo`, not the deploy config |
| req-tap-bake-crypto-bom-3 | Self-Check Kept | Proposed | The `tap.fips` self-check runs on every start of every image, attested verdict or not. | |
| req-tap-bake-crypto-bom-5 | Scanned By Digest | Proposed | The build's gate runs in a container started from the image's pushed digest, and the attestation names that digest. An image with any layer added after the scan does not verify against the verdict, and its start runs the full gate. | |
| req-tap-bake-crypto-bom-4 | Refusal Unchanged | Proposed | A product image containing an unwaived non-validated provider fails its build's gate, and if forced past the build, still refuses to serve at start. | |

### Django Starts Once
----
RID: `req-tap-bake-startup`

Status: `Proposed`

A seed saves the schema and the population. It does not save building about 2,000 model classes and
Django's registries, and today's entrypoint pays for that several times over. `createcachetable`, the
schema-mode resolution, `migrate`, the queue supervisor, `boot` and the gunicorn workers each start
their own Django process, one after another. gunicorn runs with `preload_app = False`, and its
configuration notes that a cold import can take tens of seconds (`docker/gunicorn.conf.py`).

So start-up is the next cost after the seed, and it is measured and reduced like the others:

- The initializer runs as **one** Django process. Cache table, schema or load, activation and Finish
  all run in it, instead of one process per step.
- Model import and registration are **profiled** (`python -X importtime`, and timing of
  `apps.populate()`) on the playground record. The profile is recorded with the launch timings.
- The product image ships **compiled bytecode** for its whole environment, so no worker compiles
  sources at start.
- **Preloading** the app in gunicorn's master is decided deliberately, not adopted as a tweak. It
  saves an import per worker, but conflicts with development's code reload and needs every
  import-time side effect checked for safety under fork. It may be on for deployed product images and
  stays off for development.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-startup-1 | One Initializer Process | Proposed | On a deployed product image, the initializer's steps run in a single Python process. | |
| req-tap-bake-startup-2 | Import Cost Recorded | Proposed | The launch timings for a product include the measured Django set-up time for its record, from a profile taken on the target machine class. | |
| req-tap-bake-startup-3 | Bytecode Shipped | Proposed | A product image's environment contains compiled bytecode for every installed module, and starting it writes no `.pyc` file. | |
| req-tap-bake-startup-4 | Preload Decided | Proposed | `preload_app` is set explicitly per image kind, with the fork-safety review recorded for any image that turns it on. | |

### One Lifecycle, Every Host
----
RID: `req-tap-bake-hosts`

Status: `Proposed`

The artifacts and the initializer are the same everywhere. What differs is how the artifacts arrive,
where the secret store lives, and how many hosts serve:

| Host | Initializer | Secret store | Notes |
| --- | --- | --- | --- |
| Codespaces, isolated Compose | The web container's start, once per Codespace | A stack-private volume | A prebuild only pulls images, makes no secret and creates no installation state. Turning prebuilds on is a maintainer's call, because it spends Actions minutes and storage. |
| Local session stacks | `spawn-session.sh`, given a seed reference | The session's secrets root | Development keeps its venv volume ([`req-tap-bake-immutable-env-4`](#the-deployed-environment-is-the-images)) |
| Dedicated managed Postgres (RDS, Aurora) | A one-shot task, then the serving service | The platform's secret manager | `pg_restore --no-owner`, so the managed instance's roles own the objects. Test the managed roles' privileges and the restore's job count against the instance class. |
| Several installations in one cluster | One task per installation | Per installation | Distinct roles per installation ([`req-tap-bake-activate`](#activating-a-new-installation)). For many installations quickly, a template database (`CREATE DATABASE … TEMPLATE`) or Aurora clone per installation, each then declared and activated. |
| Replicas, ECS or Kubernetes, scale to zero | One job per installation, serialized by its advisory lock | The platform's secret manager | Serving pods only read state and secrets. Start-up time is Django's ([`req-tap-bake-startup`](#django-starts-once)). |

Replacing a compromised installation is then the same act as launching one: a new installation from a
known, attested seed, with fresh secrets and roles, in the time a launch takes.

**A Codespace on the initializer's road.** A Codespace whose compose file runs a product image with
`TAP_INSTALLATION_DIR` is an installation like any other, with three Codespace-specific rules in the
entrypoint:

- **The Codespace derivation runs before the initializer.** It needs the Codespace's name, which a
  prebuild never has; it waits, runs out and aborts the container, so a prebuild never reaches the
  initializer and mints nothing that every Codespace made from it would share. The derivation reads
  no Django setting, so running it first costs nothing.
- **The secret key is the initializer's.** The derivation still writes the hostname values and the
  instance owner, but `scripts/codespace-env --no-secret-key` leaves `SECRET_KEY` out and creates no
  key file in the workspace.
- **Boot runs once.** Finish boots the installation under its lock, so the Codespace's own boot step
  stands aside when the installation was initialized.

A workspace Codespace (no installation) keeps its signing key in `.codespace-secret-key`, minted once
under a lock so two first runs end with one key. Where `flock` is missing, the lock is a directory that
is never visible without its holder's entry inside, a file named for the holder's PID and a token unique
to that holding (built privately and renamed into place; released by removing that entry and then the
empty directory, and by a trap when the run is interrupted). One whose PID is gone, or that holds no
holder entry, is broken rather than waited on, and nothing bounds the wait on a live holder. Breaking
removes only the entry the breaker observed, by its full name, and then the directory only if that left
it empty, so a lock another run re-took in between is never broken. The key's path must hold nothing
or a regular file: a directory or a symlink there is refused before the key is read from it or written
to it, because `cat` would serve whatever a symlink points at and `mv -f` would move the key inside a
directory and report success.

The instance owner is the first admin, granted on their first sign-in
([`req-tap-serving-codespace-7`](spec-tap-serving.md)), so Finish issues no passkey enrolment link
when `TAP_AUTH_INSTANCE_OWNER` names one: a JSON object with a numeric `user_id`, the shape the
derivation writes. An owner it could not resolve leaves the value empty, and an empty, `{}` or
malformed value names nobody, so the link is issued as on any other host. The derivation sets
`TAP_PASSKEY_ORIGIN` to the forwarded origin, which that link's passkey ceremony requires; without it,
on 2026-11-23, a Codespace whose owner lookup failed could mint no link and had no way in. The compose file then carries only a bootstrap database
password and no generated secret, so the devcontainer's `initializeCommand` generates none either.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-hosts-1 | Prebuild Initializes Nothing | Proposed | A Codespace configuration using this lifecycle generates no secret and starts no database in `initializeCommand`, `onCreateCommand` or `updateContentCommand`. | Enforced by a test over the devcontainer config |
| req-tap-bake-hosts-2 | Spawn Takes A Seed | Proposed | `spawn-session.sh` started with a seed reference serves without running bakeable population, and its run record names the seed. | |
| req-tap-bake-hosts-3 | Managed Database Loads | Proposed | An initialization against a database whose objects must be owned by a role other than the dump's completes with `--no-owner`, and the installation serves. | |
| req-tap-bake-hosts-4 | Replica Start Is Serving Only | Proposed | A second serving host started against an initialized installation reaches serving without taking the initializer lock or writing installation state. | |
| req-tap-bake-hosts-5 | A Codespace Mints At Its Own Start | In Development | In the entrypoint, the Codespace derivation precedes the initializer and aborts when no Codespace name arrives; for an installation it passes `--no-secret-key`, so the key is the initializer's; the Codespace boot step does not run for an initialized installation; and Finish issues no enrolment link when an instance owner is named. | The order and the flags are read from the entrypoint; the derivation and Finish are run in tests |
| req-tap-bake-hosts-6 | The Workspace Key Survives An Interrupted Mint | Implemented | Without `flock`, a key-lock directory left with no PID or a dead PID is broken and the run mints; a run terminated while it holds the lock releases it; breaking a stale lock never breaks one another run re-took after it was read; and a directory or a symlink at `.codespace-secret-key` (a symlink to a valid-looking key included) is refused before it is read or written: the run fails, serves no key from it and writes nothing there. | Review of #1724; `tap/tests/test_codespace_env.py` |

### The Launch Is Timed
----
RID: `req-tap-bake-launch-budget`

Status: `Proposed`

A speed claim holds only if it is measured, so every launch measures itself. The run record carries
the duration of each phase from container start: environment, initializer lock, seed fetch and check,
load, file staging, activation, Finish, Django set-up and first response. It also records which road
the installation took, seeded or full.

**The infrastructure phase is the budget's hinge.** The plugin, crypto, schema and population phases
add up to 229 s of the playground's 403 s. Removing all of them still leaves 174 s, mostly the 170 s
before the web container starts. So a 2-minute Codespace depends on cutting the infrastructure
phase, and that is measured first, before the seed is built. A spike on a real Codespace, on the
playground's machine size, records:

- creation to container start with and without a prebuild, and on a prebuild miss;
- image download and extraction time for the product image;
- first usable page.

GitHub documents what a prebuild runs (the `onCreateCommand` and `updateContentCommand` lifecycle
steps) but not whether images pulled during it, or compose volumes, survive into a codespace. Only a
real codespace can answer that.

A product that ships a baked installation states its launch budget in its own spec and proves it on
the real host. The playground's target is 2 minutes from Codespace creation to the site answering
(ruled 2026-11-21, Q10 in the make-it-fast session). The spike either confirms it is reachable or
reports how far it misses, before anyone commits to it as a budget. The 2026-11-21 estimate, which the
spike replaces:

| Phase | Today | Baked (estimate) |
| --- | ---: | ---: |
| Machine and image pull | 170 s | 30 to 60 s if a prebuild caches the images; unproven |
| Plugin install | 68 s | 0 |
| Crypto gate | 12 s | about 1 s (the self-check only) |
| Schema and population | 149 s | 10 to 15 s (a 15-plugin schema dump restored in 5 s on 12 cores; not a 4-core measurement) |
| Activation | — | about 5 s |
| Django set-up and first response | inside the schema phase | 10 to 20 s, unmeasured at 2,000 models |

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-bake-launch-budget-1 | Phases Recorded | Proposed | Every run record of a baked installation carries each phase's duration and the road taken. | |
| req-tap-bake-launch-budget-2 | Infrastructure Measured First | Proposed | Before the seed is built, a real-Codespace spike records creation-to-container-start with a prebuild hit, a miss and none, plus image pull and extraction, on the playground's machine size. | |
| req-tap-bake-launch-budget-3 | Playground Under Two Minutes | Proposed | A fresh rampart-20x-playground Codespace, created from the repository's default branch, answers on its forwarded port within 120 s of creation, measured on a real Codespace and recorded with the run. | The X1 target; confirmed or revised by -2 |

#### Future

- **A data-directory fast path.** Shipping a Postgres data directory would save the load, an
  estimated 10 s. It was ruled out for now (Q11) because it bakes in role passwords and is tied to one
  Postgres build. Revisit it only if a measured launch misses its budget because of the load.
- **Other storage engines.** A desktop TAP on SQLite fits the same lifecycle: build, initialize once,
  serve. A Postgres dump does not fit it. Seed loaders are therefore storage-specific behind the
  common initializer, and the manifest names which loader a seed needs.
- **Memory snapshots** (Firecracker or CRIU, as Fly.io's suspend and resume does). These could remove
  Django start-up too, but they bring back the uniqueness problems this spec avoids, and Fly does not
  guarantee a snapshot survives. Both roads would still be needed.
- **Seed freshness.** The playground's mock data carries absolute dates, so a seed built once looks
  older every day. A scheduled rebuild keeps it current at no launch-time cost.

#### Development

The first draft (PR# 1283 - tap, `25bdaa70`) drew seven findings in a Codex review on 2026-11-21. Each
finding, how it was checked, and its answer are recorded on the pull request
(issuecomment-7063973771). This history explains why the design is shaped as it is; it is not a
substitute for reviewing it. This revision makes these changes:

- It keyed minting on the host's identity (cloud-init's rule). That rotates secrets whenever a
  replica or replacement host appears, so minting now belongs to activation, and identity to the
  installation.
- It had no single owner for initialization. The initializer is now serialized by an advisory lock,
  with durable progress and staged files.
- It put new identity inside the seed load. A database clone, which is never pristine, could not
  have been activated, so loading and activation are now separate steps.
- It used fixed role names. Postgres roles are cluster-wide, so roles are now per installation in a
  shared cluster.
- It left out the file store, so stored files are now carried, or refused until they can be.
- It bound the crypto verdict to a writable venv stamp and to an image digest embedded in the image.
  The first is no evidence and the second is impossible, so the verdict is now a detached
  attestation over verified inputs.
- It assumed every population step was bakeable. Steps are now classified, and completion is read
  before preflight.
- It treated the Codespace target as reachable, but even with every TAP phase removed 174 s would
  remain. The infrastructure phase is now measured before the seed is built.
- It relied on PEP 610 VCS metadata that a wheel install does not carry, so the install manifest
  replaces it.
- It ignored Django start-up, which is now its own requirement.
- Round 2 of the review (`7026c51e`) found three more gaps, and this revision closes them:
  - An image digest does not cover a container's writable layer, so skipping the crypto rescan now
    also requires a read-only root filesystem.
  - A non-pristine target had been listed as a reason to fall back to full initialization, which
    would have initialized an unknown database. Stores are now classified first, and unknown ones are
    refused.
  - Verifying an attestation against the repository alone admits any workflow that can mint one, so
    verification now pins the signer workflow and a protected ref.
- Round 5 (`fa5b6245`) found three recovery gaps, and this revision closes them. The scan could
  read an intermediate stage, so it now reads a container started from the pushed digest.
  Activation could mint twice across a crash, so it now mints everything first, into the state
  store, and applies from there. A crash partway through renaming several file roots had no defined
  cleanup, so each root now commits separately, with a marker that identifies the seed's own partial
  writes.
- Round 4 (`b0cb33e1`) found that the read-only root still allowed a mount of any type over a
  scanned path. The skip now also requires that no mount sits on, under or above a scanned path. The
  FIPS spec's pointer no longer restates the conditions, so the two cannot drift apart.
- Round 3 (`af974155`) found that the lock and recovery contradicted each other. A lock held on the
  installation's database can't survive dropping that database, and a crash mid-load left a partial
  schema with no progress row, which the classification would have refused. The lock now lives in the
  maintenance database, and progress is recorded in the state store before each phase starts.
