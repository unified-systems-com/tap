# TAP On One AWS Instance

## Philosophy

**Bottom line.** The first way a customer runs TAP in their own AWS account is one EC2 instance,
in a commercial region or GovCloud, launched from a **stock Amazon Linux image** (AL2027, with AL2023
supported) and configured on the instance itself. No TAP image of an operating system is baked. A
Terraform module creates the AWS objects (the instance, an internal load balancer, roles, encrypted
volumes, empty secret entries, the backup plan), and an Ansible playbook, run on the instance at first
boot and again for every later change, installs the container engine and starts TAP in its published
container images, pinned by digest, with every byte of state on a separate encrypted EBS volume. The
customer's boot record lives in its own git repository and is a pinned input to the deployment. The
box's declared shape is driven from a CI pipeline (GitHub Actions first, Jenkins too) and from git;
nobody runs it from a laptop, and no S3 bucket is involved. Nobody logs in with a standing credential:
the pipeline and people reach the box over a declared access channel (SSM, SSH or Teleport), all of
which are SSH with short-lived keys. Every choice the box makes, from how it gets a TLS certificate to
how long it keeps a backup, is written in one validated declaration and is never inferred. A later
high-availability tier (ALB, ECS on Fargate, RDS) implements the same deployment contract and is out of
scope here except where the two share it.

**Phase 1 is a staging box** ([Phase 1 Is Staging](#phase-1-is-staging), aws-box Q96, 2026-12-04). It is
production-grade at the network edge, in its sign-in and in its data, but TAP's code on it is a git
checkout on the data volume, and the people and agents who sign in to the box may change that code,
restart the stack, commit and push fixes, and update packages. The hardened read-only product image is
a later phase.

The plan changed on 2026-12-03 from a baked Marketplace AMI with a CloudFormation template to this
one (rulings recorded in PR# 1500 - tap). Requirements that only the AMI plan needed are kept with the
status `Retired` and a note, so their history stays readable. The file was `spec-tap-deploy-ami.md`
with `req-tap-ami-*` identifiers until the rename to this name and `req-tap-aws-*` (decision D18, Issue# 1515 - tap).

This spec exists because TAP has a lifecycle but no deployment. [`spec-tap-baked-instance.md`](spec-tap-baked-instance.md)
defines build, initialize once, serve and upgrade, and its host table already lists "a hosted
installation on AWS" without saying what that host is. [`spec-tap-serving.md`](spec-tap-serving.md)
owns what the artifact does at the network edge and stops at the proxy it assumes is there.
[`spec-tap-backup.md`](spec-tap-backup.md) defines the full backup and leaves "frozen containers
(images plus volume snapshots)" to a later spec. `unified-systems-com/tap#640` says it in one line:
TAP has no AWS deployment at all. This spec is that deployment, for one box.

Six convictions shape the requirements below.

**TAP runs only in containers, on the images CI ships.** The box runs the images CI already builds,
signs, attests and scans. They carry the pinned OpenSSL FIPS provider with its fail-closed self-check
(`tap/fips.py`, wired in `docker/entrypoint.sh`) and the crypto-BOM gate (`tap/crypto_bom.py`).
Installing TAP into the host's own Python would be a second distribution that loses both. The playbook
adds a container engine and host tools around the images on a stock operating system. In phase 1 the
image is the runtime and TAP's code is a git checkout bind-mounted into it, the way a development stack
runs ([Phase 1 Is Staging](#phase-1-is-staging)); the image as the *only* TAP artifact, with the
product's plugins baked in (`req-tap-bake-product-image`), is the later hardened phase
([`req-tap-aws-image-only`](#the-image-is-the-only-tap-artifact), Backlog).

**One box is one installation, and the data volume is the installation.** Everything that makes this
installation itself (its database, its identity, its secrets, its files, its logs) lives on one EBS
volume. The root volume and the instance are disposable: a new instance from the stock image,
configured by the same playbook and given the same data volume, is the same installation
([`req-tap-bake-installation-identity`](spec-tap-baked-instance.md#identity-belongs-to-the-installation)).
That is what makes recovery from a dead host, a change of instance type and a move to Amazon Linux's
successor the same act. Updates are a different act: TAP updates by replacing its containers in place,
one service at a time, and the host is only the environment they run in.

**Declared, not defaulted.** The standing rule is explicit over silent defaults: never infer a choice
from absence, and fail loudly. A box that boots without a declared TLS mode, log destination, backup
retention or egress policy refuses to serve and names the missing field. Every number in this spec
(a retention, a cadence, a size, a timeout) is written either as the customer's declared value or as
an open decision for the maintainer with its failure impact; none is a silent default.

**TAP grants an agent nothing; a person may bring one.** TAP's v0 AI is read-only
([`req-ai-readonly-v0`](spec-ai-integration.md)), and TAP has no machine credential or MCP server yet
(`tap#175`, `tap#162`). The deployment builds no agent operation of its own
([`req-tap-aws-agent`](#agent-operation), Retired). On a staging box a person who signs in over the
declared channel may run an agent in their own session; that agent acts with that person's access, and
what it does is that person's act ([`req-tap-aws-staging`](#working-on-the-staging-box)). Secret values
move between the customer and AWS Secrets Manager; the deployment never routes one through an agent.

**Core ships no transports.** Anything that talks to an AWS API (publishing a metric, reading Secrets
Manager) is host tooling the playbook installs, or a separately released, allow-listed distribution
such as `aws-secrets-source` (`tap/secret_sources.py`). Core Python gains no cloud SDK because of this
spec.

**Driven from CI and git (ruled 2026-12-03).** What a deployment is (which release, which boot record,
which channels, which network) is a set of variables in a git repository, and the only thing that
changes a box's declared shape is a pipeline run of the deploy repository's one CLI. Plan and apply are
separate, reviewed steps; the pipeline holds no long-lived AWS key; and nothing in this spec needs an S3
bucket. On a phase 1 staging box, TAP's code and packages are the exception: people on the box may
change them by hand, and those changes are theirs to carry back to git (aws-box Q96).

### Phase 1 Is Staging

Ruled 2026-12-04 by George (aws-box Q96, with Q96b to Q96d and an addendum the same day). Phase 1's
single box is a **staging** server: a production server that can still be changed, one step on from a
standard development server on AWS. George's words: "We want to be on the path to a prod baked image
system, but by the time we get to that we'll more likely ship the full ecs -> rds experience. So this is
getting us closer to that, without locking us down prematurely." And: "we want to give people the
ability to login to the box, run an agent, make changes to the code, restart it, etc. They should still
be able to submit their fixes to github and update their packages."

**Production-grade, and kept as specified (Q96c).**

- The `tap-nginx` TLS edge with its hardening: non-root, a read-only container, its 14 required
  settings, and the timeout chain ([`req-tap-aws-tls-edge`](#the-tls-edge-tap-nginx)).
- The containers pinned at fixed addresses on the declared app subnet (aws-box Q87), so the edge
  reaches gunicorn by address and needs no resolver.
- The scoped container-credentials service, with IMDS denied to containers
  ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only),
  [`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared)).
- SSM-only access in the first pass, with nothing on 22 ([`req-tap-aws-access`](#declared-access-channels)).
- The internal ALB with its ACM certificate ([`req-tap-aws-tls`](#tls-modes)).
- Okta/OIDC sign-in ([`req-tap-aws-idp`](#identity-provider-at-first-boot)).
- The data volume and its backups ([`req-tap-aws-data-volume`](#the-data-volume),
  [`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots)).
- Postgres with durable settings: no `fsync`, `synchronous_commit` or `full_page_writes` override
  ([`req-tap-aws-postgres`](#postgres-in-the-shipped-container)).
- gunicorn as the server, and production settings derived from the declaration: hostname, proxy trust,
  `DEBUG` off ([`req-tap-aws-runtime-2`](#the-staging-runtime), [`req-tap-aws-tls-6`](#tls-modes)).
- The declaration and its validation ([`req-tap-aws-declaration`](#the-box-declaration)).

**Changeable, which is new (Q96d).**

- TAP runs from a **git checkout of tap on the data volume**, cloned at a declared release tag to start
  with and bind-mounted into `web` ([`req-tap-aws-runtime`](#the-staging-runtime)).
- The **venv and the uv cache are writable named volumes**, with the development stack's image-stamped
  seed mechanics ([`req-dev-multisession-volumes-one-image`](spec-dev-multisession.md#the-cache-and-venv-belong-to-one-image)).
- **Pre-boot installs the record's plugins** into that venv at every start
  ([`req-tap-aws-boot-record`](#booting-a-customer-record)).
- The **bootstrap secret source** installs through the existing development hook
  (`TAP_SECRET_SOURCE_DISTS`, `docker/entrypoint.sh`), fed the hash-locked requirements file the deploy
  release pins, with `--require-hashes` ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)).
- **People and agents** sign in through the declared access channel, run an agent, edit code, restart
  the stack, commit and push fixes to GitHub, and update packages
  ([`req-tap-aws-staging`](#working-on-the-staging-box)).

**The operator's, not TAP's (addendum, 2026-12-04).** The box gives a person or agent a normal checkout
to work in. How they authenticate to GitHub, how they keep their changes visible against `main`, and how
they reconcile with it are up to them, the way they are on any developer's machine; TAP builds nothing
for these. One guarantee stays in the spec: an update never silently discards local changes. It stops,
says what it found, and the operator decides ([`req-tap-aws-app-update-15`](#updating-tap-on-the-box)).

**What staging gives up, stated.** A box whose code people change is not the reviewed, attested artifact
CI built: the image's digest still pins the runtime (the interpreter, the FIPS provider, the system
libraries), but the code and the venv are whatever the checkout and the last sync made them. A person's
shell on the host carries root, so an agent run there reaches whatever that person can, including a
running container's memory; the scoped identity and in-memory secrets bound what TAP's own processes
reach, not what a person on the host reaches. That is a deliberate widening: the role a person uses for
everyday work on a staging box is the break-glass role, with host root, and an agent a person brings runs
with that same reach. `web`'s root filesystem is writable too, beyond the checkout, venv and cache
mounts. The record's plugins and the box's packages resolve from the index at start, as on a development
stack.

**The road ahead.** The hardened, read-only product-image shape is a later phase, not phase 1. Its
parked pieces are the declared writable package layer (Issue# 1661 - tap, branch
`issue-1661-package-layer`) and baking from a record with no plugins (Issue# 1665 - tap), and the
requirements that need them are kept, set `Backlog`, each with a pointer here:
[`req-tap-bake-immutable-env`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images) on
the box, [`req-tap-aws-image-only`](#the-image-is-the-only-tap-artifact) and
[`req-tap-aws-runtime-1`](#the-staging-runtime) "No Development Shape". The likelier production path is
not that phase but the managed-service shape: RDS for the database (Issue# 1516 - tap) and the container
deploy beyond one box (Issue# 1613 - tap), toward ECS and RDS. Phase 1 moves toward that shape without
locking the box down before it arrives.

### What TAP is today, and what this spec adds

Statements in this spec are one of two kinds, and each says which. **As built** describes TAP today and
cites the file. **New** is a requirement this spec adds; every requirement here is `Proposed`.

| Area | As built (cited) | New here |
| --- | --- | --- |
| Images | `tap-web` and `tap-db` built on Wolfi, multi-arch, attested and Trivy-scanned on every main push (`.github/workflows/publish-images.yml`, `trivy-nightly.yml`); product images baked `FROM tap-web@digest` (`.github/workflows/bake-product-image.yml`, `req-tap-bake-product-image`) | A release manifest naming every digest of one product release, verified before the box runs it |
| Lifecycle | One initializer per installation under an advisory lock in the maintenance database, durable progress, minting of `SECRET_KEY`, role passwords and grid id (`tap/initialize.py`, `req-tap-bake-initializer`); a `TAP_FIRST_ADMIN_LINK` (`print`, `owner` or `none`) is required (`req-tap-bake-initializer-10`) | The box declares `none`; the first admin comes from the IdP (`initial_admins`, or a `group_roles` mapping to `tap_admin`), and break-glass is `enroll_admin` in a native Session Manager shell |
| Reference compose | Two containers, `db` and `web`, by digest, an `installation` volume, a bootstrap database password the initializer re-keys (`deploy/compose.yml` in `rampart-20x-playground-tap`) | A staging definition: no bootstrap constant, durable Postgres, persisted logs, production serve profile, restart policies, a systemd unit; TAP's code from a git checkout on the data volume with writable venv and cache volumes (phase 1) |
| Serving | gunicorn sync workers, WhiteNoise, fail-closed settings, `TAP_SECURE_PROXY_SSL_HEADER` unset by default (`tap/settings.py:209-226`, `req-tap-serving-server`); proxy posture Proposed (`req-tap-serving-proxy`) | A TLS edge on the box and the trusted-proxy settings derived from it |
| Health | `manage.py health --set readiness` in the image `HEALTHCHECK` every 120 s (`Dockerfile:497`); no unauthenticated HTTP health endpoint (`req-tap-health-exposure`, `/healthz` removed) | Host-side probes that turn the CLI verdict into metrics and alarms |
| Logs | Text lines on stderr through the scrubbing formatter (`tap/logging.py:305-314`); the JSON sink is Proposed (`req-tap-logging-format-6`) | JSON on the box, shipped by the container engine to a declared destination |
| Backup | Full backup Proposed (`spec-tap-backup.md`); pre-migrate `pg_dump` snapshot (`req-boot-snapshot`) | A nightly application-consistent dump on the data volume, AWS Backup snapshots of that volume under Vault Lock (the frozen-containers tier for one box), scheduled restore tests |
| FIPS | Pinned OpenSSL FIPS provider 3.5.9 (CMVP #5586) in both images, system-wide activation, crypto-BOM gate (`docker/build-openssl-fips.sh`, `spec-fips.md`) | A FIPS-mode host, and a boundary statement that says which module covers which hop |
| Secrets | `*.secret.json` envelopes under `TAP_SECRETS_ROOT` (default `/run/tap-secrets`, `tap/settings.py:330`); a value may route to an allow-listed external source (`tap/secret_sources.py`, `req-tap-plugin-depres-sources`, Partially Implemented) | Where each kind of secret lives on the box, and how it gets there without an agent seeing it |
| Deployment | None: TAP has no AWS deployment (`tap#640`) | A Terraform module, an Ansible playbook and one CLI in a deploy repository, run by a CI pipeline, with the boot record in its own repository; phase 1 is a staging box people may work on |

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Apply To Signed-In | A customer goes from one pipeline run of `terraform apply` to a signed-in first admin on a TLS hostname, with no default credential anywhere and nothing reachable on port 22 from outside unless they declared SSH. |
| 2. | Every Choice Declared | Every operational choice is a field in one validated declaration; a missing or invalid one stops the box loudly. |
| 3. | Recoverable From A Bad Update | A failed update rolls back to the previous release from its pre-update dump and snapshot, and a snapshot restore is proven once by test. Surviving the loss of the instance or a region, and restores proven on a schedule, are future capabilities (Issue# 1526 - tap, Issue# 1525 - tap). |
| 4. | Two Layers, Both Updatable | TAP (core and plugins) and the host (Amazon Linux, kernel, engine) each update deterministically, in place, from the pipeline, with a snapshot before and a stated way back. |
| 5. | Legible To Standard Tooling | Health is a CLI verdict (`manage.py health`) the pipeline and an operator read over the declared channel. Logs, metrics, alarms and SIEM delivery are future capabilities (Issue# 1521 - tap, Issue# 1523 - tap, Issue# 1524 - tap). |
| 6. | Driven From A Pipeline | Every change to a box's declared shape, from first apply to a TAP update, is a reviewed pipeline run from git, with no laptop step and no stored AWS key; on a phase 1 staging box, people may also change TAP's code and packages by hand. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-aws-shape | [One Box, One Installation](#one-box-one-installation) | Proposed | Stock Amazon Linux (AL2027, AL2023 in the matrix) + container engine + host tools + TAP images by digest; data on its own EBS volume |
| req-tap-aws-provision | [Provisioned By Terraform](#provisioned-by-terraform) | Proposed | One Terraform module creates every AWS object; it never writes a secret value; user-data is a minimal bootstrap |
| req-tap-aws-host-config | [Configured On The Host By Ansible](#configured-on-the-host-by-ansible) | Proposed | First boot runs the playbook locally at a pinned commit; every later change is the pipeline pushing it over the declared channel |
| req-tap-aws-pipeline | [Driven By A Pipeline](#driven-by-a-pipeline) | Proposed | One CLI wrapped by GitHub Actions (first) and Jenkins; OIDC roles only; plan and apply gated; drift detected; sandbox end-to-end per release |
| req-tap-aws-repos | [Three Repositories](#three-repositories) | Proposed | Deploy code, environment, boot record: separate lifecycles; a record change reaches a box only through a reviewed bump |
| req-tap-aws-registry | [Images From A Declared Registry](#images-from-a-declared-registry) | Proposed | `image_registry` is required (GHCR or the customer's); images by digest; credentials by role or by Secrets Manager name |
| req-tap-aws-image-only | [The Image Is The Only TAP Artifact](#the-image-is-the-only-tap-artifact) | Backlog | Later hardened phase (aws-box Q96b; Issue# 1661 - tap, Issue# 1665 - tap): TAP's code only from the image. Phase 1 runs a checkout ([`req-tap-aws-runtime`](#the-staging-runtime)) |
| req-tap-aws-boot-record | [Booting A Customer Record](#booting-a-customer-record) | Proposed | A required `boot_record` variable: a git commit and sha256, a private repo's token named beside it; fetched, verified, bind-mounted; not hermetic |
| req-tap-aws-secrets | [Secrets From Secrets Manager, In Memory Only](#secrets-from-secrets-manager-in-memory-only) | Proposed | The record's `secrets` section points at Secrets Manager; values live only in TAP's memory; a scoped container-credentials endpoint |
| req-tap-aws-runtime | [The Staging Runtime](#the-staging-runtime) | Proposed | A staging definition of the reference compose under one systemd unit; images by digest, no build, durable Postgres; TAP's code from a checkout on the data volume, venv and cache as stamped named volumes |
| req-tap-aws-staging | [Working On The Staging Box](#working-on-the-staging-box) | Proposed | People and agents sign in over the declared channel and change code, restart, commit, push and update packages; GitHub credentials and reconciling with `main` are the operator's |
| req-tap-aws-declaration | [The Box Declaration](#the-box-declaration) | Proposed | The environment repository's variables, rendered to one JSON document, JSON-Schema-validated, every choice explicit; the box refuses to serve without it |
| req-tap-aws-data-volume | [The Data Volume](#the-data-volume) | Proposed | Fixed layout on a separate encrypted EBS volume; refuse to start on the root volume |
| req-tap-aws-first-boot | [First Boot Mints Everything](#first-boot-mints-everything) | Proposed | No credential in anything the box is built from; bootstrap DB password per box; identity declared by the record (`grid_id: mint`, `secret_key` a Secrets Manager pointer) and kept by the initializer |
| req-tap-aws-first-admin | [The First Admin Comes From The Identity Provider](#the-first-admin-comes-from-the-identity-provider) | Proposed | `TAP_FIRST_ADMIN_LINK=none`; the first admin comes from the IdP; break-glass is `enroll_admin` in a native Session Manager shell |
| req-tap-aws-idp | [Identity Provider At First Boot](#identity-provider-at-first-boot) | Proposed | The record's `auth` section declares an `openid_connect` provider; the box boots ready to sign in through it; proved on Okta first |
| req-tap-aws-access | [Declared Access Channels](#declared-access-channels) | Proposed | `access.channels` from `ssm`, `ssh`, `teleport`, no default; all are SSH with short-lived keys; nothing on 22 from outside unless `ssh` is declared |
| req-tap-aws-iam | [Narrow Roles](#narrow-roles) | Proposed | Instance profile, pipeline plan and apply roles, break-glass, app secrets, restore-test and agent roles, each scoped by tag |
| req-tap-aws-imds | [IMDSv2 Only, Hop Limit Declared](#imdsv2-only-hop-limit-declared) | Proposed | `http_tokens = required`; whether containers may reach IMDS is a declared choice |
| req-tap-aws-kms | [Encryption Keys Are Declared](#encryption-keys-are-declared) | Proposed | `kms: aws-managed | customer` declared, no default; AWS-managed keys acceptable for the first pass |
| req-tap-aws-network | [Ingress And Egress](#ingress-and-egress) | Proposed | 443 in from the ALB's security group only; 443 out to any destination; per-plugin egress and strict egress deferred (Issue# 1528 - tap) |
| req-tap-aws-tls | [TLS Modes](#tls-modes) | Proposed | An internal ALB with an ACM certificate (recommended), or ACME HTTP-01, ACME DNS-01 (Route 53), customer-supplied, ACM exportable, Private CA, or the customer's terminator; one declared |
| req-tap-aws-tls-edge | [The TLS Edge (`tap-nginx`)](#the-tls-edge-tap-nginx) | Proposed | `tap-nginx`, a buffering terminator in front of gunicorn, inside the crypto-BOM; FIPS cipher policy |
| req-tap-aws-tls-renewal | [Renewal Is Watched](#renewal-is-watched) | Backlog | Deferred 2026-12-03 to Issue# 1522 - tap |
| req-tap-aws-logs | [Structured Logs Leave The Box](#structured-logs-leave-the-box) | Backlog | Deferred 2026-12-03 to Issue# 1521 - tap |
| req-tap-aws-siem | [SIEM Ingestion](#siem-ingestion) | Backlog | Deferred 2026-12-03 to Issue# 1523 - tap |
| req-tap-aws-health-metrics | [Health, Metrics And Alarms](#health-metrics-and-alarms) | Backlog | Deferred 2026-12-03 to Issue# 1524 - tap |
| req-tap-aws-backup | [A Local Dump And Locked Snapshots](#a-local-dump-and-locked-snapshots) | Proposed | A nightly `pg_dump` on the data volume, inside AWS Backup snapshots under Vault Lock; no S3 bucket |
| req-tap-aws-backup-retention | [Retention And Copies](#retention-and-copies) | Proposed | Declared retention, cross-region and cross-account snapshot copies, Vault Lock mode |
| req-tap-aws-restore-test | [Restores Are Tested On A Schedule](#restores-are-tested-on-a-schedule) | Backlog | Deferred 2026-12-03 to Issue# 1525 - tap |
| req-tap-aws-release | [One Release, One Manifest](#one-release-one-manifest) | Proposed | Core and plugins version independently; a signed release manifest names every digest and pinned host component |
| req-tap-aws-app-update | [Updating TAP On The Box](#updating-tap-on-the-box) | Proposed | Replace the app containers in place from the pipeline: verify, dump, snapshot, initializer and migrations, health gate, rollback |
| req-tap-aws-db-update | [Updating The Database Container](#updating-the-database-container) | Proposed | Replace the `db` container on its own, inside one Postgres major and the running release's supported range |
| req-tap-aws-os-update | [Updating The Host](#updating-the-host) | Proposed | Locked Amazon Linux release versions, patches by the playbook in a declared window, kernel reboots, engine updates |
| req-tap-aws-replacement | [Replacing The Instance](#replacing-the-instance) | Backlog | Deferred 2026-12-03 to Issue# 1526 - tap |
| req-tap-aws-pg-major | [Postgres Major Upgrades](#postgres-major-upgrades) | Proposed | Detected and refused in place; dump and restore by a deliberate act |
| req-tap-aws-fips | [FIPS On The Box](#fips-on-the-box) | Proposed | Host FIPS mode set by the playbook; TAP's own provider in the containers; a stated boundary per hop |
| req-tap-aws-postgres | [Postgres In The Shipped Container](#postgres-in-the-shipped-container) | Proposed | The shipped `tap-db` container as shipped; no box-specific tuning |
| req-tap-aws-sizing | [Sizing And Vertical Scaling](#sizing-and-vertical-scaling) | Proposed | Measured presets; resize by stop, change type, start |
| req-tap-aws-failure-model | [The Single-Host Failure Model](#the-single-host-failure-model) | Proposed | Named failures, stated RPO and RTO, automatic recovery where AWS offers it |
| req-tap-aws-support-bundle | [Support Bundles](#support-bundles) | Retired | Retired 2026-12-03: moved to the backlog (Issue# 1510 - tap) |
| req-tap-aws-agent | [Agent Operation](#agent-operation) | Retired | Retired 2026-12-03: not built in this deployment; operator access is the declared channels |
| req-tap-aws-marketplace | [Marketplace Listing](#marketplace-listing) | Retired | Retired 2026-12-03: no AMI in this plan; a listing, if it returns, wraps the same bootstrap |
| req-tap-aws-boundary | [Authorization Boundary Documentation](#authorization-boundary-documentation) | Backlog | Deferred 2026-12-03 to Issue# 1527 - tap |
| req-tap-aws-cost | [Cost Is Stated](#cost-is-stated) | Proposed | A per-preset cost model from the AWS price list, kept with each release |
| req-tap-aws-contract | [The Deployment Contract](#the-deployment-contract) | Proposed | The interface this box and the later HA tier both implement |

### One Box, One Installation
----
RID: `req-tap-aws-shape`

Status: `Proposed`

The product is one EC2 instance launched from a **stock Amazon Linux image**, never a TAP-built one.
The instance carries:

- **Amazon Linux**, a declared release (`os`, required, no default): AL2027 leads, and AL2023 stays in
  the end-to-end matrix until AL2027 is generally available with validated FIPS modules (ruled
  2026-12-03). The image is the one AWS publishes through its SSM public parameter for that release,
  resolved to an image id at plan time and recorded in the plan, at a recorded release version
  ([`req-tap-aws-os-update`](#updating-the-host)).
- **A container engine** (`docker` and `containerd` from the distribution's repositories) and the
  Docker Compose plugin, installed by the playbook ([`req-tap-aws-runtime`](#the-staging-runtime)).
- **Packages the stock image may leave out and the box needs**, installed by the playbook:
  `amazon-ssm-agent` where the `ssm` channel is declared, `screen` (Session Manager logging on Linux), and the CloudWatch agent. Which of
  these each release's image already carries is checked by the playbook, not assumed.
- **Host tools**: the systemd units, the declaration validator, the backup and probe scripts, and
  the scripts behind the allow-listed operations, all installed by the playbook from the pinned deploy
  release and listed in that release's host SBOM.
- **The release's images**, pulled by digest from the declared registry
  ([`req-tap-aws-registry`](#images-from-a-declared-registry)).

At launch the instance gets a **root volume**, which holds the OS, the engine and its image store and
nothing else of value, and a **data volume**, a separate encrypted EBS volume that holds the whole
installation ([`req-tap-aws-data-volume`](#the-data-volume)). One box serves one installation. TAP
stays single-tenant (AGENTS.md, "Do not introduce multi-tenancy").

The deploy unit around the instance is the Terraform module of
[`req-tap-aws-provision`](#provisioned-by-terraform), and what runs on the instance is the playbook of
[`req-tap-aws-host-config`](#configured-on-the-host-by-ansible). There is no AMI build, no Packer and
no CloudFormation template (ruled 2026-12-03). A Marketplace listing, if it returns, would wrap the
same bootstrap ([Future](#future)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-shape-1 | Nothing Of Value On Root | Proposed | Terminating the instance and deleting its root volume loses no installation state: a new instance from the same stock image, configured by the same playbook and given the data volume, serves the same grid id with the same users. | The test that defines "the data volume is the installation" |
| req-tap-aws-shape-2 | Template Launches Clean | Retired | Retired 2026-12-03 with the CloudFormation template; `req-tap-aws-provision-1` replaces it. | |
| req-tap-aws-shape-3 | AMI SBOM | Retired | Retired 2026-12-03 with the AMI; `req-tap-aws-shape-5` replaces it. | |
| req-tap-aws-shape-4 | Undeclared Waits | Proposed | A box whose declaration is missing or invalid starts no TAP container, listens on no TCP port, and reports `undeclared` through its health metric and through `TAP-Status`. | |
| req-tap-aws-shape-5 | Host SBOM | Proposed | Every deploy release ships an SBOM covering the host packages the playbook installs (with the OS release versions it was tested on), the Compose plugin, `aws-secrets-source`, the host tools and the image digests it pulls. | |
| req-tap-aws-shape-6 | Both Releases Tested | Proposed | Each deploy release passes the sandbox end-to-end on AL2027 and on AL2023, and `os` without a value is refused. | Until AL2023 leaves the matrix by ruling |

### Provisioned By Terraform
----
RID: `req-tap-aws-provision`

Status: `Proposed`

One Terraform module, in the deploy repository ([`req-tap-aws-repos`](#three-repositories)), creates
every AWS object a box needs and nothing on the instance:

- the instance (with `http_tokens = required` and the declared hop limit,
  [`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared)), its root volume, the data volume and the
  plugin data volume, all three encrypted with the declared key, and a minimal user-data bootstrap;
- the internal ALB, its listener and target group, the ACM certificate request, and the hostname's
  record in a Route 53 private hosted zone ([`req-tap-aws-tls`](#tls-modes));
- the security groups ([`req-tap-aws-network`](#ingress-and-egress));
- the instance profile and the app secrets role (the restore-test profile arrives with restore testing, Issue# 1525 - tap)
  ([`req-tap-aws-iam`](#narrow-roles)); the pipeline's OIDC roles live in the environment's account
  set-up, not in the module, because they must exist before the first apply;
- the installation's KMS key, or a reference to the customer's;
- Secrets Manager entries under the declared prefix, with their resource policies, each given its
  value by the apply through a write-only argument (below);
- the CloudWatch log groups, metric filters and alarms ([`req-tap-aws-health-metrics`](#health-metrics-and-alarms) (deferred, Issue# 1524 - tap));
- the AWS Backup vault (with Vault Lock), plan and selection, and the account-level block on public
  EBS snapshot sharing ([`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots)).

**No secret value is ever in Terraform state or a plan (ruled 2026-12-03; how values arrive ruled
2026-12-06, aws-box Q123).** A value set with `secret_string` sits in plaintext in the state file, so
the module never uses it. The apply writes each entry's value through the write-only argument
`secret_string_wo` (Terraform 1.11+), which Terraform sends to AWS and does not record in state or
the plan. Each entry is declared, with no default, as either generated (Terraform makes the value from
an ephemeral `random_password`, as for the Django `SECRET_KEY`) or input (its JSON object arrives in an
ephemeral input variable, from the operator's environment or the CI system's secret store). A value is
written when the entry is created and again only when its declared write version is raised, which is
how it rotates. Nobody puts a value in through the console. A check in the pipeline fails a plan or a
state that carries a value the credential-pattern scanner flags.

**State is the environment's concern (ruled 2026-12-03).** The module declares no backend and
prescribes none. The environment repository's root configuration declares its own backend (any
Terraform backend: S3 with native locking, HCP Terraform, GitLab-managed state, and so on), and the
CLI passes its settings through as partial configuration (`terraform init -backend-config=<file>`).
This spec requires only that state be shared, locked, and free of secret values.

**User-data is a bootstrap, not a configuration.** It installs a pinned `ansible-core` into a virtual
environment, checked against its hashes, and runs the playbook once at a pinned commit of the deploy
repository ([`req-tap-aws-host-config`](#configured-on-the-host-by-ansible)). It carries no secret and
no choice beyond that commit and the declaration it hands the playbook. Anyone with
`ec2:DescribeInstanceAttribute`, and any process on the host that can reach IMDS, can read user-data,
so nothing in it may be secret.

**User-data never changes the instance after launch.** With the AWS provider,
changing an instance's `user_data` stops and starts it, or replaces it when `user_data_replace_on_change`
is set, before any play runs. That would bypass the ordered update every play performs. So the instance
resource carries `lifecycle { ignore_changes = [user_data] }` and never sets
`user_data_replace_on_change`: user-data is read once, at launch, to bootstrap. Every later change (a new
deploy commit, a new declaration, a new record) reaches the host only through a pushed play
([`req-tap-aws-host-config`](#configured-on-the-host-by-ansible)). A deliberate replacement is the
replacement run ([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap)), never a side effect of an edited
bootstrap.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-provision-1 | Applies Clean | Proposed | One pipeline run of `apply` from an empty account set-up reaches a signed-in first admin in each declared partition, on AL2027 and AL2023, with no manual step: the apply writes every secret value (aws-box Q123). The instance launches only after every secret value is written, so first boot never reads an empty entry. | The sandbox end-to-end; X1 is its first run |
| req-tap-aws-provision-2 | No Value In State | Proposed | With every secret entry filled, a scan of the Terraform plan, the state and the rendered user-data finds no secret value, and the pipeline's check fails a plan seeded with one. | |
| req-tap-aws-provision-3 | No Backend In The Module | Proposed | The module declares no `backend` block; an environment configuration that declares none, or one without locking, is refused by the CLI before `init`. | |
| req-tap-aws-provision-4 | User-Data Change Is Inert | Proposed | Changing the deploy commit or the declaration that user-data embeds yields a plan with no stop, start or replacement of the instance, and the change reaches the host only through the next pushed play. | Plan inspected in the sandbox end-to-end |
| req-tap-aws-provision-5 | Every Secret Has A Write | Proposed | A plan whose secret writes do not declare exactly the declared secret entries fails, naming the mismatch; a warning is not enough. | Code review of tap-deploy-aws PR 2, 2026-12-07: a `check` block only warned |
| req-tap-aws-provision-6 | Names Fit Before Apply | Proposed | A name prefix that would make any resource name exceed its AWS limit (the load balancer and target group names, capped at 32 characters) is refused at plan, before any resource is created. | Code review, 2026-12-07: the prefix is capped at 28 |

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
half of the pipeline's one-operation rule ([`req-tap-aws-pipeline`](#driven-by-a-pipeline)): Ansible does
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
recovery ([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-host-config-1 | Pinned Bootstrap | Proposed | User-data names one deploy-repository commit and installs `ansible-core` by version and hash; a branch or tag in its place is refused. | |
| req-tap-aws-host-config-2 | Converges | Proposed | A second real run of the playbook at the same commit reports no change, and the grid id, schema version, container start times and queue job activity are the same before and after it. | Not check mode: a real execution |
| req-tap-aws-host-config-3 | One OS Role | Proposed | Every task that differs between AL2023 and AL2027 lives in the OS role, and the rest of the playbook runs unchanged on both. | A test over the playbook |
| req-tap-aws-host-config-4 | One Play On The Host | Proposed | A play pushed while first-boot `ansible-pull` (or another play) holds the execution lock waits for it and does not run any task until the lock is released; the lock file is on the root filesystem, outside every mount the play manages, and is held from before the first task (data-volume preparation included) to the end of the operation. | |
| req-tap-aws-host-config-5 | Interrupted Run Recovers | Proposed | Killing the runner, dropping the connection, and rebooting the host, each at the named boundaries of an update (after the dump, after the image pull, mid-migration, after the health gate), leaves a box the next play completes or rolls back to a healthy release, with the journal recording which. | `rescue`/`always` alone do not satisfy this |

### Driven By A Pipeline
----
RID: `req-tap-aws-pipeline`

Status: `Proposed`

Every operation on a deployment is a subcommand of one CLI in the deploy repository: `deploy plan`,
`apply`, `update-tap`, `update-db`, `update-host`, `backup` and `drift`, plus the read-only `status`
and `preflight`. `replace` and `restore-test` are not available until instance replacement and restore
testing ship (Issue# 1526 - tap, Issue# 1525 - tap); the CLI refuses them, naming the issue. A GitHub Actions workflow and a Jenkinsfile are thin wrappers that
call it and hold no logic, so a deployment is CI-agnostic. The GitHub Actions reference ships first and
is what TAP's own testing uses; the Jenkinsfile follows (ruled 2026-12-03).

- **Identity.** The pipeline assumes AWS roles through OIDC federation only: a read-only plan role
  and a scoped apply role, and no long-lived access key anywhere. GitHub's OIDC provider works in
  GovCloud IAM; Jenkins gets the same through its agent's instance role or an OIDC plugin.
- **Gates.** `plan` runs on every pull request to the environment repository and posts its plan; `apply`
  and every state-changing operation run only after a required reviewer approves (a GitHub environment,
  or a Jenkins `input` step), and the plan that was reviewed is the one applied.
- **What a pull-request plan may run.** A pull request's Terraform configuration runs with the plan
  role's credentials, so the plan is a trust boundary. Same-repository pull-request configuration does run
  under that role: the bound is the plan role itself (read-only, secret-free), which is the accepted
  residual; the lock file and the policy check narrow what runs but are not the trust anchor. Plans run only for branches in the environment
  repository itself, never for pull requests from forks. The root configuration commits its provider
  lock file (`.terraform.lock.hcl`) and calls the deploy module pinned to a release. A policy check in
  the environment repository's CI fails the pull request before the plan if the configuration uses an
  `external` data source or a `local-exec` provisioner. The plan role can read what `terraform plan`
  reads: the state (which holds no secret value, [`req-tap-aws-provision`](#provisioned-by-terraform)),
  and describe and list access to the deployment's resources; it cannot call `GetSecretValue`, write
  state, or change anything.
- **One mutating operation per installation.** Terraform's state lock is released before the plays run,
  so it cannot stop a second run changing the account while the first migrates TAP or restores a
  volume. Every state-changing subcommand (`apply`, `update-tap`, `update-host`, `update-db`, `backup`)
  runs in one CI concurrency group per installation: GitHub Actions `concurrency` with
  `cancel-in-progress: false` and `queue: max` (GitHub, May 2026: up to 100 queued runs per group;
  without `queue: max` a group keeps only one pending run and a third arrival cancels the second), or a
  Jenkins lockable resource. A newer run **queues** behind an active one and never cancels it. When a
  queued run starts, it re-checks its preconditions (the environment commit, record digest, image
  references and target installation still match what was approved, and the installation's current
  release is the one the approval assumed) and refuses if any has gone stale, rather than applying an
  obsolete operation. The host's execution lock
  ([`req-tap-aws-host-config`](#configured-on-the-host-by-ansible)) is the second line.
- **The pipeline is a privileged host administrator.** Once the apply role holds a session on the box,
  it can do anything there: Ansible needs root and runs arbitrary modules, so no per-command allowlist
  on the host constrains it, and this spec does not claim one. What protects that authority is around
  the session, not inside it: OIDC federation with no stored key, the protected environment with
  required reviewers, approval bound to every input (below), keys valid for 60 seconds, and one
  operation at a time. A deployment that needs finer limits on what automation may do on the host uses
  the `teleport` channel and Teleport's role-based access control
  ([`req-tap-aws-access`](#declared-access-channels)).
- **Approval binds every input.** What the reviewer approves is not only a Terraform plan. The approval
  record names the environment commit, the deploy-code commit, the digest of the rendered Ansible inputs
  (the declaration and play variables), the boot record's digest, the image references and the target
  installation, and the run refuses to proceed if any of them differs from what was approved. The
  approval binds when a secret is written, not its value. A value is written only by an approved plan
  that either creates the entry (the first apply, or a plan that recreates a missing one) or raises
  its write version, which is among the rendered inputs. A plan that does neither writes nothing.
  An input secret's value is deliberately not in the approval record: a value, or a digest of one, in
  a durable record is a leak. Terraform needs an ephemeral input at plan time as well as at apply, but
  never saves it in the plan file, and a write-only argument's value has no effect on what the plan
  shows. So only the apply job reads real values, from a protected CI environment no other job can
  use. Every plan, the one that is approved and any plan for a pull request, supplies placeholder
  values of the same shape, and no plan job can read the secret store. That a saved plan made with
  placeholders applies with the real values is checked when the pipeline is built (X2), and the
  pipeline is not used until it passes. Between approval and apply, the real value is guarded by the
  CI system's own access control, which the approval does not replace. Anyone the CI system lets edit that environment's secrets (on GitHub,
  repository administrators, whether or not they are its required reviewers) can change what an
  approved write sends. They are as trusted as the people who can change the workflow itself. A generated
  secret has no outside source at all.
- **Drift.** A scheduled `deploy drift` runs `terraform plan -detailed-exitcode` and the playbook in
  `--check` mode, and fails loudly when the account or the box differs from git.
- **Testing the deploy code.** The deploy repository's own CI lints every pull request (`terraform
  validate`, tflint, trivy, ansible-lint) and, on each release tag, runs the sandbox end-to-end:
  apply, wait for health (`manage.py health --set readiness` over the channel), check the first admin
  signs in through the test IdP and that no secret is in state, user-data or the run's logs, run an
  update, destroy. It runs on AL2027 and AL2023.

Secret values cross the pipeline only in the apply job's memory: generated by Terraform or taken from
the CI system's secret store, written write-only, and never in state, the plan or the run's logs. Plan
jobs see placeholders only. TAP reads
them into memory ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-pipeline-1 | Thin Wrappers | Proposed | The GitHub Actions workflow and the Jenkinsfile each invoke only CLI subcommands; a test fails a wrapper step that runs `terraform`, `ansible-playbook` or `aws` directly. | |
| req-tap-aws-pipeline-2 | No Stored Key | Proposed | The reference pipeline holds no AWS access key, and its roles trust only the declared OIDC subject. | |
| req-tap-aws-pipeline-3 | Reviewed Plan Applied | Proposed | `apply` refuses a plan file other than the one the approved review produced, and any run refuses when its environment commit, deploy commit, rendered-inputs digest, record digest, image references or target installation differ from the approval record. | |
| req-tap-aws-pipeline-4 | Drift Fails Loud | Proposed | A manual change to a security group, or to a file the playbook owns, makes the next scheduled drift run fail, naming it. | |
| req-tap-aws-pipeline-6 | One Operation Queues | Proposed | Three state-changing runs started against one installation run one after another: each waits for the one before it, none is cancelled, and a queued run whose approved preconditions no longer match when it starts refuses, naming what changed. | `queue: max` |
| req-tap-aws-pipeline-7 | Pull-Request Plans Bounded | Proposed | A pull request from a fork gets no credentialed plan; a configuration using an `external` data source or a `local-exec` provisioner fails the policy check before the plan; and the plan role is refused `GetSecretValue`, state writes and every mutating call. | |
| req-tap-aws-pipeline-8 | Privilege Stated | Proposed | The spec and the deploy repository's README state that the apply role is a privileged host administrator once it holds a session, and the role's trust policy accepts only the protected environment's OIDC subject. | |
| req-tap-aws-pipeline-5 | Sandbox End To End | Proposed | Each deploy release tag runs the sandbox end-to-end on AL2027 and AL2023, and a release is not published without both passing. | X2 is the first run of the update half |

### Three Repositories
----
RID: `req-tap-aws-repos`

Status: `Proposed`

A deployment draws on three repositories with separate lifecycles (ruled 2026-12-03):

| Repository | Holds | Owned by | Changes when |
| --- | --- | --- | --- |
| **Deploy** (`tap-deploy-aws`) | The Terraform module, the playbook, the CLI, the reference workflows, its AI review configuration | TAP | A deploy release is tagged |
| **Environment** (one per deployment) | The root Terraform configuration and its backend, the tfvars naming the deploy release, `boot_record`, `image_registry`, `os`, `access` and the network, and the pipeline that runs the CLI | The customer | They change where or how the box runs, or bump a pin |
| **Boot record** | The customer's boot record and its validation CI | The customer | They add a plugin, change settings or rotate a pointer |

A change to the boot record reaches a box only through a pull request in the environment repository
that bumps `boot_record` to the new commit and digest. The record repository's CI opens it on each
tagged release, and merging it runs the update. Nothing follows a branch: the environment
repository's history is the deployment's history.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-repos-1 | Bump Opens A Pull Request | Proposed | Tagging a release in the boot-record repository opens a pull request in the environment repository changing only `boot_record`'s commit and digest, and its plan shows that change alone. | |
| req-tap-aws-repos-2 | Nothing Follows A Branch | Proposed | Every pin in the environment repository (deploy release, boot record, images) is a commit, a digest or a release version; a branch or tag in any of them is refused by the CLI. | |

### Images From A Declared Registry
----
RID: `req-tap-aws-registry`

Status: `Proposed`

`image_registry` is a required variable with no default: GHCR, or the customer's own registry (ECR,
Harbor, Artifactory and the like). Images are always named by digest, and mirroring with `crane` or
`skopeo` keeps digests identical, so one release runs from either registry. Credentials: none for a
public GHCR image; ECR through the instance profile; any other private registry through a Secrets
Manager name declared beside the registry, resolved on the host and never written to disk. **Phase 1
does not log in to a registry yet**, so it refuses a declared credential
([`req-tap-aws-registry-4`](#images-from-a-declared-registry)); the private non-ECR road and
`req-tap-aws-registry-3` arrive with that login. A box that
cannot reach a public registry uses the customer's mirror; there is no image-bundle road (ruled
2026-12-03).

The registry must keep every digest that a running release, or a recovery point's recorded release,
names, because replacement and restore tests pull them again
([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap), [`req-tap-aws-restore-test`](#restores-are-tested-on-a-schedule) (deferred, Issue# 1525 - tap)).
The usage instructions state that as the customer's obligation for a private registry.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-registry-1 | Registry Required | Proposed | A declaration without `image_registry` is refused, naming the field. | |
| req-tap-aws-registry-2 | Same Digests Anywhere | Proposed | A release pulled from GHCR and from a mirror runs the same digests, and a digest that differs from the release manifest's is refused after the pull. | |
| req-tap-aws-registry-3 | No Credential On Disk | Proposed | With a private non-ECR registry, no file on the host holds the registry credential after a pull. | After registry login exists; phase 1 refuses the credential (`-4`) |
| req-tap-aws-registry-4 | Credential Refused Until Login Exists | Proposed | Phase 1: a declaration naming `image_registry.credential` is refused, naming the field, because no role logs in to a registry yet; a declared credential is never silently ignored. | Code review of tap-deploy-aws PR 2, 2026-12-07 |

### The Image Is The Only TAP Artifact
----
RID: `req-tap-aws-image-only`

Status: `Backlog`

**Later hardened phase, not phase 1 (aws-box Q96b, 2026-12-04).** Phase 1 is a staging box whose TAP
code is a git checkout bind-mounted into the app image ([Phase 1 Is Staging](#phase-1-is-staging),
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
to loopback on the host's own namespace is [open decision D11](#open-decisions), to be settled by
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

The record lives in its own git repository ([`req-tap-aws-repos`](#three-repositories)), and the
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
([`req-tap-aws-network`](#ingress-and-egress)).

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
Pod Identity use. The credentials are for the app secrets role ([`req-tap-aws-iam`](#narrow-roles)),
which may only call `secretsmanager:GetSecretValue` on the declared prefix. `imds.containers` stays
`denied` ([`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared)), so no container holds the instance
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

Phase 1 runs a **staging** runtime ([Phase 1 Is Staging](#phase-1-is-staging), aws-box Q96d,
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
contract row ([`req-tap-aws-contract`](#the-deployment-contract)), not a check for this deployment. The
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

Compose is not packaged in the AL2023 repositories (see Development), so the playbook installs one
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
([`req-tap-aws-pipeline`](#driven-by-a-pipeline)). A person on the box who edits the kept boot record
has changed nothing the box will run, because its digest is re-checked at every start
([`req-tap-aws-boot-record-2`](#booting-a-customer-record)); an edit to the kept declaration, a file the
playbook owns, is reported by the next drift run ([`req-tap-aws-pipeline-4`](#driven-by-a-pipeline)).
TAP still runs only inside containers. The
production-grade parts listed in [Phase 1 Is Staging](#phase-1-is-staging) are not relaxed for a person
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

### The Box Declaration
----
RID: `req-tap-aws-declaration`

Status: `Proposed`

Every operational choice for a box is a field in one JSON document, the **box declaration**. It has a
JSON Schema authored with it, and it is validated twice: by the CLI before `plan`, and by the box at
every start and before every operation that changes state (AGENTS.md: a new on-disk structured format
ships its schema, and its loader fails loud).

The declaration's source is the environment repository: its tfvars are the declaration's fields, and
the CLI renders them to the JSON document that the playbook hands to the box. The box runs the **last
applied** declaration: a copy that it keeps on the data volume, written, in the supported workflow,
only by first boot and by a pipeline run that applies a change. At every start the box runs that copy and never reaches back to
git, so a reboot never picks up a change merged to the environment repository but not yet applied (a
changed `hostname`, say, which would orphan every passkey). On a phase 1 staging box that is the limit
of it: the everyday role holds host root, so nothing on the box stops that role editing the applied copy
itself, and a start would run an edited copy that still passes the start's validation. Staging detects such an edit (the next drift run fails,
naming it, [`req-tap-aws-staging-5`](#working-on-the-staging-box)) rather than preventing it; the
hardened phase is where the copy becomes something the box's own operators cannot change. A box with no applied copy is **undeclared**: it starts no TAP
container and waits ([`req-tap-aws-shape-4`](#one-box-one-installation)).

The declaration holds choices, never secret values. It names where each secret lives. Its schema
requires every field in the first table, and none has a default:

| Field | What it decides | Requirement |
| --- | --- | --- |
| `release` | The release manifest digest the box runs | [`req-tap-aws-release`](#one-release-one-manifest) |
| `os` | The Amazon Linux release (AL2027 or AL2023) and its locked release version | [`req-tap-aws-shape`](#one-box-one-installation) |
| `image_registry` | Where images are pulled from, and the Secrets Manager name of its credential if it needs one | [`req-tap-aws-registry`](#images-from-a-declared-registry) |
| `boot_record` | The boot record's repository, path, commit and sha256, and its token's Secrets Manager name if private | [`req-tap-aws-boot-record`](#booting-a-customer-record) |
| `secrets` | The Secrets Manager prefix every `secret_id` must sit under | [`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only) |
| `access` | The access channels and each one's settings | [`req-tap-aws-access`](#declared-access-channels) |
| `hostname` | The hostname users reach, which also fixes the passkey relying-party ID | [`req-tap-aws-tls`](#tls-modes) |
| `tls` | The TLS mode and its parameters | [`req-tap-aws-tls`](#tls-modes) |
| `backup` | Dump cadence and local retention; snapshot cadence, retention, copies and Vault Lock mode | [`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots) |
| `kms` | `aws-managed` or `customer` (and the key's ARN when the customer supplies one); no default | [`req-tap-aws-kms`](#encryption-keys-are-declared) |
| `imds` | Whether containers may reach the instance metadata service | [`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared) |
| `fips` | Whether the host runs in FIPS mode | [`req-tap-aws-fips`](#fips-on-the-box) |
| `updates` | The host patch window, the reboot policy and live patching | [`req-tap-aws-os-update`](#updating-the-host) |
| `postgres` | `max_connections` and `max_locks_per_transaction`, the two server settings the box starts `tap-db` with | [`req-tap-aws-postgres`](#postgres-in-the-shipped-container) |
| `login_url` | Where TAP sends a visitor who is not signed in, and where logout lands | [`req-tap-aws-idp`](#identity-provider-at-first-boot) |
| `ingress` | Who may reach the HTTPS front door: `"internal"`, a non-empty list of IPv4 CIDRs, or `"any"` | [`req-tap-aws-network`](#ingress-and-egress) |

Fields that belong to deferred requirements are **not accepted** in the first pass: the schema refuses
them, naming the issue, rather than requiring them. They arrive with their feature:

| Field | Arrives with |
| --- | --- |
| `logs` | Structured logs leaving the box (Issue# 1521 - tap) |
| `restore_test` | Scheduled restore testing (Issue# 1525 - tap) |
| `egress` | Per-plugin declared egress and strict mode (Issue# 1528 - tap); until then egress is fixed at outbound TCP 443 |

The first admin is not a declaration field: it comes from the boot record's `auth` section
([`req-tap-aws-idp`](#identity-provider-at-first-boot)).

TAP's boot record (`boot/*.boot.json`, [`req-boot-profile`](spec-tap-boot-v0.md)) stays the one place
TAP's instance configuration lives. The declaration is about the box around TAP: it names the record
and does not repeat its contents. Plugin run settings stay in run configurations, never here
(AGENTS.md, plugin configuration rule).

A change to the declaration is a pull request to the environment repository. Its plan shows the
field-level difference against the running copy and which fields need a restart; once approved, the
pipeline applies it through the matching operation, which validates it again on the box, applies the
fields it can apply live, and records it as applied.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-declaration-1 | Schema Shipped | Proposed | The declaration's JSON Schema is in the deploy repository, and the module's variables map onto it field by field. | |
| req-tap-aws-declaration-2 | Missing Field Stops The Box | Proposed | Removing any required field makes the CLI refuse before `plan`, and a box handed such a document refuses before any container starts, naming the field. | One case per field |
| req-tap-aws-declaration-3 | No Secret Values | Proposed | Validation rejects a declaration containing a value the credential-pattern scanner flags. | The scanner `req-tap-backup-secrets-6` uses |
| req-tap-aws-declaration-4 | Fallback Is Loud | Retired | Retired 2026-12-03: the box never reads a parameter at start, so there is nothing to fall back from. | |
| req-tap-aws-declaration-5 | Difference Before Apply | Proposed | The plan for a declaration change prints the field-level difference, and which fields need a restart, before anything changes. | |
| req-tap-aws-declaration-7 | Deferred Fields Refused | Proposed | A declaration carrying `logs`, `restore_test` or `egress` is refused before `plan`, naming the issue the field arrives with. | |
| req-tap-aws-declaration-6 | Pending Not Adopted | Proposed | A change merged to the environment repository, followed by a reboot with no pipeline run, leaves the box running the last applied declaration. | |

### The Data Volume
----
RID: `req-tap-aws-data-volume`

Status: `Proposed`

The data volume is a separate EBS volume, encrypted with the installation's KMS key
([`req-tap-aws-kms`](#encryption-keys-are-declared)), mounted by filesystem label at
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
no default ([`req-tap-aws-sizing`](#sizing-and-vertical-scaling)), chosen from the installed plugins' declared
data needs. Core's mount gate (`req-tap-plugin-datadir-mount-gate`) accepts it as it accepts any
mounted root.

The engine's image store stays on the root volume. Images are replaceable from the release, and
keeping them off the data volume keeps its snapshots to the installation's own state.

The box refuses to start the stack when `/var/lib/tap` is not a mount of a volume other than the root
volume, so a missing attachment can never put a new, empty installation on the root disk. Whether it
also refuses when the volume's grid id differs from one the declaration names is
[open decision D17](#open-decisions).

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
7. **Obtain the TLS certificate** for the declared mode ([`req-tap-aws-tls`](#tls-modes)). The box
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
([`req-tap-aws-declaration`](#the-box-declaration)).

**A box with no identity provider (George, Q135 a, 2026-12-07; Backlog: no deployment needs it yet).**
A box may run with passkeys only: the boot record's `auth` section declares no provider and
`local_password_enabled: false`, and the declaration's `login_url` names TAP's passkey page
(`/auth/passkey/login/`). TAP closes self-registration on every install (`is_open_for_signup` is false),
so on such a box a person gets an account only from a one-time passkey invitation.

The first admin's road is then a declared choice, never inferred from the record: when this is built,
the declaration gains a required `first_admin`, with no default (it is not in the first-pass schema and
not in the field table above until then), which is `idp` (the first admin comes from the identity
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
([`req-tap-aws-network`](#ingress-and-egress)). The provider's boot self-test runs with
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
([`req-tap-aws-pipeline`](#driven-by-a-pipeline)). The set is:

| Operation | CLI | Does | Changes state |
| --- | --- | --- | --- |
| `TAP-Status` | `deploy status` | Declaration validity, running release, container states, `manage.py health --set readiness --json`, last backup | No |
| `TAP-Preflight` | `deploy preflight` | The boot record's collector and secret preflight | No |
| `TAP-Apply` | `deploy apply` | Apply a reviewed declaration change ([`req-tap-aws-declaration`](#the-box-declaration)) | Yes |
| `TAP-BackupNow` | `deploy backup` | [`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots) | Writes a dump and starts a snapshot |
| `TAP-Update` | `deploy update-tap` | [`req-tap-aws-app-update`](#updating-tap-on-the-box) | Yes |
| `TAP-UpdateDatabase` | `deploy update-db` | [`req-tap-aws-db-update`](#updating-the-database-container) | Yes |
| `TAP-UpdateHost` | `deploy update-host` | [`req-tap-aws-os-update`](#updating-the-host): patches in the window, or a move to a newer release version the release index lists | Yes |
| `TAP-GrowVolume` | `deploy grow-volume` | [`req-tap-aws-sizing`](#sizing-and-vertical-scaling): grow the data volume's filesystem after an EBS resize | Yes |
| `TAP-InstallCertificate` | `deploy install-certificate` | [`req-tap-aws-tls`](#tls-modes) | Yes |
| `TAP-Restart` | `deploy restart` | Restart the stack through its systemd unit | Yes |

Each operation's parameters are typed and pattern-checked by the CLI before a play runs; none accepts
a free-form command. The table is the complete first-pass set: a requirement that needs another
operation adds it here. `TAP-Replace` and `TAP-RestoreTest` arrive with instance replacement and
restore testing (Issue# 1526 - tap, Issue# 1525 - tap); until then the CLI refuses them, naming the
issue. State-changing operations run only behind the pipeline's approval gate.

This table bounds what the pipeline *asks* the box to do. It does not bound what the apply role *can* do
once it holds a session: that role is a privileged host administrator, and its protections are the ones
[`req-tap-aws-pipeline`](#driven-by-a-pipeline) names, around the session rather than inside it.

**What is recorded, honestly (ruled 2026-12-03; `ssm` revised 2026-12-07).** On the `ssm` channel,
Systems Manager records each Run Command invocation, its principal and the commands it ran; the play
writes its full output to a per-run log on the box (`/var/log/tap-deploy-update-<run>.log`), and the CLI
prints each task and the recap into the pipeline run's log. `AWS-RunShellScript` runs any shell, so the
apply role is a privileged host administrator on this channel exactly as on the others
([`req-tap-aws-pipeline`](#driven-by-a-pipeline)).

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
road: a passkey enrolled through it is bound to `localhost`, not to the declared hostname.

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

### Narrow Roles
----
RID: `req-tap-aws-iam`

Status: `Proposed`

The module and the environment's account set-up create these principals, each scoped by the box's
tags and its installation's resources:

| Principal | Holds | Never holds |
| --- | --- | --- |
| **Instance profile** | SSM core where the `ssm` channel is declared; write to its own log groups; `kms:GenerateDataKey`/`Decrypt` on the declared key where `kms: customer`; ECR pull on the release's repositories when `image_registry` is ECR, or `GetSecretValue` on the one registry-credential name otherwise; for the ACM mode, `acm:ExportCertificate` on its one certificate; for the Route 53 mode, change rights on its one record | `ec2:CreateSnapshot`, `ec2:DeleteSnapshot` or any backup API, IAM, `GetSecretValue` on anything else |
| **Pipeline plan role** | Read everything the module manages, for `plan` and `drift`; trusted only by the declared OIDC subject | Any write |
| **Pipeline apply role** | A privileged host administrator once it holds a session ([`req-tap-aws-pipeline`](#driven-by-a-pipeline)). Create and change the module's resources; on the `ssm` channel, `ssm:SendCommand` with `AWS-RunShellScript` and `ssm:GetCommandInvocation` on instances tagged with this installation (aws-box Q131); `ssm:GetCommandInvocation` is not scoped to an instance here: it reads command output only; trusted only by the declared OIDC subject on the protected environment | `GetSecretValue` on any secret, delete on recovery points, KMS key policy changes |
| **Break-glass role** | Start a session to the box over a declared channel, which carries `sudo`; assumed only through a separate, logged path the customer controls. On a phase 1 staging box it is also the role people use to work on the box ([`req-tap-aws-staging`](#working-on-the-staging-box)) | Anything else; outside staging it is not used for routine operation |
| **App secrets role** | `secretsmanager:GetSecretValue` on the declared prefix, and nothing else; assumed only by the host's container-credentials service, which the instance profile may `sts:AssumeRole` into ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)) | Every other AWS action, including any write |
| **Restore-test profile** | The scratch box's instance profile ([`req-tap-aws-restore-test`](#restores-are-tested-on-a-schedule) (deferred, Issue# 1525 - tap)): SSM core for the pipeline's channel, and image pulls from the declared registry | CloudWatch Logs write, any Secrets Manager secret, any snapshot or backup API |

Snapshot rights sit with AWS Backup's own service role, not the instance, so a compromised `web`
container (which reaches no instance credentials under `imds.containers: denied`, and only when
[`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared) is declared `allowed`)
cannot delete or replace the installation's backups, and Vault Lock stops the pipeline's roles deleting
them too ([`req-tap-aws-backup-retention`](#retention-and-copies)).

Nothing in this deployment asks for an AWS access key, and no TAP plugin on the box is configured with
a long-lived key when a role would do. A plugin that calls AWS keeps its credential in its own secret,
per the standing rule, and obtains AWS credentials by role.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-iam-1 | Instance Cannot Delete Backups | Proposed | The instance profile is denied `ec2:DeleteSnapshot`, `ec2:CreateSnapshot` and `backup:*`. | Policy simulator |
| req-tap-aws-iam-2 | Agent Reads No Secret | Retired | Retired 2026-12-03 with agent operation (`req-tap-aws-agent`); there is no agent role. | |
| req-tap-aws-iam-3 | Tag Scoped | Proposed | The pipeline apply role cannot start a session to, push a key to, send a command to (`ssm:SendCommand`), or attach a volume on an instance not tagged with its installation. | `SendCommand` added with the Run Command channel (AI review of tap PR 1819) |
| req-tap-aws-iam-4 | Shell Only By Break-Glass | Retired | Retired 2026-12-03: the pipeline's apply role now holds a session by design; `req-tap-aws-access-2` states the rule. | |
| req-tap-aws-iam-5 | Updates Only Through Runbooks | Retired | Retired 2026-12-03 with SSM Automation; updates run only behind the pipeline's gate (`req-tap-aws-pipeline-3`). | |
| req-tap-aws-iam-6 | Instance Cannot Write The Journal | Retired | Retired 2026-12-03 with the backup bucket; the journal's off-volume copy is on the root volume and in the pipeline run (`req-tap-aws-app-update`). | |
| req-tap-aws-iam-7 | Pipeline Roles Federated | Proposed | The plan and apply roles trust only the declared OIDC subject, and the apply role only from the protected environment; the plan role is denied every write. | Policy simulator |

### IMDSv2 Only, Hop Limit Declared
----
RID: `req-tap-aws-imds`

Status: `Proposed`

The module launches the instance with `http_tokens = required`, so it requires session tokens. A hop
limit of 2 lets a process inside a bridge-networked container reach the metadata service and act as the
instance profile.

Whether TAP's containers may do that is a declared choice, `imds.containers`, and the module sets
the instance's hop limit from it:

- `denied`: hop limit 1. Only host processes (the SSM or Teleport agent, the CloudWatch agent, the
  container engine's `awslogs` driver, the host tools) hold the instance's credentials. TAP inside `web` reads its
  secrets with the scoped app secrets role from the container-credentials service
  ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only)), and a plugin that needs other
  AWS credentials cannot get them from the instance.
- `allowed`: hop limit 2. Processes in `web` act as the instance profile. Only an AWS collector
  plugin that needs ambient instance identity to assume its own role needs this. `aws-secrets-source`
  does not: the SDK's standard credential chain picks up the container-credentials endpoint
  (`AWS_CONTAINER_CREDENTIALS_FULL_URI`) under `denied`
  ([`req-tap-plugin-depres-bootstrap`](spec-tap-plugin-dependency-resolution.md)).

The trade-off is real either way, so neither is a default; [open decision D3](#open-decisions) records
the recommendation.

**Host networking defeats `denied`.** The hop limit stops a request that crosses the bridge's extra
hop. A container on host networking makes no such hop, so it reaches the metadata service exactly as a
host process does, whatever the hop limit. So a box declared `imds.containers: denied` puts no
container on host networking, and the declaration check refuses the combination, whatever
[open decision D11](#open-decisions) settles.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-imds-1 | Tokens Required | Proposed | An IMDSv1 request from the host or from `web` gets no credentials. | |
| req-tap-aws-imds-2 | Denied Means Denied | Proposed | With `imds.containers: denied`, a token request from inside `web` fails. | |
| req-tap-aws-imds-3 | Matches The Declaration | Proposed | `TAP-Status` reports the instance's actual hop limit and fails when it differs from the declaration. | |
| req-tap-aws-imds-4 | Denied Refuses Host Networking | Proposed | A box declared `imds.containers: denied` whose runtime definition puts any container on host networking refuses to start, naming the container; on a running box, a token request from every container fails. | |

### Encryption Keys Are Declared
----
RID: `req-tap-aws-kms`

Status: `Proposed`

Which KMS key encrypts the box's data is a declared choice, `kms: aws-managed | customer`, with no
default. The declared key encrypts the data volume, the root volume, every snapshot of either, the
AWS Backup vault, the session logs and the box's own Secrets Manager entries.

- `aws-managed`: each service's AWS-managed key (`aws/ebs`, `aws/secretsmanager`, AWS Backup's
  default vault key, and so on). Acceptable, and recommended for the first pass: nothing to create,
  rotate or write a policy for. Its limit is that EBS snapshots under an AWS-managed key cannot be
  shared or copied to another account ([`req-tap-aws-backup-retention`](#retention-and-copies)).
- `customer`: one customer-managed key per installation, created by the module or named by ARN,
  with the narrow key policy below. Cross-account snapshot copies need it.

That limit is validated, not just documented: the CLI refuses, before `plan`, a declaration that pairs
`kms: aws-managed` with a cross-account snapshot copy in `backup`, naming the remedy (declare
`kms: customer`, or drop the cross-account copy).

The stock image's own snapshot is AWS's and holds nothing of the customer's; the module encrypts the
root volume at launch with the declared key.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-kms-1 | Everything Keyed | Proposed | After apply, every EBS volume, snapshot, secret and vault the module made reports the declared key: an AWS-managed key for `aws-managed`, the installation's key for `customer`; a declaration without `kms` is refused. | AWS Config rule or a CI check |
| req-tap-aws-kms-3 | Unsharable Key Refused Early | Proposed | A declaration with `kms: aws-managed` and a cross-account snapshot copy is refused by the CLI before `plan`, and the refusal names `kms: customer` as the remedy. | |
| req-tap-aws-kms-2 | Key Policy Narrow | Proposed | With `kms: customer`, the key policy lets the instance profile use the key only through EBS, SSM and Secrets Manager, by `kms:ViaService`. | |

### Ingress And Egress
----
RID: `req-tap-aws-network`

Status: `Proposed`

**Ingress.** The module creates the box's own security group. It allows TCP 443 only, and only from
the ALB's security group ([`req-tap-aws-tls-8`](#tls-modes)) in the first pass's `terraform-alb`
mode. A later TLS mode that has users reach the box directly opens 443 to declared CIDRs or prefix
lists instead, and TCP 22 is opened only from the `ssh` channel's declared source CIDRs when that
channel is declared ([`req-tap-aws-access`](#declared-access-channels)). Nothing else. The box sits in
a private subnet with no public address.

**Front-door exposure is declared (George, aws-box Q138b and Q140, 2026-12-07).** The declaration's
`ingress` is required and has no default, so a box is never exposed by omission. It governs the
module-created ALB of the `terraform-alb` terminator, the only terminator the first pass accepts; a later
TLS mode that has users reach the box directly brings its own ingress rule. It is one of three things:

| `ingress` | The front door |
| --- | --- |
| `"internal"` | An internal-scheme ALB, reached from inside the VPC (`network.alb_client_cidrs`) or through an SSM port forward |
| A non-empty list of IPv4 CIDRs | An internet-facing ALB in public subnets that admits only those ranges on 443 |
| `"any"` | An internet-facing ALB open to every address |

**Upgrading an existing declaration.** `ingress` is required from the deploy release that introduces it, and
the release before it refuses an unknown field, so the field and the new deploy commit move together in one
environment change: add `"ingress": "internal"` in the same commit that moves the deploy pin. `"internal"`
reproduces the earlier behaviour exactly (no change to the ALB, its security group or DNS); choose another
value deliberately afterwards.

A single open-to-all range is always the word `"any"`, never a `/0` in a list, so writing it is deliberate
and searchable. That is a syntactic marker, not a coverage bound: a list can still cover every address (for
example `0.0.0.0/1` plus `128.0.0.0/1`), and no lower bound on prefix length is imposed (George, Q142), so a
review of exposure reads the list, not only a search for `"any"`. A list entry must be canonical (no host bits
set). On a public ALB
the declared ranges are the only ones admitted: the in-VPC client ranges no longer apply, because a public
ALB's name resolves to public addresses even inside the VPC, so in-VPC traffic arrives from the NAT's public
address. Either way the box itself stays in a private subnet with no public address, and `ingress` never opens 22:
TCP 22 is reachable only from the `ssh` channel's declared sources when that channel is declared
([`req-tap-aws-access-1`](#declared-access-channels)). Switching an existing box between internal and public replaces its ALB (AWS cannot change a scheme in
place): a short outage and a new ALB DNS name for the public record.

**Egress.** Outbound is TCP 443 only, to any destination: git, the image registries, the identity
provider, SSM, Secrets Manager, KMS and the Amazon Linux repositories all use HTTPS. DNS and time go
through the VPC's own resolver and Amazon Time Sync, which a security group does not need to open.
Anything that needs another port is refused, and so surfaces now, ahead of per-plugin egress
(Issue# 1528 - tap). Ruled 2026-12-03.

The first pass does not restrict egress by plugin. Plugins do not yet declare their outbound
destinations, so no allow-list is derived from the boot record; per-plugin declared egress and the
strict-egress mode (VPC endpoints only, no NAT) are deferred to Issue# 1528 - tap. That work consumes
[`req-tap-plugin-manifest-capability-declaration`](../tap_plugins/specs/spec-tap-plugin-manifest-v0.md#capability-declaration-binaries-and-network)
(Backlog, tap#859). The box's own outbound needs, which any egress rule must allow, are: the SSM,
EC2 messages and SSM messages endpoints (for the `ssm` channel), STS, KMS and
Secrets Manager, the Amazon Linux package repositories, the declared image registry, the deploy
repository's git host, the identity provider ([`req-tap-aws-idp`](#identity-provider-at-first-boot)),
and the boot record's sources: its git host and the git hosts and package index its plugins install
from ([`req-tap-aws-boot-record`](#booting-a-customer-record)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-network-1 | One Port In | Proposed | A port scan from outside the box's security group finds nothing open, and from the ALB's security group finds only 443; 22 opens only with the `ssh` channel declared, from its declared sources. | |
| req-tap-aws-network-4 | Outbound 443 Only | Proposed | The box's security group allows outbound TCP 443 only, and a connection from the box to another port (for example outbound 22 or 25) fails, while HTTPS to the image registry and the identity provider succeeds. | |
| req-tap-aws-network-5 | Exposure Declared | Proposed | A declaration without `ingress`, with an empty list, with a `/0` in any spelling inside a list, with a non-canonical CIDR, or with any value other than `"internal"`, `"any"` or a CIDR list is refused, naming the field. | Q138b |
| req-tap-aws-network-6 | Only The Declared Ranges | Proposed | On a box whose `ingress` is a CIDR list, the ALB is internet-facing and its security group admits 443 from exactly those ranges and nothing else; a request from an address outside them gets no answer. | Observed on x1 2026-12-07: the ALB security group's rules read back as exactly one ingress (TCP 443 from 99.123.5.224/32) and one egress (443 to the box's group); 99.123.5.224 answered and the NAT's 3.32.92.86 got no answer |
| req-tap-aws-network-7 | Public Needs Public Subnets | Proposed | A plan that makes the ALB internet-facing on a subnet with no default route to an internet gateway is refused before anything is created. | |
| req-tap-aws-network-8 | Exposure Switch Does Not Deadlock | Proposed | Switching an existing box between internal and public completes in one apply: the ALB's security group is created before the old one is destroyed. | x1's first switch stalled on the box rule that referenced the old group (2026-12-07) |
| req-tap-aws-network-2 | Egress Disclosed | Backlog | Deferred 2026-12-03 with per-plugin declared egress; see Issue# 1528 - tap. | |
| req-tap-aws-network-3 | Strict Works | Backlog | Deferred 2026-12-03 with the strict-egress mode; see Issue# 1528 - tap. | |

### TLS Modes
----
RID: `req-tap-aws-tls`

Status: `Proposed`

The box serves TAP only over HTTPS on the declared `hostname`. Passkeys need a secure context, and the
serving spec already takes TLS as given at the deployment boundary
([`req-tap-serving-proxy`](spec-tap-serving.md#deployment-behind-a-proxy)). How the box gets its
certificate is the declared `tls.mode`. There is no default (ruled 2026-12-01), and no self-signed
fallback that would teach users to click through a warning.

| Mode | How the certificate arrives | Renewal | Needs | Fits |
| --- | --- | --- | --- | --- |
| `acme-http-01` | An ACME client on the box answers the HTTP-01 challenge on port 80 | On the box, on a declared schedule | Public DNS pointing at the box; port 80 reachable from the CA | Public boxes with a public address |
| `acme-dns-01-route53` | The ACME client writes the DNS-01 TXT record in the customer's Route 53 zone, through the instance profile scoped to that record | As above | A Route 53 public hosted zone for the name; outbound to the CA; no inbound port 80 | Private boxes with a public name; GovCloud, where Route 53 offers public hosted zones |
| `customer-supplied` | The customer puts a certificate and key in AWS Secrets Manager under a declared name; `TAP-InstallCertificate` installs it | The customer's, by updating the secret and running the operation | Nothing from the box | Enterprise PKI, wildcard certificates, any CA |
| `acm-exportable` | An ACM public certificate requested as exportable; `TAP-InstallCertificate` calls `ExportCertificate` with a passphrase it generates and discards, and installs the result | ACM renews ahead of expiry; an EventBridge rule on the renewal event raises an alarm, and the pipeline runs `TAP-InstallCertificate` | The certificate's ARN; `acm:ExportCertificate` on it | Customers who want ACM to own validation and renewal |
| `private-ca` | A private certificate issued through ACM by AWS Private CA, exported the same way | As `acm-exportable` | A Private CA the customer runs | No public DNS at all; internal-only names; GovCloud enclaves |
| `external-terminator` | A load balancer in front of the box terminates TLS and forwards to it over a declared backend hop: an ALB the Terraform module creates with an ACM certificate (`tls.terminator: terraform-alb`), internal or internet-facing as `ingress` declares, or the customer's own (`customer`) | ACM's, on the ALB, for `terraform-alb`; the customer's otherwise | The terminator's security group, which becomes the only allowed ingress and the only trusted proxy; a declared `tls.terminator` and `tls.backend` | The recommended way in for internal boxes (`terraform-alb`), and customers who already front everything with their own load balancer |

The brief that commissioned this spec assumed ACM certificates cannot reach an instance without an
ALB, NLB or CloudFront. That was true until 2025-06-17. ACM now issues **exportable** public
certificates: the export flag is set at request time, `ExportCertificate` returns the certificate,
chain and a passphrase-encrypted PKCS#8 key, and the feature is offered in GovCloud (US). Exported
certificates are not renewed onto the instance: ACM renews, and the box must export again. ACM for
Nitro Enclaves remains the other road to an ACM key on an instance, but it rewrites a host nginx or
Apache configuration and does not fit a terminator that runs in a container. Sources are in
Development.

**The recommended way in: an internal ALB (ruled 2026-12-02; `ingress` may make it public, 2026-12-07).** For a box on an internal VPC, the
Terraform module creates an ALB in two of the customer's subnets, internal-scheme unless `ingress` declares
the front door public (then internet-facing, in public subnets), with an HTTPS listener
holding an ACM certificate: a public certificate validated by one DNS record under a domain the
customer controls, or one issued by the customer's AWS Private CA. Nothing is exported and nothing is
installed on the box; ACM renews the certificate on the ALB. The hostname's alias to the ALB lives in a
Route 53 private hosted zone attached to the VPC, so it resolves only inside it. **When `ingress` makes the
ALB internet-facing** (2026-12-07), clients outside the VPC also need a public record for the hostname: the
operator's CNAME to the module's `alb_dns_name` output, in whatever public DNS holds the domain, which the
operator updates if the ALB is ever replaced (as an exposure switch does). Module-managed public DNS is a
separate change with its own requirements (tap-deploy-aws PR 5). The private zone stays for in-VPC
resolution. The listener uses an
ALB FIPS security policy when `fips` is declared, which terminates TLS in AWS-LC, AWS's FIPS 140-3
validated module, in commercial regions and GovCloud. This is the industry's standard shape:
GitLab's AWS guide, Atlassian's Data Center deployment and Mattermost's reference architecture all
terminate at an ALB with an ACM certificate, and GitLab's chart notes that ACM certificates cannot be
exported, so on AWS the load balancer holds them. A public certificate is logged in Certificate
Transparency, so its name is public; a buyer for whom that is unacceptable uses Private CA. The
on-box modes above remain for a box with no ALB.

**The backend hop in `external-terminator`.** The customer's terminator still has to reach the box,
and that hop carries sessions, passkey ceremonies and the forwarded headers TAP trusts. Its protection
is declared, `tls.backend`, with no default:

- `tls`: the box's edge serves HTTPS on the backend port with a certificate from one of the other
  modes, and the terminator re-encrypts to it.
- `tls-self-issued`: `tap-nginx` serves HTTPS on the backend port with a key and certificate it mints
  for itself, re-minted at every start into `tls/`, and the terminator re-encrypts to it. No PKI, no
  renewal, nothing for anyone to trust: an ALB does not validate the certificates of its HTTPS
  targets, so it accepts this one. No browser ever sees it, so it is not the self-signed fallback the
  TLS rule forbids. It is accepted only with `tls.terminator: terraform-alb`; a customer terminator
  that validates its targets needs `tls`. This is the recommendation for `terraform-alb`
  (Keycloak's "re-encrypt" shape; the plain-HTTP shape below is its "edge").
- `plaintext-in-vpc`: the hop is plain HTTP. It is accepted only when ingress is limited to the
  terminator's security group (not an address range), and the usage instructions and the boundary
  package state that the hop's confidentiality and integrity rest on the VPC
  ([`req-tap-aws-boundary`](#authorization-boundary-documentation) (deferred, Issue# 1527 - tap)).

**The ALB's health check.** An ALB target health check needs an unauthenticated path that returns
200. `tap-nginx` answers a fixed path itself, from its own configuration, and never forwards it to
TAP, so TAP gains no unauthenticated route ([`req-tap-health-exposure`](spec-tap-health-v0.md#tiered-exposure-and-projections)).
It says only that `tap-nginx` is up. TAP's own health is read with `manage.py health` over the declared
channel by the pipeline and the X1 check, and later by the host probes
([`req-tap-aws-health-metrics`](#health-metrics-and-alarms) (deferred, Issue# 1524 - tap)). With one target,
an ALB whose target is unhealthy fails open and routes to it anyway, so nothing more is needed. `/healthz`
stays parked for the single box (ruled 2026-12-03); whether it returns is decided with the RDS / multi-box
option (Issue# 1516 - tap), and then only as the scorecard projection, reachable only from the ALB's
security group.

**No public DNS.** A box with no public name uses `terraform-alb` with a public name in a private
zone or a Private CA certificate, `private-ca`, `customer-supplied`, or
`acme-dns-01-route53` with a public zone that holds only the TXT record. A box reachable only through
port forwarding is a diagnostic road, not a TLS mode ([`req-tap-aws-access`](#declared-access-channels)).

**ACME is an outbound dependency.** The ACME modes need the CA's directory reachable, which strict
egress must then allow by name. Let's Encrypt's certificate lifetimes are shrinking (the default
profile moves to 64 days on 2027-02-10 and 45 days on 2028-02-16), so renewal must be automatic and
watched ([`req-tap-aws-tls-renewal`](#renewal-is-watched) (deferred, Issue# 1522 - tap)), never a calendar task. The ACME client is a
shell client inside the edge image (ruled 2026-12-02, D2). It uses the image's own `openssl` for every
key, signature and TLS connection, so it adds no crypto provider. The specific client is named in the
build PR, and as a new dependency it needs approval by name there.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-tls-1 | Mode Required | Proposed | A declaration without `tls.mode`, or with a mode whose parameters are incomplete, is refused, naming what is missing. | |
| req-tap-aws-tls-2 | No Plain HTTP Service | Proposed | TAP is not reachable over plain HTTP, except on the backend port of an `external-terminator` box declared `plaintext-in-vpc`; port 80, when open, answers only ACME challenges and redirects. | |
| req-tap-aws-tls-7 | Backend Hop Declared | Proposed | An `external-terminator` declaration without `tls.terminator` or `tls.backend` is refused; with `plaintext-in-vpc`, the backend port's ingress names only the terminator's security group, and an address-range rule is refused. | |
| req-tap-aws-tls-8 | Self-Issued Only Behind The ALB | Proposed | `tls.backend: tls-self-issued` is refused unless `tls.terminator` is `terraform-alb`; with it, the box's 443 accepts connections only from the ALB's security group, and the backend certificate changes at every `tap-nginx` start. | |
| req-tap-aws-tls-9 | Health Path Stays In nginx | Proposed | The ALB's health-check path is answered by `tap-nginx` with 200 while it runs, reaches no TAP process, and returns nothing about TAP. | Keeps `req-tap-health-exposure-4` intact |
| req-tap-aws-tls-10 | Terraform ALB End To End | Proposed | A box applied by the module with `terraform-alb` serves the declared hostname through the internal ALB with its ACM certificate, and a passkey enrols on it: with a public ACM certificate, a stock browser trusts it with no root installed; with a Private CA certificate, a browser with that CA's root installed trusts it. | One case per certificate source; the public case is the X1 target of the build |
| req-tap-aws-tls-3 | Each Mode End To End | Proposed | For each mode, a box launched in CI serves a certificate for the declared hostname that a stock client trusts (the private CA's root installed for `private-ca`). | One case per mode; `acme-*` against a staging CA |
| req-tap-aws-tls-4 | Export Passphrase Ephemeral | Proposed | In the ACM modes, the export passphrase is generated per export and is not present on disk or in any log after the key is installed. | |
| req-tap-aws-tls-5 | Key Not Readable By TAP | Proposed | The TLS private key is readable by the terminator only; the `web` container has no mount that contains it. | |
| req-tap-aws-tls-6 | Trusted Proxy Derived | Proposed | `TAP_SECURE_PROXY_SSL_HEADER`, `CSRF_TRUSTED_ORIGINS`, `ALLOWED_HOSTS` and `TAP_PASSKEY_ORIGIN` are derived from the declaration's `hostname` and mode, and gunicorn trusts forwarded headers only from the terminator. | The one-source-of-truth fix tap#503 asks for |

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
and the result recorded in Development, so the slow-body question is settled by measurement.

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
uploading it optional, and EBS snapshots documented as the alternative (see Development).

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
(see the failure model). The data volume's snapshot carries Postgres's data directory, the file store, the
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
timer, so the dump and the snapshot run in one known order. See Conflicts.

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

### Retention And Copies
----
RID: `req-tap-aws-backup-retention`

Status: `Proposed`

Retention is the customer's decision and is declared for the local dumps (a count) and for the
recovery points (a period); the module has no default for either, and the usage instructions explain
the trade (cost against how far back a restore can reach). Because each dump rides inside the
snapshots, copies and locks apply to the recovery points, and the dumps follow. The declaration also
names:

- **Cross-region copy**: a destination region for the recovery points. In GovCloud, AWS Backup copies
  only between `us-gov-east-1` and `us-gov-west-1`.
- **Cross-account copy**: a destination account and vault, which AWS Backup requires to be in the
  same AWS Organization and a non-default vault, with a customer-managed key.
- **Vault Lock mode**: governance or compliance. Compliance mode is irreversible after its grace
  period, even by AWS, so the module asks for it explicitly and the usage instructions say so. A
  logically air-gapped vault is an option in commercial regions only.

Retention, copy schedule and lock mode change only through a reviewed apply, and shortening a retention
is shown as a destructive change in the plan before it applies.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-backup-retention-1 | No Default Retention | Proposed | The module cannot be applied without a dump count and a recovery-point retention. | |
| req-tap-aws-backup-retention-2 | Copies Land | Proposed | With copies declared, a recovery point appears in the destination region and account within the declared window. | |
| req-tap-aws-backup-retention-3 | Lock Holds | Proposed | With compliance mode declared, deleting a locked recovery point fails for every role the module and account set-up create. | |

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

### One Release, One Manifest
----
RID: `req-tap-aws-release`

Status: `Proposed`

TAP core and each plugin keep their own versions and release cadences: core through release-please,
each plugin from its own repository, pinned in the boot record by tag and 40-hex commit
([`req-boot-install-section`](spec-tap-boot-v0.md)). A **product release** joins them into one set of
artifacts:

- one app image digest per architecture: `tap-web@digest`. Plugins are not in it: they arrive at boot
  from the customer's record ([`req-tap-aws-boot-record`](#booting-a-customer-record)), and
  `aws-secrets-source` is installed by the playbook at a pinned version
  ([`req-tap-aws-secrets`](#secrets-from-secrets-manager-in-memory-only));
- the `tap-db` digest the release was tested with, and the range of `tap-db` images it supports: one
  Postgres major and an oldest `tap-db` release, because `db` is updated on its own
  ([`req-tap-aws-db-update`](#updating-the-database-container));
- the `tap-nginx` image digest ([`req-tap-aws-tls-edge`](#the-tls-edge-tap-nginx));
- the deploy release (a commit of the deploy repository) tested with it, and the host components
  that release pins: the Compose plugin, `aws-secrets-source` and the Amazon Linux release versions.

**What identifies a running box.** A box's **release identity** is four
things together: the image digests, the boot record's digest, the deploy-code commit and the environment
commit. A core bump changes the first; a plugin bump changes the record, and so the second; a playbook
fix changes the third; a declaration change changes the fourth. Update compatibility (required stops,
the supported `tap-db` range) and rollback are both stated against the release identity, and the update
journal records it before and after every play. `tap-db` is the exception by
design: it publishes its own releases with their own attested manifests (same signer rule), so a
Postgres minor release or a base-image fix reaches a box without a TAP release, and a TAP release
does not restart the database.

Each product release publishes a **release manifest**, a JSON document with its own schema:

- the product version and the core version;
- each image digest per architecture;
- the Postgres major version `tap-db` runs ([`req-tap-aws-pg-major`](#postgres-major-upgrades));
- whether the release carries schema migrations, and the oldest release it may be upgraded from
  (a required stop, so a box cannot skip a release whose migrations a later one assumes);
- each plugin's declared outbound destinations, once plugins declare them (Issue# 1528 - tap);
- links to the image SBOMs, the host SBOM and the crypto inventory.

A **release index** in the deploy repository lists each manifest digest with the Amazon Linux release
versions it was tested on.

The manifest is attested by one named release workflow from a protected ref, exactly as images are
([`req-tap-bake-attest`](spec-tap-baked-instance.md#attested-artifacts)), and is accepted only with
that signer. The declaration's `release` field names the manifest by digest, which is the reviewed pin
that lets a box run it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-release-1 | Manifest Complete | Proposed | A release manifest lists every image the box runs by digest, and the release build fails if any image the playbook pulls is missing from it. Plugin versions are the boot record's, not the manifest's. | |
| req-tap-aws-release-2 | Signer Enforced | Proposed | A manifest attested by any workflow other than the named release workflow, or from an unprotected ref, is refused by the box's verification. | |
| req-tap-aws-release-3 | Required Stops | Proposed | An update from a release older than the target's oldest upgrade-from release is refused before any state changes, naming the stop to take first. | |
| req-tap-aws-release-4 | One Release Identity | Proposed | The update journal records the release identity (image digests, record digest, deploy commit, environment commit) before and after every play, and a rollback restores all four to their recorded values. | Retitled 2026-12-03: plugins are no longer baked into the image |
| req-tap-aws-release-5 | Supported Database Range | Proposed | Every release manifest names the Postgres major and the oldest `tap-db` release it supports, and the release build fails if the `tap-db` it was tested with is outside that range. | |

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
update road ([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap)). Ruled 2026-12-01.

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
([`req-tap-aws-registry`](#images-from-a-declared-registry)); a box that cannot reach a public registry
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
  [open decision D9](#open-decisions).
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
([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap)). AL2023's standard support ends 2027-06-30 and
its maintenance support 2029-06-30; AL2027 is in preview (since 2026-09-03), and this deployment leads
with it while AL2023 stays in the end-to-end matrix (ruled 2026-12-03).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-os-update-1 | Release Version Recorded | Proposed | `TAP-Status` reports the box's Amazon Linux release and release version and whether the release index lists it as tested. | |
| req-tap-aws-os-update-2 | Patches In The Window | Proposed | The host-update play installs nothing outside the declared maintenance window. | |
| req-tap-aws-os-update-3 | Reboot Returns Service | Proposed | After a patch run that reboots, readiness passes again within the declared time, with no operator action. | |
| req-tap-aws-os-update-4 | Untested Version Refused | Proposed | `TAP-UpdateHost` refuses a release version the release index does not list. | |

### Replacing The Instance
----
RID: `req-tap-aws-replacement`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1526 - tap. A new instance takes over the same data volume and the same running release, for recovery, resizing and OS succession, with Terraform `current` and `previous` slots, attachments as their own resources, restored volumes imported, and a check that the plan after a replace, a failed replace or a rollback proposes no destruction. `req-tap-aws-provision-4` (user-data changes are inert) stays in force in the first pass.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-replacement-1 | Same Installation | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1526 - tap. | |
| req-tap-aws-replacement-2 | Running Release Kept | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1526 - tap. | |
| req-tap-aws-replacement-3 | Same Address | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1526 - tap. | |
| req-tap-aws-replacement-4 | Old Box Kept | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1526 - tap. | |
| req-tap-aws-replacement-5 | No Destructive Correction | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1526 - tap. | |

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
needs a forward-major exception for this act rather than a `--force`. See Conflicts.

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

### Sizing And Vertical Scaling
----
RID: `req-tap-aws-sizing`

Status: `Proposed`

The deploy repository publishes a small set of **presets**, each an instance type, the root, data and
plugin data volume sizes, and gp3 performance, and each with a stated, measured capacity: the record's full boot time, collection
throughput for a stated workload, and page latency under a stated number of concurrent users. No
preset is published from estimates; each is measured on the release it ships with, the way
[`req-tap-bake-launch-budget`](spec-tap-baked-instance.md#the-launch-is-timed) times a launch. Which
instance families and how many presets is [open decision D13](#open-decisions).

Every size is a required launch setting with no default: the instance type, the root volume, the data
volume and the plugin data volume ([`req-tap-aws-data-volume-4`](#the-data-volume)). A preset fills
them in; a declaration without a preset states each one.

The box scales **vertically** only:

- **Compute**: stop the box, change the instance type, start it. Postgres's two settings are
  declared, not derived ([`req-tap-aws-postgres`](#postgres-in-the-shipped-container)), so a resize that
  needs more connections or locks changes the declaration with it; the gunicorn worker count is a declared value
  (`TAP_WEB_WORKERS`, `tap/serving.py`) because it is an input to the connection budget.
- **Storage**: grow the data volume or the plugin data volume online (EBS elastic volumes) and grow its
  filesystem, through `TAP-GrowVolume`, an allow-listed operation that names which volume. gp3 IOPS and throughput change independently of size.

Horizontal scale is the HA tier's (Future).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-sizing-1 | Presets Measured | Proposed | Each published preset cites a measurement run on the release it ships with. | |
| req-tap-aws-sizing-2 | Resize Keeps The Installation | Proposed | A stop, type change and start keeps the grid id and passes readiness. | |
| req-tap-aws-sizing-3 | Grow Online | Proposed | Growing the data volume, and separately the plugin data volume, through its document completes without stopping the stack, and grows only the volume named. | Plugin data volume added 2026-12-06 (tap#1765) |

### The Single-Host Failure Model
----
RID: `req-tap-aws-failure-model`

Status: `Proposed`

One box has no redundancy, and the usage instructions say so plainly. The first pass promises only the
recoveries this build demonstrates; the rest are named as future capabilities so nobody mistakes them
for ones it has:

| Failure | Recovery in the first pass | Data lost (RPO) |
| --- | --- | --- |
| A TAP process dies | Restart policy and the systemd unit | None |
| The instance is impaired | EC2's automatic recovery or reboot | None |
| A bad update | Rollback ([`req-tap-aws-app-update`](#updating-tap-on-the-box)) | None if rolled back at once |
| The data volume is lost or corrupt | A new volume from the latest snapshot, through Terraform, as the update rollback does; the one-time snapshot-restore test ([`req-tap-aws-backup`](#a-local-dump-and-locked-snapshots)) is the proof | Since the last snapshot |
| The plugin data volume is lost or corrupt | The stack refuses to start without its mount ([`req-tap-aws-data-volume-4`](#the-data-volume)). Terraform makes a new volume from that volume's latest snapshot, independently of the data volume | Plugin data since its last snapshot, and nothing more is promised. A plugin whose data is a corpus it can download again may refresh it; reconciling older plugin data with a newer database is each plugin's own concern. The installation's own state is unaffected |

Future capabilities, not promised by this pass: recovery in another Availability Zone or region and from
the cross-account copy (with instance replacement, Issue# 1526 - tap); restore times measured on a
schedule, from which RTOs could be stated (Issue# 1525 - tap); an alarm when a backup fails
(Issue# 1524 - tap); and cloning from an earlier recovery point to compare bad data. No RTO is stated
until a scheduled restore measures one. The targets George wants to promise are
[open decision D14](#open-decisions).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-failure-model-1 | Objectives From Evidence | Backlog | Deferred 2026-12-03: RTOs need measured restore times from scheduled restore testing; see Issue# 1525 - tap. | |
| req-tap-aws-failure-model-2 | Zone Recovery Drilled | Backlog | Deferred 2026-12-03 with instance replacement; see Issue# 1526 - tap. | |
| req-tap-aws-failure-model-3 | Promises Match The Build | Proposed | The usage instructions list only the first-pass recoveries above as available, name the rest as future, and state no RTO. | |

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

### Marketplace Listing
----
RID: `req-tap-aws-marketplace`

Status: `Retired`

Retired 2026-12-03: this deployment builds no AMI, so there is nothing to list. If a Marketplace
listing returns, it wraps the same stock-image bootstrap and playbook ([Future](#future)), and its
policies (no credentials in the AMI, the "Test this version" scan, usage instructions, GovCloud seller
enablement) are re-checked then. The sources consulted for the earlier draft stay in Development.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-marketplace-1 | Pre-Scan Passes | Retired | Retired 2026-12-03 with the requirement. | |
| req-tap-aws-marketplace-2 | Instructions Complete | Retired | Retired 2026-12-03 with the requirement; the usage instructions this spec asks for are owed regardless. | |
| req-tap-aws-marketplace-3 | Same Build, Both Partitions | Retired | Retired 2026-12-03 with the requirement; `req-tap-aws-provision-1` covers both partitions. | |

### Authorization Boundary Documentation
----
RID: `req-tap-aws-boundary`

Status: `Backlog`

Deferred 2026-12-03 to Issue# 1527 - tap. What a FedRAMP 20x VDR buyer puts in their package for this deployment: data flows, ports, cryptography per hop, the SBOM and the inherited controls.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-boundary-1 | Generated, Not Written | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1527 - tap. | |
| req-tap-aws-boundary-2 | Box Completes It | Backlog | Deferred 2026-12-03 with the requirement; see Issue# 1527 - tap. | |

### Cost Is Stated
----
RID: `req-tap-aws-cost`

Status: `Proposed`

A buyer needs a cost breakdown before the first apply. Each deploy release publishes, per preset and per
region (GovCloud included), the monthly cost of what the Terraform module creates, computed from the AWS Price List API at release time, not from memory:

- the instance; the root, data and plugin data volumes (gp3 size, IOPS and throughput above the baseline of 3,000
  IOPS and 125 MiB/s);
- snapshot storage at the declared retention, and cross-region and cross-account copies;
- CloudWatch Logs ingestion and storage at a measured log volume per preset, custom metrics and
  alarms;
- AWS Backup storage for the recovery points at the declared retention, and Vault Lock's effect on it;
- the internal ALB for `terraform-alb` (hourly plus capacity units);
- the KMS key (none with `kms: aws-managed`); VPC interface endpoints in strict-egress mode (deferred, Issue# 1528 - tap), which are a noticeable share of a small
  box's cost;
- by TLS mode: ACM exportable public certificates now carry no additional charge (they were priced
  per name at launch); AWS Private CA is a monthly charge per CA (general-purpose or short-lived mode)
  plus a charge per certificate.

The TAP software charge, if any, is [open decision D15](#open-decisions).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-cost-1 | Priced Per Release | Proposed | Each release's cost table names the Price List data it was computed from and the date. | |
| req-tap-aws-cost-2 | Log Volume Measured | Proposed | The log ingestion figure per preset comes from a measured run, not an estimate. | |

### The Deployment Contract
----
RID: `req-tap-aws-contract`

Status: `Proposed`

The box is the first implementation of a **deployment contract** that the later HA tier (ALB, ECS on
Fargate, RDS, EFS) implements too. Writing it down now keeps the box from growing a box-only shape the
HA tier would have to unpick. The contract is the interface between TAP's artifacts and any host:

| Part | The contract | On the box | In the HA tier (Future) |
| --- | --- | --- | --- |
| Artifacts | Images by digest, named by a signed release manifest | Pulled from the declared registry; in phase 1 (staging) TAP's code is a checkout at the release's core tag, which people may change | Pulled from the buyer's registry |
| Choices | The declaration schema (the host-independent fields) | The environment repository's variables, rendered by the playbook | The same variables, read by the stack's Terraform |
| Initializer | One per installation, under the advisory lock in the maintenance database | `web`'s start | A one-off task per release (`tap#1017`) |
| State paths | `TAP_INSTALLATION_DIR`, `TAP_SECRETS_ROOT`, `TAP_FILES_ROOT`, `TAP_PLUGIN_DATA_ROOT`, `/app/logs` | Data volume | EFS, and the platform secret store for identity and secrets |
| Process roles | One image, today one container with gunicorn and the queue supervisor; the queue starts in stages (web, preflight lane, full queue) and the host decides when stage 3 fires | The app containers: one `web` today; web, worker and scheduler from the same digest once `tap#632` lands, moving together | Separate web, worker and scheduler roles (`tap#632`) |
| Sessions and cache | In Postgres (`SESSION_ENGINE` db, `DatabaseCache`, `tap/settings.py:966-969`); the queue is Postgres-backed | Same | Same; no sticky sessions or Redis needed |
| Health | `manage.py health --set <liveness or readiness> --json` | Host probe | A liveness check the load balancer can reach, without readiness driving replacement (`tap#634`, `tap#545`) |
| Proxy trust | Derived from the declaration's hostname and terminator | The box's edge | The ALB |
| Logs | The JSON message object on stdout/stderr | The engine's driver | The task's log configuration |
| Backups | Layer 1 is the platform's snapshots; Layer 2 is the full-backup archive, kept where the platform's snapshots carry it | AWS Backup snapshots of the data volume, holding the dump | RDS and EFS backups |
| First admin | From the identity provider; break-glass `enroll_admin`, a single-use, short-lived link that the deployment never writes to its own logs | The record's `initial_admins` or `group_roles`; break-glass in a native Session Manager shell. The one exception, ruled for this shape only (Q65b): the session's recorded transcript shows the link (accepted: redeem it at once and confirm it is spent, see `req-tap-aws-first-admin-8`) | The same IdP path; break-glass as a one-off task whose output goes to the requester only |

This table becomes its own spec when the HA tier starts. Until then it lives here, and a change to
the box that would contradict a row is a change to this requirement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-contract-1 | No Box-Only Core Change | Proposed | Every core change this spec asks for (the log lever, the first-admin suppression, the derived Postgres settings, the staged queue start) is expressed as a contract row, not as a check for "running on this deployment". | |

## Build Order

| Phase | Delivers | Requirements |
| --- | --- | --- |
| 1 | **X1**, on a staging box ([Phase 1 Is Staging](#phase-1-is-staging)): on stock AL2027 in the GovCloud sandbox, one `terraform apply` and the first-boot Ansible run reach a signed-in first admin: nothing reachable on port 22 from outside; the first admin signs in through the record's identity provider (Okta first) on the declared hostname over a trusted certificate, with no step after boot; a credential-free collector collects a small source, the result shows, and identity and result survive a reboot; no secret in Terraform state, user-data or the pipeline's logs | `-shape`, `-provision`, `-host-config`, `-registry`, `-boot-record`, `-secrets`, `-runtime` (staging), `-staging`, `-declaration`, `-data-volume`, `-first-boot`, `-first-admin`, `-idp`, `-access` (`ssm`), `-iam`, `-imds`, `-kms`, `-tls` (`terraform-alb`), `-tls-edge`, `-network`, `-postgres` |
| 2 | **X2**: one GitHub Actions run, authenticated by OIDC with no stored AWS key, applies the sandbox deployment and then updates TAP on the box over its declared channel, with no laptop step; the three repositories and the deploy repository's own CI | `-pipeline`, `-repos`, `-app-update` |
| 3 | Recoverable: the dump and locked snapshots, retention and copies | `-backup`, `-backup-retention`, `-failure-model` |
| 4 | Updatable: release manifest, `db` update, host updates, Postgres major; AL2023 alongside AL2027 in the matrix | `-release`, `-db-update`, `-os-update`, `-pg-major` |
| 5 | The rest: the `ssh` and `teleport` channels (Teleport built from its documentation and proved in the field), the Jenkinsfile, the other TLS modes, FIPS hosts, cost tables | the rest |
| Later (hardened) | The read-only product-image shape, after phase 1's staging box (aws-box Q96b): the declared writable package layer (Issue# 1661 - tap), baking from a record with no plugins (Issue# 1665 - tap), and the box running the image's own environment with a read-only root. The likelier production path, the managed-service shape toward ECS and RDS (Issue# 1516 - tap, Issue# 1613 - tap), may come first | `-image-only`, `-runtime-1`, [`req-tap-bake-immutable-env`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images) on the box |
| Backlog | Deferred 2026-12-03, each with its own issue under the housekeeping epic: structured logs (Issue# 1521 - tap), renewal watching (Issue# 1522 - tap), SIEM ingestion (Issue# 1523 - tap), health metrics and alarms (Issue# 1524 - tap), restore testing (Issue# 1525 - tap), instance replacement (Issue# 1526 - tap), the boundary document (Issue# 1527 - tap), per-plugin egress and strict egress (Issue# 1528 - tap) | `-logs`, `-tls-renewal`, `-siem`, `-health-metrics`, `-restore-test`, `-replacement`, `-boundary`, `-network-2`, `-network-3` |

## Development

### Sources

Repository facts are cited inline where they are used. External facts were checked on 2026-11-30
(and the deployment-vehicle facts on 2026-12-03) against the pages below. **Verified** means the statement was read on that page; **unverified** means
it could not be confirmed and must be checked before anything depends on it.

**Terraform, Ansible and the pipeline (2026-12-03).**
- Terraform's provisioners are a last resort, and the configuration-management ones were removed in
  0.15, verified: https://developer.hashicorp.com/terraform/language/resources/provisioners/syntax
- Write-only arguments keep a value out of state (Terraform 1.11+; `secret_string_wo` in the AWS
  provider), verified: https://developer.hashicorp.com/terraform/language/manage-sensitive-data/write-only
- Ansible's `aws_ssm` connection requires an S3 bucket for file transfer, verified:
  https://docs.ansible.com/ansible/latest/collections/amazon/aws/aws_ssm_connection.html. SSH through
  Session Manager with `AWS-StartSSHSession` opens no inbound port, verified:
  https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-getting-started-enable-ssh-connections.html.
  **Superseded for `ssm` (2026-12-07):** on AL2027 with SELinux enforcing, sshd's session domain
  (`sshd_session_t`) is denied `execute` on `ssh-keygen` and `setpgid`, which the EC2 Instance Connect
  helper needs, so every Instance Connect login fails (audit log on x1, `ec2-instance-connect-1.1-1.amzn2027`).
  Issue# 1802 - tap; the channel now uses Run Command.
- GitHub Actions OIDC to AWS, verified:
  https://docs.github.com/en/actions/security-for-github-actions/security-hardening-your-deployments/configuring-openid-connect-in-amazon-web-services.
  **Unverified** in the GovCloud sandbox until X2 runs it.
- Teleport's IAM join method and Machine ID for GitHub Actions and Ansible, read as documentation:
  https://goteleport.com/docs/enroll-resources/agents/aws-iam/,
  https://goteleport.com/docs/machine-workload-identity/deployment/github-actions/,
  https://goteleport.com/docs/machine-workload-identity/access-guides/ansible/. **Unverified**
  against a live cluster (ruled: built from the documentation, proved in the field).
- GitLab Environment Toolkit (Terraform provisions, Ansible configures), verified:
  https://about.gitlab.com/blog/why-we-are-building-the-gitlab-environment-toolkit-to-help-deploy-gitlab-at-scale/.
  GitLab's backup is a local archive with optional upload, and EBS snapshots are documented as an
  alternative, verified: https://docs.gitlab.com/administration/backup_restore/backup_gitlab

**AWS Marketplace (AMI products), for the retired listing.**
- Policies (credentials, SSH rules, scanning, supported OS, sudo access, encrypted snapshots not
  allowed, two-year AMI age, external dependencies disclosed, Launch from Website without user data),
  verified: https://docs.aws.amazon.com/marketplace/latest/userguide/product-and-ami-policies.html
- IMDSv2-only registration, verified: https://docs.aws.amazon.com/marketplace/latest/userguide/best-practices-for-building-your-amis.html
- Version restriction, 90-day support, archiving, "Test this version", verified:
  https://docs.aws.amazon.com/marketplace/latest/userguide/single-ami-versions.html
- Usage-instruction contents, verified: https://docs.aws.amazon.com/marketplace/latest/userguide/ami-container-product-usage-instructions.html
- **Unverified:** the scanner Marketplace uses; whether a Linux AMI with no SSH daemon passes the scan
  (the only documented Linux path is SSH on a declared port from 10.0.0.0/16, 10.2.0.0/16 and
  10.17.0.0/16); whether "no beta products" applies to AMI listings as it does to containers.
- GovCloud: AMI and SaaS only; self-service single-AMI since 2024-10-16 with the prerequisites listed
  above, verified: https://docs.aws.amazon.com/marketplace/latest/userguide/govcloud-publishing.html and
  https://aws.amazon.com/about-aws/whats-new/2024/10/aws-marketplace-self-service-creation-single-ami-product-listings-aws-govcloud-us-regions/.
  **Unverified:** which pricing models GovCloud allows; whether CloudFormation delivery is offered there.

**Amazon Linux.**
- AL2027 public preview since 2026-09-03, no GA date announced, preview support ends 2027-03-31,
  verified: https://aws.amazon.com/about-aws/whats-new/2026/09/announcing-amazon-linux-2027/. Preview
  AMIs (standard and minimal, x86_64 and arm64) observed in `us-gov-west-1` on 2026-12-03 with
  `ec2 describe-images`, and an `al2027-preview` SSM public parameter beside the AL2023 ones.
- AL2027 FIPS mode: the `fips=1` kernel argument through `grubby`, no `fips-mode-setup`; no validated
  modules in the preview, promised before GA, verified: https://docs.aws.amazon.com/linux/al2027/ug/fips-mode.html.
  AL2027's repositories carry `docker` and the EC2 Instance Connect package (`ec2-instance-connect-1.1-1.amzn2027`),
  observed on x1 on 2026-12-07; Instance Connect does not work under AL2027's SELinux policy (above).
- Versioned repositories, `--releasever`, the update SNS topic, verified:
  https://docs.aws.amazon.com/linux/al2023/ug/deterministic-upgrades.html,
  https://docs.aws.amazon.com/linux/al2023/ug/managing-repos-os-updates.html
- Minimal AMI omits `amazon-ssm-agent`, `ec2-instance-connect`, `kpatch-runtime`, `screen`, `unzip`,
  `aws-cfn-bootstrap`; includes `cloud-init`, `openssh-server`, `awscli-2`, verified against the
  package table (a 2023.6 snapshot): https://docs.aws.amazon.com/linux/al2023/ug/image-comparison.html
- `docker` and `containerd` packaged; no compose or buildx package, verified:
  https://docs.aws.amazon.com/linux/al2023/release-notes/all-packages-AL2023.12.html
- The Compose plugin is installed from its GitHub release (`docker/compose`) with the release's
  checksum file; the pinned version is chosen at build time. **Unverified**: that the AL2023 package
  repositories are reachable through an S3 gateway endpoint with a bucket-scoped policy, which the
  strict-egress host-patching path assumes; the build checks it before the mode ships.
  The earlier draft's measurement of S3 conditional writes (tap#1468 gap 2, 2026-12-02) applied to the
  backup bucket, which this plan no longer has.
- Live patching (three months per kernel, best-effort), verified: https://docs.aws.amazon.com/linux/al2023/ug/live-patching.html
- Support ends 2027-06-30 (standard) and 2029-06-30 (maintenance); quarterly minor releases, verified:
  https://docs.aws.amazon.com/linux/al2023/ug/release-cadence.html
- FIPS mode (`fips-mode-setup`, AL2023.2+, ED25519 SSH keys unusable), verified:
  https://docs.aws.amazon.com/linux/al2023/ug/fips-mode.html. Validated modules listed in the FAQ,
  verified as a listing; **the certificate numbers are unverified** (the FAQ's links disagree with its
  text): https://aws.amazon.com/linux/amazon-linux-2023/faqs/. Kernel 6.12 with `fips=1` unsupported
  as of https://docs.aws.amazon.com/linux/al2023/release-notes/relnotes-2023.7.20250331.html; whether
  that was later lifted is **unverified**. **Unverified:** any AWS-published FIPS-enabled AL2023 AMI.
- The default container log driver on AL2023's `docker` package is **unverified**; the box sets one
  explicitly, so it does not matter.

**Systems Manager.** Patch Manager and Run Command were consulted for the earlier draft; Session
Manager, its logging and SSH through it are still used.
- Patch Manager on AL2023, its default baseline, `RebootIfNeeded`/`NoReboot`, prerequisites, verified:
  https://docs.aws.amazon.com/systems-manager/latest/userguide/patch-manager-predefined-and-custom-patch-baselines.html,
  https://docs.aws.amazon.com/systems-manager/latest/userguide/patch-manager-aws-runpatchbaseline.html.
  **Unverified:** whether Patch Manager ever advances `releasever`.
- Session logging to encrypted S3 or CloudWatch, KMS session encryption, port-forwarding sessions not
  logged, `screen` needed on Linux, verified: https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-logging.html,
  https://docs.aws.amazon.com/systems-manager/latest/userguide/session-preferences-enable-encryption.html
- Restricting `ssm:SendCommand` by document ARN, custom session documents and
  `ssm:SessionDocumentAccessCheck`, verified:
  https://docs.aws.amazon.com/systems-manager/latest/userguide/security_iam_id-based-policy-examples.html,
  https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-restrict-command-access.html
- IMDSv2, hop limit 2 for containers, `--imds-support v2.0`, verified:
  https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-IMDS-new-instances.html

**Certificates.**
- ACM exportable public certificates (launched 2025-06-17; export flag at request time;
  `ExportCertificate` with a passphrase; 198-day validity since February 2026; no additional charge as
  of November 2026; ACM renews and the holder re-exports; EventBridge renewal events; available in
  GovCloud), verified: https://docs.aws.amazon.com/acm/latest/userguide/acm-exportable-certificates.html,
  https://docs.aws.amazon.com/acm/latest/APIReference/API_ExportCertificate.html,
  https://aws.amazon.com/certificate-manager/pricing/,
  https://docs.aws.amazon.com/acm/latest/userguide/supported-events.html,
  https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-acm.html
- ACM for Nitro Enclaves (nginx or Apache on the host, RSA only), verified:
  https://docs.aws.amazon.com/enclaves/latest/user/nitro-enclave-refapp.html
- Private CA certificates exportable; pricing for general-purpose and short-lived modes; available in
  GovCloud, verified: https://docs.aws.amazon.com/acm/latest/userguide/export-private.html,
  https://aws.amazon.com/private-ca/pricing/, https://docs.aws.amazon.com/general/latest/gr/pca.html
- Route 53 public hosted zones in GovCloud, verified: https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-r53.html.
  **Unverified:** that an ACME client's Route 53 DNS-01 support works in the `aws-us-gov` partition
  unmodified; test it.
- Let's Encrypt lifetimes (64 days on 2027-02-10, 45 days on 2028-02-16, a 6-day profile), verified:
  https://letsencrypt.org/2025/12/02/from-90-to-45/. OCSP ended 2025; seen in search results only,
  **unverified** on the page.

**Logs, metrics, SIEM.**
- Docker `local`, `journald` and `awslogs` drivers, non-blocking mode, `awslogs-endpoint`, verified:
  https://docs.docker.com/engine/logging/configure/, https://docs.docker.com/engine/logging/drivers/awslogs/,
  https://docs.docker.com/engine/logging/drivers/journald/. **Unverified:** that the `awslogs` driver
  uses IMDSv2 for the instance profile; test it at hop limit 1.
- CloudWatch agent collects journald (2026-08-28, commercial and GovCloud), verified:
  https://aws.amazon.com/about-aws/whats-new/2026/08/amazon-cloudwatch-agent-journald/. Its OTel metrics
  path is not offered in GovCloud, verified: https://aws.amazon.com/about-aws/whats-new/2026/06/amazon-cloudwatch-otel-metrics/
- No `-fips` CloudWatch Logs, ACM or Private CA hostnames listed for GovCloud, verified as a listing:
  https://docs.aws.amazon.com/general/latest/gr/cwl_region.html. Whether GovCloud's standard endpoints
  are themselves FIPS-validated is **unverified**.
- Firehose Splunk destination (requires Splunk behind a load balancer), verified:
  https://docs.aws.amazon.com/firehose/latest/dev/create-destination.html. GovCloud availability
  **unverified**.

**Backups.**
- AWS Backup application consistency is Windows VSS only, verified:
  https://docs.aws.amazon.com/aws-backup/latest/devguide/windows-backups.html
- Restore testing (EBS and EC2 among others; `PutRestoreValidationResult`), not in GovCloud, verified:
  https://docs.aws.amazon.com/aws-backup/latest/devguide/restore-testing.html,
  https://docs.aws.amazon.com/aws-backup/latest/devguide/backup-feature-availability.html
- Cross-account copy (same Organization, non-default vault, customer-managed key for EBS), and GovCloud
  cross-region only between its two regions, verified:
  https://docs.aws.amazon.com/aws-backup/latest/devguide/create-cross-account-backup.html
- Vault Lock modes, verified: https://docs.aws.amazon.com/aws-backup/latest/devguide/vault-lock.html.
  Logically air-gapped vaults not in GovCloud, verified: https://docs.aws.amazon.com/aws-backup/latest/devguide/logicallyairgappedvault.html
- DLM pre and post scripts through customer SSM documents, a PostgreSQL sample, 10 to 120 s timeouts,
  verified: https://docs.aws.amazon.com/ebs/latest/userguide/automate-app-consistent-backups.html
- S3 Object Lock modes, verified: https://docs.aws.amazon.com/AmazonS3/latest/userguide/object-lock.html
- gp3 baseline and limits, verified: https://docs.aws.amazon.com/ebs/latest/userguide/general-purpose.html

**Prices.** Only the ACM and Private CA price statements above were read on a pricing page. Every other
price is to come from the Price List API at release time ([`req-tap-aws-cost`](#cost-is-stated)); no
figure in this spec is a cost estimate.

**Signature verification offline.** `gh attestation verify` accepts `--bundle` and
`--custom-trusted-root` for offline verification and `--signer-workflow` for the signer, verified in
the local `gh` 2.106.0 help text. Whether the box carries `gh` (a Go binary, so a crypto provider) or
verification happens only in TAP's pipeline is part of [open decision D5](#open-decisions).

### Advice folded in

Another session's review (hard-things, 2026-11-30) contributed points that were checked against the
repository before use: the image as the only artifact (it holds: `Dockerfile`, `tap/fips.py`,
`publish-images.yml`, `req-tap-bake-product-image`); the development compose's writable venv and build
sections (it holds: `docker-compose.yml`); sessions and cache in Postgres (it holds:
`tap/settings.py:966-969`); `temp_file_limit` as a superuser-only setting pinned by `ALTER ROLE … SET`
(it holds: `tap/settings.py:671`, `tap_grid/search_role.py:176`). Its claim that container overhead is
negligible apart from bridge NAT is treated as a hypothesis to measure (D11), not as a fact.

## Conflicts And Gaps With Existing Specs

| Spec | What this spec needs | Nature |
| --- | --- | --- |
| [`spec-tap-backup.md`](spec-tap-backup.md) Archive Layout | Members for the file store and plugin data directories | **Gap.** The seed carries both; the full backup does not. Without them a restore from the dump serves file entities with no bytes |
| [`req-tap-backup-periodic`](spec-tap-backup.md#scheduled-backups) | The box triggers its scheduled dump from a host timer, not from a grid schedule | **Conflict.** The backup spec puts the schedule on the grid. Proposed resolution: the grid schedule remains the trigger on hosts that need nothing else; a host that must order the dump before a platform snapshot triggers it from the host, and the archive is identical either way |
| [`req-tap-backup-restore`](spec-tap-backup.md#restore) version gate | A forward Postgres major move by dump and restore without `--force` | **Conflict.** The gate refuses any Postgres major mismatch. A `pg_dump` archive loads into a newer major; the gate should allow forward moves of the database member |
| [`req-tap-backup-tiers`](spec-tap-backup.md#three-tiers-one-name-each) | Layer 1 is the frozen-containers tier, for one box | **Overlap.** The backup spec leaves that tier to a later spec; this spec specifies it for the AMI only |
| [`spec-tap-logging.md`](spec-tap-logging.md) | A declared lever that makes the `console` handler render JSON | **Extension.** The spec plans JSON as a second formatter on a structured sink; the box needs it on the console stream the engine captures |
| [`tap/initialize.py`](../tap/initialize.py) and [`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation) | A declared way to issue no first-admin link | **Extension, built.** `TAP_FIRST_ADMIN_LINK` (`print`, `owner`, `none`), required on every host (`req-tap-bake-initializer-10`); the box declares `none` and takes its first admin from the IdP |
| [`tap/boot_pointer.py`](../tap/boot_pointer.py) and [`req-boot-bootstrap-stage0`](spec-tap-boot-bootstrap.md) | Stage-0 resolving a private repository's token from a pointer envelope, in memory | **Extension.** Today stage-0 reads a credential only from a `*.secret.json` file, which would put the token on disk |
| [`req-tap-plugin-depres-bootstrap`](spec-tap-plugin-dependency-resolution.md) | `aws-secrets-source` installed pre-boot by the host, pinned and hash-checked | **Consistent.** Its Decision B already allows a pre-boot install instead of a bake |
| [`docker/entrypoint.sh`](../docker/entrypoint.sh) and the Steady Queue configuration (`tap/serving.py`, `QUEUE_THREADS`) | The queue starting in stages, with a `preflight` queue for self-tests and a stage-3 trigger | **Extension.** Today the whole supervisor starts before boot; the stages keep boot's preflight working and hold real jobs until a host-chosen moment |
| [`req-tap-health-nongoals`](spec-tap-health-v0.md#v0-non-goals) | Worker liveness, or `req-tap-serving-process-failure`, for "serving but not collecting" | **Dependency.** Deferred there; the box cannot see that failure without it |
| [`req-tap-plugin-manifest-capability-declaration`](../tap_plugins/specs/spec-tap-plugin-manifest-v0.md#capability-declaration-binaries-and-network) | Plugin network destinations | **Dependency.** Backlog there; critical path for strict egress here |
| [`req-tap-serving-proxy`](spec-tap-serving.md#deployment-behind-a-proxy) | Trusted-proxy settings derived from one fact | **Dependency.** Proposed there; `tap#503` names the duplicated fact |
| [`req-tap-bake-immutable-env`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images) | Phase 1 runs a venv volume, a source bind mount and installs at start, on a box holding a customer's data | **Deferred by ruling.** That requirement governs a product image; phase 1 runs no product image, and the hardened phase that does is later (aws-box Q96b; Issue# 1661 - tap, Issue# 1665 - tap). Its development half (`-4`) is what the box reuses |
| `rampart-20x-playground-tap` `deploy/compose.yml` | Not a conflict with canon; the box differs from it in the named rows of [`req-tap-aws-runtime`](#the-staging-runtime) | **Divergence by design** |

## Future

**The HA tier.** ALB, ECS on Fargate, RDS for PostgreSQL and EFS, in the customer's account, from the
same release manifests and implementing the same [deployment contract](#the-deployment-contract). The
checks it inherits, recorded here so they are not rediscovered:

- **Sessions and cache are already in Postgres** (`tap/settings.py:966-969`) and Steady Queue is
  Postgres-backed, so no sticky sessions or Redis are needed.
- **Multi-host assumptions to change**: the file store and plugin data on a shared filesystem (EFS);
  envelope secrets and the installation's identity in a platform secret store rather than on disk;
  boot and migrations as a one-off task per release rather than at each task's start (`tap#1017`).
- **Separate web and worker roles** from one image (`tap#632`); collectors are long-running and make
  outbound calls, so the worker role carries the egress.
- **To verify before relying on RDS**: the search role's `temp_file_limit` is pinned by
  `ALTER ROLE … SET`, a superuser-only setting, and the RDS master user is not a superuser; whether the
  Steady Queue `@recurring` scheduler tick fires exactly once across hosts; the ALB idle timeout
  against TAP's longest streaming response, which is a measured number for George, not a default; and
  Fargate's lack of tmpfs for `/run/tap-gunicorn`.
- **Health** needs a liveness route a load balancer can reach, without readiness driving task
  replacement (`tap#634`, `tap#545`), which reopens the question
  [`req-tap-health-exposure`](spec-tap-health-v0.md#tiered-exposure-and-projections) closed for
  single hosts.

**The hardened product-image phase.** After phase 1's staging box, the box can run a product image's
own environment with a read-only root and nothing installed at start
([`req-tap-bake-immutable-env`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images)),
with the record's plugins and the bootstrap secret source in a declared writable package layer
(Issue# 1661 - tap) and baking possible from a record with no plugins (Issue# 1665 - tap). Its
requirements are kept in Backlog: [`req-tap-aws-image-only`](#the-image-is-the-only-tap-artifact) and
[`req-tap-aws-runtime-1`](#the-staging-runtime). Whether it is built before the managed-service shape
(RDS, Issue# 1516 - tap; the container deploy beyond one box, Issue# 1613 - tap) is George's call; the
ruling expects the managed-service shape to ship first (aws-box Q96).

**Amazon Linux succession.** AL2023's standard support ends 2027-06-30. A box moves between major
releases by instance replacement ([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap)), the one case
where the host changes under the installation; AL2023 leaves the end-to-end matrix by ruling, once
AL2027 is generally available with validated FIPS modules.

**A Marketplace listing.** If it returns, it wraps the same bootstrap: an AMI that is the stock image
plus nothing of TAP's, or a listing of the Terraform module, whichever the listing type allows. The
retired [`req-tap-aws-marketplace`](#marketplace-listing) records what was checked.

**Support bundles.** Backlogged as Issue# 1510 - tap.

**Seeds.** When [`req-tap-bake-seed`](spec-tap-baked-instance.md#the-seed) lands, first boot loads the
release's seed and the box serves in the time its launch budget states.

**Machine actors and MCP.** When `tap#175` and `tap#162` land, the agent's fourth plane opens, read-only
first.

## Open Decisions

Each is a decision for George, with a recommendation and what goes wrong if it is decided badly or not
at all.

| # | Decision | Recommendation | Failure impact |
| --- | --- | --- | --- |
| D1 | Retired 2026-12-03 with the AMI: sshd now follows the declared channels (`req-tap-aws-access`) | — | — |
| D2 | Ruled 2026-12-02: TLS terminates in `tap-nginx`, open-source nginx on the pinned Wolfi base with TAP's FIPS provider (verified by probe), with a shell ACME client inside it; the specific client is approved by name in the build PR | Ruled | — |
| D3 | Whether containers may reach IMDS (hop limit 1 or 2) | Declared per box, no default; the environment's variables ask. Recommend `denied` (the first pass and X1 declare it); the Secrets Manager source works under `denied` through the scoped container-credentials endpoint. Declare `allowed` only for an AWS collector that needs ambient instance identity, and say in the usage instructions that `allowed` gives every process in `web` the instance role | `allowed` by habit hands the instance role to any code in `web`; `denied` breaks only an AWS collector that relies on the instance role, at first preflight |
| D4 | Ruled 2026-12-01, amended 2026-12-03: TAP updates by replacing containers in place, `web` and `db` separately, from the pipeline; images always come from the declared registry (the `bundle` road is gone); instance replacement is recovery, not an update road | Ruled | — |
| D5 | Where release signatures are verified | In the deployment's pipeline before the playbook pulls, and on the box with `gh attestation verify --bundle --custom-trusted-root --signer-workflow`, which puts `gh` (a Go binary and crypto provider) on the host | Verifying only in the pipeline leaves in-place updates trusting a digest alone; adding `gh` adds an unvalidated provider to the FIPS inventory |
| D6 | Whether the box carries a syslog daemon (the runtime itself is ruled: the Compose plugin under one systemd unit, 2026-12-01) | No syslog daemon unless a buyer needs the syslog route | A daemon nobody uses is attack surface and patch load; without one, the syslog route has nothing on the host to forward through |
| D7 | Every operational number: log retention, alarm thresholds and periods, probe interval, certificate renewal lead and alert threshold, dropped-log buffer, update health-gate time, replacement hold time, the validity of `tap-nginx`'s self-issued backend certificate | Each a required declaration field; the template offers values you approve, each with its failure impact written beside it in the usage instructions | A silent default is exactly what the standing rule forbids; a missing threshold means an alarm that never fires or always fires |
| D8 | Ruled 2026-12-03: AWS Backup for Layer 1, with Vault Lock; the nightly dump supplies application consistency, so no DLM pre-script | Ruled | — |
| D9 | Which host updates the window applies, and after what delay | Security and bug-fix updates seven days after release (the AL2023 default baseline's policy, applied by the playbook), and a new tested release version in the release index with every deploy release | Too slow leaves known vulnerabilities open; too fast puts untested OS changes on customers' boxes |
| D10 | Ruled by structure 2026-12-03: with no AMI, FIPS host mode is first boot's switch with one reboot, tested in the end-to-end matrix with `fips: true` on both releases | Ruled | — |
| D11 | Bridge networking or host networking for the containers | Bridge, until a measurement on a preset shows the NAT cost matters; host networking requires binding Postgres and gunicorn to loopback explicitly, and is refused under `imds.containers: denied` (`req-tap-aws-imds-4`) | Host networking adopted on an unmeasured claim risks exposing Postgres on the instance address by one wrong bind, and hands the instance role to every container whatever the hop limit |
| D12 | ~~The Postgres memory formula~~ | Withdrawn 2026-12-03: the box uses the shipped `tap-db` configuration with no box-specific tuning ([`req-tap-aws-postgres`](#postgres-in-the-shipped-container)) | |
| D13 | Instance families, architectures and the number of presets | x86_64 first (FIPS and GovCloud coverage are simplest to state there), two presets, each measured; arm64 later | Too many presets multiplies the measurement and test matrix; arm64 first risks a FIPS or GovCloud gap found late |
| D14 | The RPO and RTO the usage instructions promise | Promise only what restore tests measure, per preset; recommend a Layer 1 cadence that gives an RPO you are willing to state | A promised RTO without a measurement is a claim a buyer's assessor will test |
| D15 | Pricing: free or BYOL with a support offer, hourly, or a contract | Free or BYOL with a professional-services listing, which needs no metering code; any metering later goes in a plugin, never core | Hourly pricing needs a metering call from the box, which is a transport and has to live outside core |
| D16 | Whether strict egress is the default the module presents | Deferred 2026-12-03 with strict egress (Issue# 1528 - tap) | |
| D17 | Whether the box refuses a data volume whose grid id differs from one the declaration names | Yes, once the declaration can carry the grid id; it stops a box attaching another installation's volume by mistake | Without it, a wrong attachment serves someone else's installation under this hostname |
| D18 | Spec name and home, now that there is no AMI | Ruled 2026-12-03 (Q52): renamed to `spec-tap-deploy-aws.md` with `req-tap-aws-*` in one mechanical PR (Issue# 1515 - tap), after the AMI-era `spec-tap-deploy-ami.md` and `req-tap-ami-*` | Renaming mid-build breaks claims and fragments in flight; keeping it leaves a name that says AMI on a deployment that builds none |
| D19 | What phase 1's box is | Ruled 2026-12-04 (aws-box Q96, Q96b to Q96d, and its addendum): a staging box, production-grade at the edge, network, sign-in and data, with TAP's code a checkout people and agents on the box may change, restart, commit, push and update packages in ([Phase 1 Is Staging](#phase-1-is-staging)). The package layer (Issue# 1661 - tap) and base product image (Issue# 1665 - tap) are parked for a later hardened phase, whose requirements move to Backlog; the network-side hardening stays as built. GitHub credentials, keeping local changes visible against `main`, and reconciling with it are the operator's; the one guarantee is that an update never silently discards local changes (`req-tap-aws-app-update-15`) | Ruled | — |
