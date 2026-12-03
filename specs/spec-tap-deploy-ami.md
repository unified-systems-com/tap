# TAP On One AWS Instance

## Philosophy

**Bottom line.** The first way a customer runs TAP in their own AWS account is one EC2 instance,
in a commercial region or GovCloud, launched from a **stock Amazon Linux image** (AL2027, with AL2023
supported) and configured on the instance itself. No TAP image of an operating system is baked. A
Terraform module creates the AWS objects (the instance, an internal load balancer, roles, encrypted
volumes, empty secret entries, the backup plan), and an Ansible playbook, run on the instance at first
boot and again for every later change, installs the container engine and starts TAP as its published
container images, pinned by digest, with every byte of state on a separate encrypted EBS volume. The
customer's boot record lives in its own git repository and is a pinned input to the deployment. All
of it is driven from a CI pipeline (GitHub Actions first, Jenkins too) and from git; nobody runs it
from a laptop, and no S3 bucket is involved. Nobody logs in with a standing credential: the pipeline
and break-glass operators reach the box over a declared access channel (SSM, SSH or Teleport), all of
which are SSH with short-lived keys. Every choice the box makes, from how it gets a TLS certificate to
how long it keeps a backup, is written in one validated declaration and is never inferred. An AI agent
can operate the box, but it proposes and a human or the pipeline applies, and it never sees a secret
value. A later high-availability tier (ALB, ECS on Fargate, RDS) implements the same deployment
contract and is out of scope here except where the two share it.

The plan changed on 2026-12-03 from a baked Marketplace AMI with a CloudFormation template to this
one (rulings recorded in PR# 1500 - tap). Requirements that only the AMI plan needed are kept with the
status `Retired` and a note, so their history stays readable; the file name and the `req-tap-ami-*`
identifiers are unchanged ([open decision D18](#open-decisions)).

This spec exists because TAP has a lifecycle but no deployment. [`spec-tap-baked-instance.md`](spec-tap-baked-instance.md)
defines build, initialize once, serve and upgrade, and its host table already lists "a hosted
installation on AWS" without saying what that host is. [`spec-tap-serving.md`](spec-tap-serving.md)
owns what the artifact does at the network edge and stops at the proxy it assumes is there.
[`spec-tap-backup.md`](spec-tap-backup.md) defines the full backup and leaves "frozen containers
(images plus volume snapshots)" to a later spec. `unified-systems-com/tap#640` says it in one line:
TAP has no AWS deployment at all. This spec is that deployment, for one box.

Six convictions shape the requirements below.

**The container image is the only TAP artifact.** The box runs the images CI already builds, signs,
attests and scans. They carry the pinned OpenSSL FIPS provider with its fail-closed self-check
(`tap/fips.py`, wired in `docker/entrypoint.sh`), the crypto-BOM gate (`tap/crypto_bom.py`), and the
product's baked plugins (`req-tap-bake-product-image`). Installing TAP onto the host instead would be
a second distribution that loses all three. The playbook adds a container engine and host tools around
the images on a stock operating system. It never adds a second copy of TAP.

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

**The agent proposes; a human or pipeline applies.** TAP's v0 AI is read-only
([`req-ai-readonly-v0`](spec-ai-integration.md)), and TAP has no machine credential or MCP server yet
(`tap#175`, `tap#162`). So an agent's reach on the box is a read-only view plus the same allow-listed
operations a human triggers, and every change it wants is a reviewable diff that someone else applies.
Secret values move between the customer and AWS Secrets Manager, never through an agent.

**Core ships no transports.** Anything that talks to an AWS API (publishing a metric, reading Secrets
Manager) is host tooling the playbook installs, or a separately released, allow-listed distribution
such as `aws-secrets-source` (`tap/secret_sources.py`). Core Python gains no cloud SDK because of this
spec.

**Driven from CI and git (ruled 2026-12-03).** What a deployment is (which release, which boot record,
which channels, which network) is a set of variables in a git repository, and the only thing that
changes a box is a pipeline run of the deploy repository's one CLI. Plan and apply are separate,
reviewed steps; the pipeline holds no long-lived AWS key; and nothing in this spec needs an S3 bucket.

### What TAP is today, and what this spec adds

Statements in this spec are one of two kinds, and each says which. **As built** describes TAP today and
cites the file. **New** is a requirement this spec adds; every requirement here is `Proposed`.

| Area | As built (cited) | New here |
| --- | --- | --- |
| Images | `tap-web` and `tap-db` built on Wolfi, multi-arch, attested and Trivy-scanned on every main push (`.github/workflows/publish-images.yml`, `trivy-nightly.yml`); product images baked `FROM tap-web@digest` (`.github/workflows/bake-product-image.yml`, `req-tap-bake-product-image`) | A release manifest naming every digest of one product release, verified before the box runs it |
| Lifecycle | One initializer per installation under an advisory lock in the maintenance database, durable progress, minting of `SECRET_KEY`, role passwords and grid id (`tap/initialize.py`, `req-tap-bake-initializer`); a required `TAP_FIRST_ADMIN_LINK` (`print`, `owner` or `none`) is in review (Issue# 1486 - tap) | The box's first start drives it with `none`; the first-admin link goes into Secrets Manager through an allow-listed operation, never the log |
| Reference compose | Two containers, `db` and `web`, by digest, an `installation` volume, a bootstrap database password the initializer re-keys (`deploy/compose.yml` in `rampart-20x-playground-tap`) | A production definition: no bootstrap constant, durable tuning, persisted logs, production serve profile, restart policies, a systemd unit |
| Serving | gunicorn sync workers, WhiteNoise, fail-closed settings, `TAP_SECURE_PROXY_SSL_HEADER` unset by default (`tap/settings.py:209-226`, `req-tap-serving-server`); proxy posture Proposed (`req-tap-serving-proxy`) | A TLS edge on the box and the trusted-proxy settings derived from it |
| Health | `manage.py health --set readiness` in the image `HEALTHCHECK` every 120 s (`Dockerfile:497`); no unauthenticated HTTP health endpoint (`req-tap-health-exposure`, `/healthz` removed) | Host-side probes that turn the CLI verdict into metrics and alarms |
| Logs | Text lines on stderr through the scrubbing formatter (`tap/logging.py:305-314`); the JSON sink is Proposed (`req-tap-logging-format-6`) | JSON on the box, shipped by the container engine to a declared destination |
| Backup | Full backup Proposed (`spec-tap-backup.md`); pre-migrate `pg_dump` snapshot (`req-boot-snapshot`) | A nightly application-consistent dump on the data volume, AWS Backup snapshots of that volume under Vault Lock (the frozen-containers tier for one box), scheduled restore tests |
| FIPS | Pinned OpenSSL FIPS provider 3.5.9 (CMVP #5586) in both images, system-wide activation, crypto-BOM gate (`docker/build-openssl-fips.sh`, `spec-fips.md`) | A FIPS-mode host, and a boundary statement that says which module covers which hop |
| Secrets | `*.secret.json` envelopes under `TAP_SECRETS_ROOT` (default `/run/tap-secrets`, `tap/settings.py:330`); a value may route to an allow-listed external source (`tap/secret_sources.py`, `req-tap-plugin-depres-sources`, Partially Implemented) | Where each kind of secret lives on the box, and how it gets there without an agent seeing it |
| Deployment | None: TAP has no AWS deployment (`tap#640`) | A Terraform module, an Ansible playbook and one CLI in a deploy repository, run by a CI pipeline, with the boot record in its own repository |

## Goals

|   |   |  |
| :---: | --- | --- |
| 1. | Apply To Signed-In | A customer goes from one pipeline run of `terraform apply` to a signed-in first admin on a TLS hostname, with no default credential anywhere and nothing reachable on port 22 from outside unless they declared SSH. |
| 2. | Every Choice Declared | Every operational choice is a field in one validated declaration; a missing or invalid one stops the box loudly. |
| 3. | Recoverable By Construction | The installation survives the loss of its instance, a bad update, or a lost region, through tested backups whose restore is proven on a schedule. |
| 4. | Two Layers, Both Updatable | TAP (core and plugins) and the host (Amazon Linux, kernel, engine) each update deterministically, in place, from the pipeline, with a snapshot before and a stated way back. |
| 5. | Legible To Standard Tooling | Logs, metrics, health and alarms arrive in formats CloudWatch, OpenTelemetry and SIEMs consume, and an agent can read them without holding authority. |
| 6. | Driven From A Pipeline | Every change to a box, from first apply to a TAP update, is a reviewed pipeline run from git, with no laptop step and no stored AWS key. |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-ami-shape | [One Box, One Installation](#one-box-one-installation) | Proposed | Stock Amazon Linux (AL2027, AL2023 in the matrix) + container engine + host tools + TAP images by digest; data on its own EBS volume |
| req-tap-ami-provision | [Provisioned By Terraform](#provisioned-by-terraform) | Proposed | One Terraform module creates every AWS object; it never writes a secret value; user-data is a minimal bootstrap |
| req-tap-ami-host-config | [Configured On The Host By Ansible](#configured-on-the-host-by-ansible) | Proposed | First boot runs the playbook locally at a pinned commit; every later change is the pipeline pushing it over the declared channel |
| req-tap-ami-pipeline | [Driven By A Pipeline](#driven-by-a-pipeline) | Proposed | One CLI wrapped by GitHub Actions (first) and Jenkins; OIDC roles only; plan and apply gated; drift detected; sandbox end-to-end per release |
| req-tap-ami-repos | [Three Repositories](#three-repositories) | Proposed | Deploy code, environment, boot record: separate lifecycles; a record change reaches a box only through a reviewed bump |
| req-tap-ami-registry | [Images From A Declared Registry](#images-from-a-declared-registry) | Proposed | `image_registry` is required (GHCR or the customer's); images by digest; credentials by role or by Secrets Manager name |
| req-tap-ami-image-only | [The Image Is The Only TAP Artifact](#the-image-is-the-only-tap-artifact) | Proposed | No host install of TAP; base images by digest; plugins come from the customer's record at boot |
| req-tap-ami-boot-record | [Booting A Customer Record](#booting-a-customer-record) | Proposed | A required `boot_record` variable: a git commit and sha256, a private repo's token named beside it; fetched, verified, bind-mounted; not hermetic |
| req-tap-ami-secrets | [Secrets From Secrets Manager, In Memory Only](#secrets-from-secrets-manager-in-memory-only) | Proposed | The record's `secrets` section points at Secrets Manager; values live only in TAP's memory; a scoped container-credentials endpoint |
| req-tap-ami-runtime | [The Production Runtime](#the-production-runtime) | Proposed | A production definition of the reference compose under one systemd unit; digest-only, no build, no dev volumes, durable Postgres |
| req-tap-ami-declaration | [The Box Declaration](#the-box-declaration) | Proposed | The environment repository's variables, rendered to one JSON document, JSON-Schema-validated, every choice explicit; the box refuses to serve without it |
| req-tap-ami-data-volume | [The Data Volume](#the-data-volume) | Proposed | Fixed layout on a separate encrypted EBS volume; refuse to start on the root volume |
| req-tap-ami-first-boot | [First Boot Mints Everything](#first-boot-mints-everything) | Proposed | No credential in anything the box is built from; bootstrap DB password per box; identity minted by the initializer |
| req-tap-ami-first-admin | [The First Admin Link Never Reaches A Log](#the-first-admin-link-never-reaches-a-log) | Proposed | `TAP_FIRST_ADMIN_LINK=none`; an allow-listed operation writes the link to Secrets Manager, never to a log or the pipeline's output |
| req-tap-ami-idp | [Identity Provider At First Boot](#identity-provider-at-first-boot) | Proposed | The record's `auth` section declares an `openid_connect` provider; the box boots ready to sign in through it; proved on Okta first |
| req-tap-ami-access | [Declared Access Channels](#declared-access-channels) | Proposed | `access.channels` from `ssm`, `ssh`, `teleport`, no default; all are SSH with short-lived keys; nothing on 22 from outside unless `ssh` is declared |
| req-tap-ami-iam | [Narrow Roles](#narrow-roles) | Proposed | Instance profile, pipeline plan and apply roles, break-glass, app secrets, restore-test and agent roles, each scoped by tag |
| req-tap-ami-imds | [IMDSv2 Only, Hop Limit Declared](#imdsv2-only-hop-limit-declared) | Proposed | `http_tokens = required`; whether containers may reach IMDS is a declared choice |
| req-tap-ami-kms | [Encrypted With The Customer's Key](#encrypted-with-the-customers-key) | Proposed | One customer-managed KMS key per installation for EBS, snapshots, the backup vault, logs and secrets |
| req-tap-ami-network | [Ingress, Egress And Strict Egress](#ingress-egress-and-strict-egress) | Proposed | 443 in, per-plugin declared egress out, a strict-egress mode with VPC endpoints only |
| req-tap-ami-tls | [TLS Modes](#tls-modes) | Proposed | An internal ALB with an ACM certificate (recommended), or ACME HTTP-01, ACME DNS-01 (Route 53), customer-supplied, ACM exportable, Private CA, or the customer's terminator; one declared |
| req-tap-ami-tls-edge | [The TLS Edge (`tap-nginx`)](#the-tls-edge-tap-nginx) | Proposed | `tap-nginx`, a buffering terminator in front of gunicorn, inside the crypto-BOM; FIPS cipher policy |
| req-tap-ami-tls-renewal | [Renewal Is Watched](#renewal-is-watched) | Proposed | Renewal runs on a declared schedule; expiry is a metric with an alarm |
| req-tap-ami-logs | [Structured Logs Leave The Box](#structured-logs-leave-the-box) | Proposed | JSON message objects on stdout/stderr; the engine ships them to a declared destination |
| req-tap-ami-siem | [SIEM Ingestion](#siem-ingestion) | Proposed | CloudWatch subscription, OpenTelemetry, syslog or Splunk HEC; reserved signals are routable fields |
| req-tap-ami-health-metrics | [Health, Metrics And Alarms](#health-metrics-and-alarms) | Proposed | Host probes publish the health verdict, host and Postgres metrics; a shipped alarm set |
| req-tap-ami-backup | [A Local Dump And Locked Snapshots](#a-local-dump-and-locked-snapshots) | Proposed | A nightly `pg_dump` on the data volume, inside AWS Backup snapshots under Vault Lock; no S3 bucket |
| req-tap-ami-backup-retention | [Retention And Copies](#retention-and-copies) | Proposed | Declared retention, cross-region and cross-account snapshot copies, Vault Lock mode |
| req-tap-ami-restore-test | [Restores Are Tested On A Schedule](#restores-are-tested-on-a-schedule) | Proposed | A scheduled pipeline run restores into a scratch box, with a verifiable pass/fail record |
| req-tap-ami-release | [One Release, One Manifest](#one-release-one-manifest) | Proposed | Core and plugins version independently; a signed release manifest names every digest and pinned host component |
| req-tap-ami-app-update | [Updating TAP On The Box](#updating-tap-on-the-box) | Proposed | Replace the app containers in place from the pipeline: verify, dump, snapshot, initializer and migrations, health gate, rollback |
| req-tap-ami-db-update | [Updating The Database Container](#updating-the-database-container) | Proposed | Replace the `db` container on its own, inside one Postgres major and the running release's supported range |
| req-tap-ami-os-update | [Updating The Host](#updating-the-host) | Proposed | Locked Amazon Linux release versions, patches by the playbook in a declared window, kernel reboots, engine updates |
| req-tap-ami-replacement | [Replacing The Instance](#replacing-the-instance) | Proposed | New instance, same data volume, same running release; recovery, resizing and OS succession, never an update road |
| req-tap-ami-pg-major | [Postgres Major Upgrades](#postgres-major-upgrades) | Proposed | Detected and refused in place; dump and restore by a deliberate act |
| req-tap-ami-fips | [FIPS On The Box](#fips-on-the-box) | Proposed | Host FIPS mode set by the playbook; TAP's own provider in the containers; a stated boundary per hop |
| req-tap-ami-postgres | [Postgres On The Box](#postgres-on-the-box) | Proposed | Durable settings, derived connection budget, memory from the instance, no lock-table override after tap#1348 |
| req-tap-ami-sizing | [Sizing And Vertical Scaling](#sizing-and-vertical-scaling) | Proposed | Measured presets; resize by stop, change type, start |
| req-tap-ami-failure-model | [The Single-Host Failure Model](#the-single-host-failure-model) | Proposed | Named failures, stated RPO and RTO, automatic recovery where AWS offers it |
| req-tap-ami-support-bundle | [Support Bundles](#support-bundles) | Retired | Retired 2026-12-03: moved to the backlog (Issue# 1510 - tap) |
| req-tap-ami-agent | [Agent Operation](#agent-operation) | Proposed | Read-only view plus allow-listed operations; changes as reviewed pull requests; never a secret value |
| req-tap-ami-marketplace | [Marketplace Listing](#marketplace-listing) | Retired | Retired 2026-12-03: no AMI in this plan; a listing, if it returns, wraps the same bootstrap |
| req-tap-ami-boundary | [Authorization Boundary Documentation](#authorization-boundary-documentation) | Proposed | What a FedRAMP 20x VDR buyer puts in their package: flows, ports, crypto, SBOM, egress |
| req-tap-ami-cost | [Cost Is Stated](#cost-is-stated) | Proposed | A per-preset cost model from the AWS price list, kept with each release |
| req-tap-ami-contract | [The Deployment Contract](#the-deployment-contract) | Proposed | The interface this box and the later HA tier both implement |

### One Box, One Installation
----
RID: `req-tap-ami-shape`

Status: `Proposed`

The product is one EC2 instance launched from a **stock Amazon Linux image**, never a TAP-built one.
The instance carries:

- **Amazon Linux**, a declared release (`os`, required, no default): AL2027 leads, and AL2023 stays in
  the end-to-end matrix until AL2027 is generally available with validated FIPS modules (ruled
  2026-12-03). The image is the one AWS publishes through its SSM public parameter for that release,
  resolved to an image id at plan time and recorded in the plan, at a recorded release version
  ([`req-tap-ami-os-update`](#updating-the-host)).
- **A container engine** (`docker` and `containerd` from the distribution's repositories) and the
  Docker Compose plugin, installed by the playbook ([`req-tap-ami-runtime`](#the-production-runtime)).
- **Packages the stock image may leave out and the box needs**, installed by the playbook:
  `amazon-ssm-agent` where the `ssm` channel is declared, the EC2 Instance Connect package for its
  short-lived keys, `screen` (Session Manager logging on Linux), and the CloudWatch agent. Which of
  these each release's image already carries is checked by the playbook, not assumed.
- **Host tools**: the systemd units, the declaration validator, the backup and probe scripts, and
  the scripts behind the allow-listed operations, all installed by the playbook from the pinned deploy
  release and listed in that release's host SBOM.
- **The release's images**, pulled by digest from the declared registry
  ([`req-tap-ami-registry`](#images-from-a-declared-registry)).

At launch the instance gets a **root volume**, which holds the OS, the engine and its image store and
nothing else of value, and a **data volume**, a separate encrypted EBS volume that holds the whole
installation ([`req-tap-ami-data-volume`](#the-data-volume)). One box serves one installation. TAP
stays single-tenant (AGENTS.md, "Do not introduce multi-tenancy").

The deploy unit around the instance is the Terraform module of
[`req-tap-ami-provision`](#provisioned-by-terraform), and what runs on the instance is the playbook of
[`req-tap-ami-host-config`](#configured-on-the-host-by-ansible). There is no AMI build, no Packer and
no CloudFormation template (ruled 2026-12-03). A Marketplace listing, if it returns, would wrap the
same bootstrap ([Future](#future)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-shape-1 | Nothing Of Value On Root | Proposed | Terminating the instance and deleting its root volume loses no installation state: a new instance from the same stock image, configured by the same playbook and given the data volume, serves the same grid id with the same users. | The test that defines "the data volume is the installation" |
| req-tap-ami-shape-2 | Template Launches Clean | Retired | Retired 2026-12-03 with the CloudFormation template; `req-tap-ami-provision-1` replaces it. | |
| req-tap-ami-shape-3 | AMI SBOM | Retired | Retired 2026-12-03 with the AMI; `req-tap-ami-shape-5` replaces it. | |
| req-tap-ami-shape-4 | Undeclared Waits | Proposed | A box whose declaration is missing or invalid starts no TAP container, listens on no TCP port, and reports `undeclared` through its health metric and through `TAP-Status`. | |
| req-tap-ami-shape-5 | Host SBOM | Proposed | Every deploy release ships an SBOM covering the host packages the playbook installs (with the OS release versions it was tested on), the Compose plugin, `aws-secrets-source`, the host tools and the image digests it pulls. | |
| req-tap-ami-shape-6 | Both Releases Tested | Proposed | Each deploy release passes the sandbox end-to-end on AL2027 and on AL2023, and `os` without a value is refused. | Until AL2023 leaves the matrix by ruling |

### Provisioned By Terraform
----
RID: `req-tap-ami-provision`

Status: `Proposed`

One Terraform module, in the deploy repository ([`req-tap-ami-repos`](#three-repositories)), creates
every AWS object a box needs and nothing on the instance:

- the instance (with `http_tokens = required` and the declared hop limit,
  [`req-tap-ami-imds`](#imdsv2-only-hop-limit-declared)), its root volume and the data volume, both
  encrypted with the installation's key, and a minimal user-data bootstrap;
- the internal ALB, its listener and target group, the ACM certificate request, and the hostname's
  record in a Route 53 private hosted zone ([`req-tap-ami-tls`](#tls-modes));
- the security groups ([`req-tap-ami-network`](#ingress-egress-and-strict-egress));
- the instance profile, the app secrets role, the restore-test profile and the agent role
  ([`req-tap-ami-iam`](#narrow-roles)); the pipeline's OIDC roles live in the environment's account
  set-up, not in the module, because they must exist before the first apply;
- the installation's KMS key, or a reference to the customer's;
- **empty** Secrets Manager entries under the declared prefix for the secrets the box itself owns
  (the first-admin link's slot), with their resource policies;
- the CloudWatch log groups, metric filters and alarms ([`req-tap-ami-health-metrics`](#health-metrics-and-alarms));
- the AWS Backup vault (with Vault Lock), plan and selection, and the account-level block on public
  EBS snapshot sharing ([`req-tap-ami-backup`](#a-local-dump-and-locked-snapshots)).

**Terraform never writes a secret value (ruled 2026-12-03).** A value set with `secret_string` sits in
plaintext in the state file. So the module creates entries without values; an operator puts each value
in through the console or CLI, or through a write-only argument (`secret_string_wo`, Terraform 1.11+),
which is not stored in state. A check in the pipeline fails a plan or a state that carries a value the
credential-pattern scanner flags.

**State is the environment's concern (ruled 2026-12-03).** The module declares no backend and
prescribes none. The environment repository's root configuration declares its own backend (any
Terraform backend: S3 with native locking, HCP Terraform, GitLab-managed state, and so on), and the
CLI passes its settings through as partial configuration (`terraform init -backend-config=<file>`).
This spec requires only that state be shared, locked, and free of secret values.

**User-data is a bootstrap, not a configuration.** It installs a pinned `ansible-core` into a virtual
environment, checked against its hashes, and runs the playbook once at a pinned commit of the deploy
repository ([`req-tap-ami-host-config`](#configured-on-the-host-by-ansible)). It carries no secret and
no choice beyond that commit and the declaration it hands the playbook. Anyone with
`ec2:DescribeInstanceAttribute`, and any process on the host that can reach IMDS, can read user-data,
so nothing in it may be secret.

**User-data never changes the instance after launch (Codex review, 2026-12-03).** With the AWS provider,
changing an instance's `user_data` stops and starts it, or replaces it when `user_data_replace_on_change`
is set, before any play runs. That would bypass the ordered update every play performs. So the instance
resource carries `lifecycle { ignore_changes = [user_data] }` and never sets
`user_data_replace_on_change`: user-data is read once, at launch, to bootstrap. Every later change (a new
deploy commit, a new declaration, a new record) reaches the host only through a pushed play
([`req-tap-ami-host-config`](#configured-on-the-host-by-ansible)). A deliberate replacement is the
replacement run ([`req-tap-ami-replacement`](#replacing-the-instance)), never a side effect of an edited
bootstrap.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-provision-1 | Applies Clean | Proposed | One pipeline run of `apply` from an empty account set-up reaches a signed-in first admin in each declared partition, on AL2027 and AL2023, with no manual step other than putting secret values into their entries. | The sandbox end-to-end; X1 is its first run |
| req-tap-ami-provision-2 | No Value In State | Proposed | With every secret entry filled, a scan of the Terraform plan, the state and the rendered user-data finds no secret value, and the pipeline's check fails a plan seeded with one. | |
| req-tap-ami-provision-3 | No Backend In The Module | Proposed | The module declares no `backend` block; an environment configuration that declares none, or one without locking, is refused by the CLI before `init`. | |
| req-tap-ami-provision-4 | User-Data Change Is Inert | Proposed | Changing the deploy commit or the declaration that user-data embeds yields a plan with no stop, start or replacement of the instance, and the change reaches the host only through the next pushed play. | Plan inspected in the sandbox end-to-end |

### Configured On The Host By Ansible
----
RID: `req-tap-ami-host-config`

Status: `Proposed`

Terraform stops at the instance boundary: HashiCorp removed its configuration-management provisioners
in 0.15 and documents the rest as a last resort. So what happens on the instance is one Ansible
playbook in the deploy repository, run two ways (ruled 2026-12-03):

- **First boot, locally.** User-data runs `ansible-pull` against the pinned commit, before any access
  channel exists. The playbook validates the declaration, prepares the data volume, installs the
  engine, Compose, `aws-secrets-source` and the host tools, pulls the images, fetches and verifies the
  boot record, and starts the stack ([`req-tap-ami-first-boot`](#first-boot-mints-everything)).
- **Every later change, pushed by the pipeline.** The CLI runs `ansible-playbook` from the pipeline's
  runner over the declared channel ([`req-tap-ami-access`](#declared-access-channels)): the same
  playbook, at a new pinned commit, with the play for the operation asked for. Ansible is idempotent,
  so a re-run converges the box to what the environment repository says rather than drifting it.

**One play at a time on the host.** Every play, first-boot `ansible-pull` included, takes an exclusive
host-side lock (`flock` on a file on the data volume) before its first task and holds it to the end. A
pushed play that finds first boot still running waits for it; it never runs beside it. This is the host
half of the pipeline's one-operation rule ([`req-tap-ami-pipeline`](#driven-by-a-pipeline)): Ansible does
no coordination between concurrent invocations of its own.

**Convergence is proved by running, not by simulating (Codex review, 2026-12-03).** Check mode is a
simulation, and a module that does not support it reports nothing, so `--check --diff` cannot show that a
second run changes nothing. The evidence is a real second execution at the same commit, after which the
installation identity (grid id), the schema version, the container start times (no restart) and the
queue's job activity (nothing ran because of the play) are unchanged, as well as the reported changed
count being zero.

**Interrupted runs.** An update can be cut off by the runner dying, the connection dropping or the host
rebooting. Ansible's `rescue` and `always` blocks do not run for an unreachable host, so recovery cannot
live in them: it lives in the update journal on the data volume
([`req-tap-ami-app-update`](#updating-tap-on-the-box)), which the next play reads first and either
completes or rolls back from.

The OS-specific steps (installing the engine and the Compose binary, the release-version lock, the FIPS
kernel flag, the agents) sit in one role, so moving between AL2023 and AL2027 changes that role and
nothing else.

Updates are in place: TAP, the database container and host packages change on the running instance
through their plays ([`req-tap-ami-app-update`](#updating-tap-on-the-box),
[`req-tap-ami-db-update`](#updating-the-database-container), [`req-tap-ami-os-update`](#updating-the-host)).
Replacing the instance is kept for a dead host, a move between Amazon Linux major releases, and
recovery ([`req-tap-ami-replacement`](#replacing-the-instance)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-host-config-1 | Pinned Bootstrap | Proposed | User-data names one deploy-repository commit and installs `ansible-core` by version and hash; a branch or tag in its place is refused. | |
| req-tap-ami-host-config-2 | Converges | Proposed | A second real run of the playbook at the same commit reports no change, and the grid id, schema version, container start times and queue job activity are the same before and after it. | Not check mode: a real execution |
| req-tap-ami-host-config-3 | One OS Role | Proposed | Every task that differs between AL2023 and AL2027 lives in the OS role, and the rest of the playbook runs unchanged on both. | A test over the playbook |
| req-tap-ami-host-config-4 | One Play On The Host | Proposed | A play pushed while first-boot `ansible-pull` (or another play) holds the host lock waits for it and does not run any task until the lock is released. | |
| req-tap-ami-host-config-5 | Interrupted Run Recovers | Proposed | Killing the runner, dropping the connection, and rebooting the host, each at the named boundaries of an update (after the dump, after the image pull, mid-migration, after the health gate), leaves a box the next play completes or rolls back to a healthy release, with the journal recording which. | `rescue`/`always` alone do not satisfy this |

### Driven By A Pipeline
----
RID: `req-tap-ami-pipeline`

Status: `Proposed`

Every operation on a deployment is a subcommand of one CLI in the deploy repository: `deploy plan`,
`apply`, `update-tap`, `update-db`, `update-host`, `replace`, `enroll-admin`, `backup`, `restore-test` and `drift`, plus the
read-only `status` and `preflight`. A GitHub Actions workflow and a Jenkinsfile are thin wrappers that
call it and hold no logic, so a deployment is CI-agnostic. The GitHub Actions reference ships first and
is what TAP's own testing uses; the Jenkinsfile follows (ruled 2026-12-03).

- **Identity.** The pipeline assumes AWS roles through OIDC federation only: a read-only plan role
  and a scoped apply role, and no long-lived access key anywhere. GitHub's OIDC provider works in
  GovCloud IAM; Jenkins gets the same through its agent's instance role or an OIDC plugin.
- **Gates.** `plan` runs on every pull request to the environment repository and posts its plan; `apply`
  and every state-changing operation run only after a required reviewer approves (a GitHub environment,
  or a Jenkins `input` step), and the plan that was reviewed is the one applied.
- **One mutating operation per installation (Codex review, 2026-12-03).** Terraform's state lock is
  released before the plays run, so it cannot stop a second run changing the account while the first
  migrates TAP or restores a volume. Every state-changing subcommand (`apply`, `update-tap`,
  `update-host`, `update-db`, the replacement run and `restore-test`) runs in one CI concurrency group
  per installation (GitHub Actions `concurrency` with `cancel-in-progress: false`, or a Jenkins lockable
  resource), so a newer run **queues** behind an active one and never cancels it. The host lock
  ([`req-tap-ami-host-config`](#configured-on-the-host-by-ansible)) is the second line.
- **Approval binds every input.** What the reviewer approves is not only a Terraform plan. The approval
  record names the environment commit, the deploy-code commit, the digest of the rendered Ansible inputs
  (the declaration and play variables), the boot record's digest, the image references and the target
  installation, and the run refuses to proceed if any of them differs from what was approved.
- **Drift.** A scheduled `deploy drift` runs `terraform plan -detailed-exitcode` and the playbook in
  `--check` mode, and fails loudly when the account or the box differs from git.
- **Testing the deploy code.** The deploy repository's own CI lints every pull request (`terraform
  validate`, tflint, trivy, ansible-lint) and, on each release tag, runs the sandbox end-to-end:
  apply, wait for health, check the first-admin path and that no secret is in state, user-data or
  the run's logs, run an update, destroy. It runs on AL2027 and AL2023.

Secret values never pass through the pipeline: it creates empty entries, an operator fills them, and
TAP reads them into memory ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-pipeline-1 | Thin Wrappers | Proposed | The GitHub Actions workflow and the Jenkinsfile each invoke only CLI subcommands; a test fails a wrapper step that runs `terraform`, `ansible-playbook` or `aws` directly. | |
| req-tap-ami-pipeline-2 | No Stored Key | Proposed | The reference pipeline holds no AWS access key, and its roles trust only the declared OIDC subject. | |
| req-tap-ami-pipeline-3 | Reviewed Plan Applied | Proposed | `apply` refuses a plan file other than the one the approved review produced, and any run refuses when its environment commit, deploy commit, rendered-inputs digest, record digest, image references or target installation differ from the approval record. | |
| req-tap-ami-pipeline-4 | Drift Fails Loud | Proposed | A manual change to a security group, or to a file the playbook owns, makes the next scheduled drift run fail, naming it. | |
| req-tap-ami-pipeline-6 | One Operation Queues | Proposed | Two state-changing runs started against one installation run one after the other: the second waits until the first finishes, and neither is cancelled. | |
| req-tap-ami-pipeline-5 | Sandbox End To End | Proposed | Each deploy release tag runs the sandbox end-to-end on AL2027 and AL2023, and a release is not published without both passing. | X2 is the first run of the update half |

### Three Repositories
----
RID: `req-tap-ami-repos`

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
| req-tap-ami-repos-1 | Bump Opens A Pull Request | Proposed | Tagging a release in the boot-record repository opens a pull request in the environment repository changing only `boot_record`'s commit and digest, and its plan shows that change alone. | |
| req-tap-ami-repos-2 | Nothing Follows A Branch | Proposed | Every pin in the environment repository (deploy release, boot record, images) is a commit, a digest or a release version; a branch or tag in any of them is refused by the CLI. | |

### Images From A Declared Registry
----
RID: `req-tap-ami-registry`

Status: `Proposed`

`image_registry` is a required variable with no default: GHCR, or the customer's own registry (ECR,
Harbor, Artifactory and the like). Images are always named by digest, and mirroring with `crane` or
`skopeo` keeps digests identical, so one release runs from either registry. Credentials: none for a
public GHCR image; ECR through the instance profile; any other private registry through a Secrets
Manager name declared beside the registry, resolved on the host and never written to disk. A box that
cannot reach a public registry uses the customer's mirror; there is no image-bundle road (ruled
2026-12-03).

The registry must keep every digest that a running release, or a recovery point's recorded release,
names, because replacement and restore tests pull them again
([`req-tap-ami-replacement`](#replacing-the-instance), [`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule)).
The usage instructions state that as the customer's obligation for a private registry.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-registry-1 | Registry Required | Proposed | A declaration without `image_registry` is refused, naming the field. | |
| req-tap-ami-registry-2 | Same Digests Anywhere | Proposed | A release pulled from GHCR and from a mirror runs the same digests, and a digest that differs from the release manifest's is refused after the pull. | |
| req-tap-ami-registry-3 | No Credential On Disk | Proposed | With a private non-ECR registry, no file on the host holds the registry credential after a pull. | |

### The Image Is The Only TAP Artifact
----
RID: `req-tap-ami-image-only`

Status: `Proposed`

TAP code runs on the box only inside containers: the release's app image (`tap-web` by digest, with
unmodified), `tap-db`,
`tap-nginx` ([`req-tap-ami-tls-edge`](#the-tls-edge-tap-nginx)), and the plugins the customer's boot
record installs into the app container at boot
([`req-tap-ami-boot-record`](#booting-a-customer-record)). The playbook never runs `pip`, `uv` or a
plugin install of TAP on the host, and the host has no Python environment holding TAP. Its only host
Python is Ansible's own and the pinned `aws-secrets-source` path the app container mounts
([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)).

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
| req-tap-ami-image-only-1 | No Host TAP | Proposed | The host's file system contains no TAP or plugin Python distribution outside the container engine's image store and the app container's writable package path. | A scan of a configured box |
| req-tap-ami-image-only-2 | Digest Or Refuse | Proposed | The runtime refuses to start a TAP container referenced by tag only; every image reference on the box is `name@sha256:…`. | |

### Booting A Customer Record
----
RID: `req-tap-ami-boot-record`

Status: `Proposed`

The box boots one boot record ([`spec-tap-boot-v0.md`](spec-tap-boot-v0.md)) that the customer
provides: plugins, auth, population and the secrets it needs, in TAP's own validated format. For the
first pass the customer writes a full record. Layered overlays on a product record are deferred.

The record lives in its own git repository ([`req-tap-ami-repos`](#three-repositories)), and the
deployment names it in a required `boot_record` variable with no default (ruled 2026-12-03): the
repository URL, the record's path, a 40-hex commit and the record's sha256. A branch or tag is refused,
because it can move while the variable stays the same. For a private repository, `boot_record.credential`
names a Secrets Manager secret (under the declared prefix) holding a read-only token for that one
repository. The credential sits **beside** the pointer, never inside the record, which breaks the cycle
of a record that must be fetched before its own `secrets` section can be read. S3 is not a boot-record
source.

The fetch is the built stage-0 fetcher (`tap/boot_pointer.py`), run inside the app image on the host
(`docker run --rm <app image digest> python -m tap.boot_pointer …`), so nothing of TAP is installed on
the host. Today stage-0 reads a credential only from a `*.secret.json` file (`_resolve_token`), which
would put the token on disk. The box needs one core change: stage-0 accepts a pointer envelope and
resolves it in memory through `aws-secrets-source` under the scoped container identity
([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)), the same mechanism every other
secret uses, one step earlier (Issue# 1512 - tap). So `aws-secrets-source` is installed and the scoped
container-credentials service is running **before** the fetch, not after it
([`req-tap-ami-first-boot`](#first-boot-mints-everything), steps 3 and 4).

The playbook runs the fetch before the stack starts. It compares the record's canonical sha256
(`tap/boot_records.py`) with the declared one and refuses on a mismatch, keeps the verified copy at
`box/boot/<id>.boot.json` on the data volume, and the runtime definition bind-mounts it read-only at
`/app/boot/<id>.boot.json` with `TAP_BOOT_PROFILE=<id>`. That is the staging `spawn-session --boot-file`
and `--from` already do. Every later start uses the kept copy and re-checks its digest. A new record is
a change to `boot_record` in the environment repository, applied by an update run that fetches,
verifies and re-boots TAP on it, never picked up at start and never by replacing the instance.
`TAP_BOOT_FROM` ([`req-boot-bootstrap-command`](spec-tap-boot-bootstrap.md)) is not used on the box;
it remains the road for hosts without this machinery.

Pre-boot installs the record's plugins at their pinned commits into the app container's one writable
venv path ([`req-tap-ami-runtime`](#the-production-runtime)), resolving any private-repo credential
from the record's `secrets` section first ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)).
The record's plugin sources (the git hosts and the package index) are egress the box needs
([`req-tap-ami-network`](#ingress-egress-and-strict-egress)).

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
| req-tap-ami-boot-record-1 | Digest Or Refuse | Proposed | A fetched record whose sha256 differs from the declaration's is refused before any container starts, naming both digests. | |
| req-tap-ami-boot-record-2 | Re-Checked At Every Start | Proposed | Altering the kept copy on the data volume makes the next start refuse, naming the mismatch. | |
| req-tap-ami-boot-record-3 | Changed Only By An Update Run | Proposed | Merging a new `boot_record` into the environment repository and rebooting the box, without an update run, leaves the box on the old record; the update run then boots the new one. | Same rule as `req-tap-ami-declaration-6` |
| req-tap-ami-boot-record-4 | Pinned Plugins Boot | Proposed | A record whose install entries pin commits boots with exactly those commits installed, and the crypto-BOM gate passes before TAP serves. | |
| req-tap-ami-boot-record-6 | Closure Recorded | Proposed | Each boot's run record lists every installed distribution with its version, and `TAP-Status` reports a closure that changed since the previous boot. | The integrity limit of index-resolved dependencies, made visible |
| req-tap-ami-boot-record-5 | Recognizable Values Refused | Proposed | A record containing a value the credential-pattern scanner flags is refused before any container starts. | A backstop; the scanner cannot prove a record holds no secret |
| req-tap-ami-boot-record-7 | Private Records From S3 | Retired | Retired 2026-12-03: S3 is not a boot-record source; `-8` replaces it. | |
| req-tap-ami-boot-record-8 | Private Repository Token Beside The Pointer | Proposed | A record in a private repository boots with `boot_record.credential` naming a Secrets Manager token, and after the fetch no file on the host or in any container holds the token. | Needs stage-0 to resolve a sourced envelope |
| req-tap-ami-boot-record-9 | Moving References Refused | Proposed | A `boot_record` naming a branch or tag instead of a 40-hex commit, or without a sha256, is refused by the CLI before `plan`. | |

### Secrets From Secrets Manager, In Memory Only
----
RID: `req-tap-ami-secrets`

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
anything needs a secret, including stage-0's fetch of a private record. So the playbook installs it
before boot, at the version the deploy release pins and checked against its hashes, into the app
container's writable package path. It does not come through the record's plugin list, which installs
only after the record is fetched. It is never added to `tap-web`, and there is no AWS-only image, so
core ships no cloud SDK. Unlike the record's plugin dependencies, which resolve from the index without
hashes ([`req-tap-ami-boot-record`](#booting-a-customer-record)), this package is hash-locked, because
it handles credentials.

**The container gets a scoped identity, not the instance's.** A host service serves the app containers
short-lived credentials through the SDKs' standard container-credential provider
(`AWS_CONTAINER_CREDENTIALS_FULL_URI` and an authorization token), the mechanism ECS task roles and EKS
Pod Identity use. The credentials are for the app secrets role ([`req-tap-ami-iam`](#narrow-roles)),
which may only call `secretsmanager:GetSecretValue` on the declared prefix. `imds.containers` stays
`denied` ([`req-tap-ami-imds`](#imdsv2-only-hop-limit-declared)), so no container holds the instance
role, and a compromised plugin can read only what TAP itself could, never write a backup, read the
declaration or mint the first-admin secret.

**That guarantee holds only under `imds.containers: denied`.** Under `allowed` (open decision D3),
every process in `web` can also reach the instance role through IMDS, so a compromised plugin is no
longer limited to `GetSecretValue` on the prefix. A box declared `allowed` still resolves secrets in
memory, but `TAP-Status` reports that the scoped-identity boundary is not in force, and the usage
instructions say so. `req-tap-ami-secrets-3` is tested under `denied`; under `allowed` its test asserts
the warning instead.

The declaration's `secrets.prefix` names the Secrets Manager prefix (for example `tap/acme/`). A record
whose `secret_id` falls outside it is refused before the stack starts. A rotated value takes effect at the
next restart, with no record change; pointing an entry at a different secret is a new record.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-secrets-1 | No Value On Any Filesystem | Proposed | With a known secret value stored in Secrets Manager and in use, a scan of the root volume, the data volume and every container's filesystem finds no copy of it. | Swap off, as EC2 instances ship |
| req-tap-ami-secrets-2 | Prefix Enforced | Proposed | A record whose `secret_id` lies outside the declared prefix is refused before any container starts; the app secrets role is denied `GetSecretValue` outside it. | Policy simulator |
| req-tap-ami-secrets-3 | Scoped Role Only | Proposed | Under `imds.containers: denied`, the only AWS identity available inside `web` is the app secrets role, which can call nothing but `GetSecretValue` on the prefix, and an IMDS token request fails; under `allowed`, `TAP-Status` reports that the boundary is not in force. | |
| req-tap-ami-secrets-4 | Rotation At Restart | Proposed | After a secret's value changes in Secrets Manager, the next restart uses the new value with no record change. | |
| req-tap-ami-secrets-5 | Every Consumer In Memory | Proposed | Each secret consumer resolves a sourced value through the seam; a pointer envelope with empty `data` works for collectors, emitters, auth providers and install credentials. | The consumer audit |
| req-tap-ami-secrets-6 | Provider Installed Pinned, Never Baked | Proposed | No image the box runs contains `aws-secrets-source`; the writable package path holds exactly the version the deploy release pins, and an install whose hash differs is refused. | |

### The Production Runtime
----
RID: `req-tap-ami-runtime`

Status: `Proposed`

The development `docker-compose.yml` is never run on the box. It mounts a writable venv volume over
`/app/.venv`, has build sections, bind-mounts the source tree, and runs Postgres with `fsync=off`,
`synchronous_commit=off` and `full_page_writes=off` (`docker-compose.yml:45-95`). Each is right for
development and wrong for a box holding a customer's data
([`req-tap-serving-durability`](spec-tap-serving.md#durability-tuning-is-confined-to-disposable-databases),
[`req-tap-bake-immutable-env`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images)).

The reference compose in `rampart-20x-playground-tap` (`deploy/compose.yml`) is the right starting
shape: two services by digest, an `installation` volume, and the initializer's re-key of the bootstrap
password. The box runs a short **production definition** of that shape, which differs from it in these
named ways and no others:

| Reference compose (as built) | Box runtime (new) |
| --- | --- |
| `POSTGRES_PASSWORD: bootstrap-replaced-at-first-start`, a constant in a public file | A random bootstrap password generated on the box at first boot ([`req-tap-ami-first-boot`](#first-boot-mints-everything)) |
| `TAP_SERVE_PROFILE: development` | `production` ([`req-tap-serving-delta`](spec-tap-serving.md#the-devprod-delta-is-enumerated)) |
| `/app/logs` on a 64 MB tmpfs | `/app/logs` on the data volume, because file logs and boot run records belong in a backup ([`req-tap-backup-logs`](spec-tap-backup.md#file-logs)) |
| Port published on loopback for a laptop | gunicorn reachable only from the TLS edge; Postgres published nowhere |
| Named volumes in the engine's store | Bind mounts into the data volume's fixed layout ([`req-tap-ami-data-volume`](#the-data-volume)) |
| No restart policy | Restart on failure for every service, and the whole stack under one systemd unit ordered after the data volume's mount and the engine |
| Writable root | Read-only root on `web`, with the writable paths named (`req-tap-bake-immutable-env-1`): `/run/tap-gunicorn` stays a tmpfs as it is today, and one venv path holds the plugins the record installs at boot ([`req-tap-ami-boot-record`](#booting-a-customer-record)) |
| No logging section | The declared log driver ([`req-tap-ami-logs`](#structured-logs-leave-the-box)) |
| `max_connections=150`, `max_locks_per_transaction=512` as literals | `max_connections` derived on the box; no lock-table override after `tap#1348` ([`req-tap-ami-postgres`](#postgres-on-the-box)) |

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
   Codespace the entrypoint fires this itself once boot has finished. On the box the host fires it,
   and only after the start's health gate passes. **Firing stage 3 on the box includes confirming
   it**: within the gate's declared time, the scheduler and the `default` worker must be registered
   with Steady Queue and heartbeating. Every operation that fires stage 3 (app update, database
   update, replacement) treats a stage 3 that does not come up as a failed gate, and records
   nothing as running until it is confirmed.

**Restore-test mode runs no queue process at all**, not even the preflight lane
([`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule)): a self-test executes restored
plugin code and authenticates as the real installation, which that mode exists to prevent. Boot
runs there with its collector preflight declared off and no `fire-collector` step.

So a release that fails its gate has run no scheduler tick and no `default`-queue job before a
rollback: no collection landed and nothing was emitted under it. Its only outbound contact is each
collector's self-test, which authenticates to the source, performs no collection and records only
its own result (`req-tap-cares-collector-self-test-16`). As built, the entrypoint starts the whole supervisor before
gunicorn and before boot (`docker/entrypoint.sh:492-494`), so that boot's collector preflight has a
worker (`docker/entrypoint.sh:455-464`). The stages need a core change: the stage lever, the
`preflight` queue, and a stage-3 trigger the host can fire into a running container. It is a
contract row ([`req-tap-ami-contract`](#the-deployment-contract)), not a check for this deployment. The
`preflight` worker is one more queue process, so the derived connection budget
([`req-tap-ami-postgres`](#postgres-on-the-box)) counts it. After `tap#632`, stage 3 is starting the
worker and scheduler containers, which the host does only after the gate.

The systemd unit is the only way the stack starts. It starts on boot, stops `web` before `db` on
shutdown within the container stop allowance that
[`req-tap-serving-budgets`](spec-tap-serving.md#the-four-time-budgets) derives, and refuses to start
when the declaration is missing or invalid.

The definition is a Compose file run by the Docker Compose plugin, under one systemd unit that runs
`docker compose up` and `docker compose down` (ruled 2026-12-01). Compose is the same shape as the
reference compose, and it updates one service while the other keeps running (`docker compose up -d
--no-deps db` leaves `web` alone), which [`req-tap-ami-db-update`](#updating-the-database-container)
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
| req-tap-ami-runtime-1 | No Development Shape | Proposed | The box's runtime definition has no build step, no volume at `/app/.venv`, no bind mount of source, and no `fsync`, `synchronous_commit` or `full_page_writes` override. | Enforced by a test over the shipped runtime files |
| req-tap-ami-runtime-2 | Production Profile | Proposed | `web` runs with `TAP_SERVE_PROFILE=production` and `DEBUG=false`. | |
| req-tap-ami-runtime-3 | Survives Reboot | Proposed | After a reboot, the stack is serving again with no operator action and the same grid id. | |
| req-tap-ami-runtime-4 | Clean Stop | Proposed | A host shutdown stops `web` before `db`, and Postgres logs a clean shutdown. | |
| req-tap-ami-runtime-5 | Database Unpublished | Proposed | No port of `db` is reachable from outside the engine's network namespace. | |
| req-tap-ami-runtime-6 | Compose Pinned And Offline | Proposed | The box carries one Compose plugin version, checked against its published checksum at install and listed in the host SBOM; every service sets `pull_policy: never` and an image by digest. | Enforced by a test over the shipped runtime files |
| req-tap-ami-runtime-7 | App Containers Move Together | Proposed | Every container that runs TAP's code carries the app role label and the same release digest, and no play stops or starts an app container by service name or leaves one running while another is stopped, except that the queue-running containers start at stage 3 of the staged queue start. | A test over the runtime definition and the runbooks; holds unchanged after `tap#632` |
| req-tap-ami-runtime-8 | Queue Starts In Stages | Proposed | Until stage 3 is fired, no scheduler tick and no `default`-queue job runs, even with jobs pending, while a collector self-test completes on the `preflight` queue; on a development host stage 3 fires after boot with no host action. | Seed a pending job before start |

### The Box Declaration
----
RID: `req-tap-ami-declaration`

Status: `Proposed`

Every operational choice for a box is a field in one JSON document, the **box declaration**. It has a
JSON Schema authored with it, and it is validated twice: by the CLI before `plan`, and by the box at
every start and before every operation that changes state (AGENTS.md: a new on-disk structured format
ships its schema, and its loader fails loud).

The declaration's source is the environment repository: its tfvars are the declaration's fields, and
the CLI renders them to the JSON document that the playbook hands to the box. The box runs the **last
applied** declaration: a copy that it keeps on the data volume, written only by first boot and by a
pipeline run that applies a change. At every start the box runs that copy and never reaches back to
git, so a reboot cannot apply a change that skipped review and validation (a changed `hostname`, say,
which would orphan every passkey). A box with no applied copy is **undeclared**: it starts no TAP
container and waits ([`req-tap-ami-shape-4`](#one-box-one-installation)).

The declaration holds choices, never secret values. It names where each secret lives. Its schema
requires every field below, and none has a default:

| Field | What it decides | Requirement |
| --- | --- | --- |
| `release` | The release manifest digest the box runs | [`req-tap-ami-release`](#one-release-one-manifest) |
| `os` | The Amazon Linux release (AL2027 or AL2023) and its locked release version | [`req-tap-ami-shape`](#one-box-one-installation) |
| `image_registry` | Where images are pulled from, and the Secrets Manager name of its credential if it needs one | [`req-tap-ami-registry`](#images-from-a-declared-registry) |
| `boot_record` | The boot record's repository, path, commit and sha256, and its token's Secrets Manager name if private | [`req-tap-ami-boot-record`](#booting-a-customer-record) |
| `secrets` | The Secrets Manager prefix every `secret_id` must sit under | [`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only) |
| `access` | The access channels and each one's settings | [`req-tap-ami-access`](#declared-access-channels) |
| `hostname` | The hostname users reach, which also fixes the passkey relying-party ID | [`req-tap-ami-tls`](#tls-modes) |
| `tls` | The TLS mode and its parameters | [`req-tap-ami-tls`](#tls-modes) |
| `logs` | The log driver and destination | [`req-tap-ami-logs`](#structured-logs-leave-the-box) |
| `backup` | Dump cadence and local retention; snapshot cadence, retention, copies and Vault Lock mode | [`req-tap-ami-backup`](#a-local-dump-and-locked-snapshots) |
| `restore_test` | Cadence and where the scratch box runs | [`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule) |
| `egress` | `open` or `strict`, and the endpoints allowed | [`req-tap-ami-network`](#ingress-egress-and-strict-egress) |
| `imds` | Whether containers may reach the instance metadata service | [`req-tap-ami-imds`](#imdsv2-only-hop-limit-declared) |
| `fips` | Whether the host runs in FIPS mode | [`req-tap-ami-fips`](#fips-on-the-box) |
| `updates` | The host patch window, the reboot policy and live patching | [`req-tap-ami-os-update`](#updating-the-host) |
| `first_admin` | The email the first enrolment link is minted for | [`req-tap-ami-first-admin`](#the-first-admin-link-never-reaches-a-log) |
| `postgres` | Any operator override of a derived Postgres setting, each with a reason | [`req-tap-ami-postgres`](#postgres-on-the-box) |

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
| req-tap-ami-declaration-1 | Schema Shipped | Proposed | The declaration's JSON Schema is in the deploy repository, and the module's variables map onto it field by field. | |
| req-tap-ami-declaration-2 | Missing Field Stops The Box | Proposed | Removing any required field makes the CLI refuse before `plan`, and a box handed such a document refuses before any container starts, naming the field. | One case per field |
| req-tap-ami-declaration-3 | No Secret Values | Proposed | Validation rejects a declaration containing a value the credential-pattern scanner flags. | The scanner `req-tap-backup-secrets-6` uses |
| req-tap-ami-declaration-4 | Fallback Is Loud | Retired | Retired 2026-12-03: the box never reads a parameter at start, so there is nothing to fall back from. | |
| req-tap-ami-declaration-5 | Difference Before Apply | Proposed | The plan for a declaration change prints the field-level difference, and which fields need a restart, before anything changes. | |
| req-tap-ami-declaration-6 | Pending Not Adopted | Proposed | A change merged to the environment repository, followed by a reboot with no pipeline run, leaves the box running the last applied declaration. | |

### The Data Volume
----
RID: `req-tap-ami-data-volume`

Status: `Proposed`

The data volume is a separate EBS volume, encrypted with the installation's KMS key
([`req-tap-ami-kms`](#encrypted-with-the-customers-key)), mounted by filesystem label at
`/var/lib/tap`. Its layout is fixed:

| Path | Holds | Mounted as |
| --- | --- | --- |
| `postgres/` | The Postgres data directory | `tap-db` `PGDATA` |
| `installation/` | The initializer's state store: identity, progress, minted secrets | `TAP_INSTALLATION_DIR` ([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)) |
| (none) | Secret envelopes are not kept here: pointer envelopes are regenerated at every start into `/run/tap-secrets`, and values never leave TAP's memory ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)) | `TAP_SECRETS_ROOT` (`/run/tap-secrets`, `tap/settings.py:330`) |
| `files/` | The file store | `TAP_FILES_ROOT` ([`spec-tap-file-store.md`](spec-tap-file-store.md)) |
| `plugin-data/` | Plugin data directories | `TAP_PLUGIN_DATA_ROOT` |
| `logs/` | File logs and boot run records | `/app/logs` |
| `tls/` | Certificates, keys and ACME account state | the TLS edge |
| `box/backups/` | The nightly dumps and their `.digest` files, kept to the declared count ([`req-tap-ami-backup`](#a-local-dump-and-locked-snapshots)) | host tools only; no container mounts it |
| `staging/` | Scratch space for host tools | host tools only |
| `box/` | The declaration copy, the verified boot record (`box/boot/`), the dumps (`box/backups/`), the running release, the update journal | host tools; `box/boot/<id>.boot.json` bind-mounted read-only into the app containers |

The engine's image store stays on the root volume. Images are replaceable from the release, and
keeping them off the data volume keeps its snapshots to the installation's own state.

The box refuses to start the stack when `/var/lib/tap` is not a mount of a volume other than the root
volume, so a missing attachment can never put a new, empty installation on the root disk. Whether it
also refuses when the volume's grid id differs from one the declaration names is
[open decision D17](#open-decisions).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-data-volume-1 | Not On Root | Proposed | With the data volume detached, the stack does not start, and the box logs that `/var/lib/tap` is not a separate mount. | |
| req-tap-ami-data-volume-2 | Layout Fixed | Proposed | Every container state path in the table is a bind mount of its row's directory, and no state path is a named volume in the engine's store. | |
| req-tap-ami-data-volume-3 | Encrypted | Proposed | The Terraform module creates the data volume encrypted with the installation's KMS key and refuses a customer-supplied unencrypted volume. | |

### First Boot Mints Everything
----
RID: `req-tap-ami-first-boot`

Status: `Proposed`

Nothing the box is built from holds a credential of any kind: not the stock image, the user-data, the
deploy repository, the environment repository, the Terraform plan or state, or the pipeline's logs. No
password (hashed or not), no private key, no SSH authorized key, no token, no AWS access key. That is
TAP's rule ([`req-tap-bake-installation-identity`](spec-tap-baked-instance.md#identity-belongs-to-the-installation):
nothing installation-specific is baked), applied to every input of this deployment.

First boot is the user-data bootstrap running the playbook locally
([`req-tap-ami-host-config`](#configured-on-the-host-by-ansible)), in this order, each step recorded in
the update journal on the data volume:

1. **Validate the declaration.** Undeclared or invalid: stop here.
2. **Prepare the data volume.** Format it only when it carries no filesystem at all; a volume with a
   filesystem but no TAP layout is refused, never formatted.
3. **Install the host's pieces**: the engine, Compose, `aws-secrets-source`, the host tools and the
   agents for the declared channels, each pinned by the deploy release; and pull the release's images
   by digest from the declared registry.
4. **Start the scoped container-credentials service**
   ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)), so a private record's token
   can be resolved in memory by the fetch that follows.
5. **Fetch and verify the boot record**, keep it in `box/boot/`, and write the pointer envelopes its
   `secrets` section names ([`req-tap-ami-boot-record`](#booting-a-customer-record)).
6. **Generate the bootstrap database password** from the kernel's CSPRNG into a root-only file on the
   data volume. The reference compose's constant `bootstrap-replaced-at-first-start` never appears on
   the box. The initializer re-keys the database away from it on its first run, as it does today
   (`req-tap-bake-installation-identity-1`), and the file is then emptied.
7. **Obtain the TLS certificate** for the declared mode ([`req-tap-ami-tls`](#tls-modes)). The box
   does not serve TAP over plain HTTP while it waits.
8. **Start the stack**, with `TAP_FIRST_ADMIN_LINK=none` (Issue# 1486 - tap). Pre-boot installs the record's plugins, then the `web` container's start runs the initializer
   (`python -m tap.initialize run`, `docker/entrypoint.sh`), which activates the installation: a new
   grid id, `SECRET_KEY` and role passwords, each minted from `secrets` and written to
   `installation/` (`tap/initialize.py`). Boot then runs under the installation lock.
9. **Issue no first-admin link.** With an identity provider declared, the first admin signs in through
   it ([`req-tap-ami-idp`](#identity-provider-at-first-boot)); without one, the link is minted on request,
   as [`req-tap-ami-first-admin`](#the-first-admin-link-never-reaches-a-log).

The instance id is never the trigger for minting. A replacement instance given the same data volume
finds an activated installation and mints nothing
([`req-tap-bake-installation-identity`](spec-tap-baked-instance.md#identity-belongs-to-the-installation)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-first-boot-1 | No Credential In What Builds The Box | Proposed | The credential-pattern scanner and a search for private keys, `authorized_keys` content and password hashes over the rendered user-data, the Terraform plan and state, the deploy and environment repositories and the pipeline run's logs find nothing. | Run in the sandbox end-to-end; the scanner is a backstop, not a proof |
| req-tap-ami-first-boot-2 | Two Boxes Share Nothing | Proposed | Two boxes applied from one deploy release have different bootstrap passwords, `SECRET_KEY`s, role passwords and grid ids. | Extends `req-tap-bake-installation-identity-2` to this deployment |
| req-tap-ami-first-boot-3 | Bootstrap Retired | Proposed | After first boot completes, the bootstrap password no longer authenticates to Postgres and its file is empty. | |
| req-tap-ami-first-boot-4 | Replacement Mints Nothing | Proposed | A new instance attached to an activated data volume starts with the existing grid id and secrets, and its initializer reports `skipped` or `finish`, never `activated`. | |
| req-tap-ami-first-boot-5 | Never Formats Data | Proposed | First boot refuses a data volume that has a filesystem without the TAP layout, and does not format it. | |
| req-tap-ami-first-boot-6 | Credentials Before Fetch | Proposed | On a box whose record lives in a private repository, the journal shows the container-credentials service started before the record fetch, and the fetch succeeds with no token written to disk. | |
| req-tap-ami-first-boot-7 | Does Useful Work And Survives A Reboot | Proposed | After first boot, a collector that needs no customer credentials collects a small source, the result shows on a page, the host is rebooted, and afterwards the grid id and the collected result are unchanged. | Part of X1 (ruled 2026-12-03) |

### The First Admin Link Never Reaches A Log
----
RID: `req-tap-ami-first-admin`

Status: `Proposed`

Today the initializer's Finish prints a one-time admin enrolment link to stdout on first activation,
valid for an hour (`tap/initialize.py`, `[i1a6]`). The reference compose tells the user to read it with
`docker compose logs web`. On a laptop that is fine. On the box, stdout is shipped to CloudWatch Logs
or a SIEM ([`req-tap-ami-logs`](#structured-logs-leave-the-box)), so the link, which is a bearer
credential for the first admin, would be copied into systems many people read.

On the box the initializer issues **no** link on its own: the box declares `TAP_FIRST_ADMIN_LINK=none`
(Issue# 1486 - tap). The first admin's link is minted by the allow-listed
`TAP-EnrollFirstAdmin` operation (`deploy enroll-admin`), a play that runs `manage.py enroll_admin
--email <declared first_admin> --if-admin-exists refuse --print-token` inside `web`, captures that
command's output inside the play with Ansible's `no_log` (never passing it to the pipeline's output or to
any log), and writes the link into one Secrets Manager secret,
`tap/<installation>/first-admin-link`, encrypted with the installation's key. The secret's resource
policy lets only the operator role read it ([`req-tap-ami-iam`](#narrow-roles)).

The link never appears in the operation's output. A pipeline run's log is kept and readable by anyone
with read access to the repository's runs, and Ansible prints a task's result unless told not to. So the
play prints only the secret's name, and the operator reads the link with `GetSecretValue`. The box deletes the secret, with no recovery window, when the invitation is used or
expires, whichever comes first. The link still expires as it does today. The instance profile gets
create, put and delete rights on that one secret name and nothing else in Secrets Manager.

**First admin only.** The document mints the *first* admin, and nothing after. Today `enroll_admin`
only warns when an active human admin already exists and mints anyway
(`tap_auth/management/commands/enroll_admin.py:241-263`), which on a laptop is a deliberate
additional-admin mint by whoever holds `manage.py`. On the box that would let the operator role, an
infrastructure role, mint application administrators at will. So `TAP-EnrollFirstAdmin` refuses once
any active human admin exists, before minting anything: it passes `--if-admin-exists refuse`, which
core now requires every mint to declare (`req-tap-auth-passkey-genesis-5`, Issue# 1484 - tap). Further admins are invited inside TAP by an
admin. Recovering a box whose every admin is lost is a break-glass act: the break-glass operator's logged
shell session ([`req-tap-ami-access`](#declared-access-channels)) runs `enroll_admin --if-admin-exists add` itself,
since an admin whose passkey is lost is still an active admin.

This needs two changes in core: a declared way to tell the initializer not to issue the link
(`TAP_FIRST_ADMIN_LINK`, required on every host, in review as Issue# 1486 - tap), and an
`enroll_admin` mode that refuses, rather than warns, when an active human admin exists, which the
operation always uses (built: `--if-admin-exists refuse`, `req-tap-auth-passkey-genesis-5`).

The passkey that the first admin enrols is bound to the declared `hostname` as its relying-party ID.
Changing the hostname later orphans every passkey, so the declaration's `hostname` is a field the box
refuses to change once a passkey exists ([`req-tap-ami-declaration`](#the-box-declaration)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-first-admin-1 | Not In The Log | Proposed | After first boot, no enrolment token appears in the container log, the journal, or any shipped log destination. | Search for the token's shape |
| req-tap-ami-first-admin-2 | Minted On Request | Proposed | Running `TAP-EnrollFirstAdmin` returns one link, for the declared email, and the link enrols a passkey on the declared hostname. | |
| req-tap-ami-first-admin-3 | Not In The Pipeline's Output | Proposed | After `TAP-EnrollFirstAdmin` runs, the pipeline run's log, at any verbosity, contains no part of the link. | Run once with `-vvv` |
| req-tap-ami-first-admin-5 | Secret Removed | Proposed | Once the invitation is used, or its expiry passes, the `first-admin-link` secret no longer exists. | |
| req-tap-ami-first-admin-6 | Read By Operator Only | Proposed | A principal other than the operator role is refused `GetSecretValue` on the `first-admin-link` secret. | Policy simulator |
| req-tap-ami-first-admin-7 | First Admin Only | Proposed | Once an active human admin exists, `TAP-EnrollFirstAdmin` refuses before minting, no `first-admin-link` secret is created, and the refusal names the break-glass recovery path. | |
| req-tap-ami-first-admin-4 | Hostname Locked | Proposed | An apply refuses a changed `hostname` on an installation that has any enrolled passkey, naming the consequence. | |

### Identity Provider At First Boot
----
RID: `req-tap-ami-idp`

Status: `Proposed`

The box boots ready for people to sign in through the customer's identity provider, with no step after
boot (ruled 2026-12-03). The boot record's `auth` section declares one `openid_connect` provider: allauth's
stock OpenID Connect app, configured, not TAP code (Issue# 1513 - tap). Its entry names:

- `server_url`, the IdP's issuer, required, with no default;
- `domain_source` (`hd` or `email`), required whenever `allowed_domains` is set, with `email_verified`
  mandatory either way;
- `groups_claim`, the claim that carries group membership, required whenever `required_groups` or
  `group_roles` is set (Issue# 1514 - tap);
- `required_groups` (a login needs at least one) and `group_roles` (IdP group to human-assignable TAP
  roles, re-evaluated at every login, so a group removal removes the role at the next sign-in);
- `initial_admins`, add-only, as the first-admin and break-glass path.

The client credential is a Secrets Manager pointer in the record's `secrets` section
([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)), filled by the operator. The
Terraform module outputs the exact redirect URI to register at the IdP, derived from the declared
`hostname`, and the IdP's host joins the declared egress allow-list
([`req-tap-ami-network`](#ingress-egress-and-strict-egress)). The provider's boot self-test runs with
`critical_for_boot`, so a misconfigured IdP stops boot rather than the first login.

**Okta first.** X1 is proved against an Okta Workforce Identity org (ruled 2026-12-03): the customer's
recipe is an OIDC web application with the printed redirect URI, user or group assignments, and a groups
claim. The pipeline's unattended sign-in uses a dedicated test user whose password is a CI secret and
whose MFA is exempted by an Okta policy for that user only. A Cognito user pool, which each run can
create and destroy, is added for ongoing CI only after Okta is demonstrated.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-idp-1 | Signs In Through The IdP | Proposed | On a fresh box whose record declares the provider, a user in `initial_admins` (or a mapped admin group) signs in through the IdP and lands as an admin, with no step after boot. | Okta first |
| req-tap-ami-idp-2 | Redirect URI Printed | Proposed | The module's output names the redirect URI, and it is the one allauth expects for the declared hostname and provider id. | |
| req-tap-ami-idp-3 | Bad IdP Stops Boot | Proposed | A record whose `server_url` does not answer discovery, or whose client credential is missing, stops boot with the provider named. | |
| req-tap-ami-idp-4 | Group Removal Takes Effect | Proposed | Removing the test user from the mapped admin group in the IdP removes the admin role at that user's next sign-in. | |

### Declared Access Channels
----
RID: `req-tap-ami-access`

Status: `Proposed`

How the pipeline and people reach the box is a declared list, `access.channels`, drawn from `ssm`,
`ssh` and `teleport`, with no default (ruled 2026-12-03). At least one is required, several may be
enabled together (a common pair is `teleport` for people and `ssm` for the pipeline), and each refuses
to apply without its settings. **All three are SSH**: Ansible and a break-glass shell use one connection
type, and only the proxy in front of it differs (ruled 2026-12-03):

| Channel | How SSH reaches the box | Keys | Box side | Needs |
| --- | --- | --- | --- | --- |
| `ssm` | Tunnelled through Session Manager with `AWS-StartSSHSession` as the SSH `ProxyCommand` | A public key pushed per run through EC2 Instance Connect, valid for 60 seconds | sshd listening on localhost only; the SSM agent; no security-group rule for 22 | IAM only: `ssm:StartSession` on the document and the instance, `ec2-instance-connect:SendSSHPublicKey`; no network path from the runner |
| `ssh` | Direct to port 22 | Short-lived certificates signed by a declared user CA (`TrustedUserCAKeys`), or declared authorized keys; passwords off | sshd on 22, open only to declared source CIDRs | A runner or bastion inside the network: a hosted runner cannot reach an internal box |
| `teleport` | Through the customer's Teleport proxy, with the SSH configuration Machine ID (`tbot`) writes | Short-lived certificates from the cluster; the pipeline's `tbot` joins through Teleport's GitHub OIDC join method | A pinned Teleport agent, checked against its hash, joining with the IAM join method (no static join token), carrying declared labels; sshd stays off, since Teleport brings its own SSH service | The proxy address, the join token's name, the agent version and the labels |

Nothing is reachable on TCP 22 from outside the box unless `ssh` is declared. The Teleport path is built
from Teleport's own documentation and proved in the field later (ruled 2026-12-03).

**What runs over a channel.** The pipeline runs only the deploy repository's allow-listed operations,
each a play in the playbook behind one CLI subcommand
([`req-tap-ami-pipeline`](#driven-by-a-pipeline)). The set is:

| Operation | CLI | Does | Changes state |
| --- | --- | --- | --- |
| `TAP-Status` | `deploy status` | Declaration validity, running release, container states, `manage.py health --set readiness --json`, last backup and restore test | No |
| `TAP-Preflight` | `deploy preflight` | The boot record's collector and secret preflight | No |
| `TAP-EnrollFirstAdmin` | `deploy enroll-admin` | [`req-tap-ami-first-admin`](#the-first-admin-link-never-reaches-a-log) | Mints one invitation, only while no admin exists |
| `TAP-Apply` | `deploy apply` | Apply a reviewed declaration change ([`req-tap-ami-declaration`](#the-box-declaration)) | Yes |
| `TAP-BackupNow` | `deploy backup` | [`req-tap-ami-backup`](#a-local-dump-and-locked-snapshots) | Writes a dump and starts a snapshot |
| `TAP-Update` | `deploy update-tap` | [`req-tap-ami-app-update`](#updating-tap-on-the-box) | Yes |
| `TAP-UpdateDatabase` | `deploy update-db` | [`req-tap-ami-db-update`](#updating-the-database-container) | Yes |
| `TAP-UpdateHost` | `deploy update-host` | [`req-tap-ami-os-update`](#updating-the-host): patches in the window, or a move to a newer release version the release index lists | Yes |
| `TAP-GrowVolume` | `deploy grow-volume` | [`req-tap-ami-sizing`](#sizing-and-vertical-scaling): grow the data volume's filesystem after an EBS resize | Yes |
| `TAP-InstallCertificate` | `deploy install-certificate` | [`req-tap-ami-tls`](#tls-modes) | Yes |
| `TAP-Restart` | `deploy restart` | Restart the stack through its systemd unit | Yes |
| `TAP-Replace` | `deploy replace` | [`req-tap-ami-replacement`](#replacing-the-instance): move the installation to a new instance through reviewed applies | Yes |
| `TAP-RestoreTest` | `deploy restore-test` | [`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule): restore into a scratch box and record the result | Creates and destroys a scratch box; never touches the installation |

Each operation's parameters are typed and pattern-checked by the CLI before a play runs; none accepts
a free-form command. The table is the complete set: a requirement that needs another operation adds it
here. State-changing operations run only behind the pipeline's approval gate.

**What is recorded, honestly (Codex review; ruled 2026-12-03).** Session Manager cannot transcribe an
SSH session tunnelled through it: it carries encrypted bytes. So the `ssm` channel's guarantee for
automation is narrower: Session Manager records each session's start, end and principal, and the play's
own output is kept in the pipeline run's log. No transcript of the SSH payload is promised.

**A shell for a person** is break-glass only: a separate role or Teleport role, assumed through a
logged path the customer controls (for example MFA and a ticket). On an `ssm` box it is a **native**
Session Manager shell (not SSH), whose transcript Session Manager does record, to CloudWatch Logs with
KMS session encryption. A deployment that needs audited interactive sessions beyond that uses the
`teleport` channel, which records sessions. An `ssh` session's authentication lands in the journal,
which ships with the host's logs.

**Port forwarding** to the TLS edge, for a box with no route from the user's network, is a diagnostic
road: a passkey enrolled through it is bound to `localhost`, not to the declared hostname.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-access-1 | Nothing On 22 Unless Declared | Proposed | On a box without `ssh` declared, a port scan from outside the instance finds nothing on TCP 22, and sshd (where the `ssm` channel runs it) listens on loopback only. | |
| req-tap-ami-access-2 | Shell Only For Pipeline And Break-Glass | Proposed | Only the pipeline's apply role and the break-glass role may start a session or push a key to the box; every other role the module or account set-up creates is denied `ssm:StartSession` and `ec2-instance-connect:SendSSHPublicKey` on it. | IAM policy simulator |
| req-tap-ami-access-3 | Typed Parameters | Proposed | Every operation's parameters carry a pattern or an allowed list; a parameter containing a shell metacharacter is rejected by the CLI before any play runs. | |
| req-tap-ami-access-4 | Sessions Logged | Proposed | A native Session Manager break-glass shell's transcript (`ssm`) or a recording (`teleport`) lands in the declared destination; an SSH-over-SSM automation session's start, end and principal are recorded and its play output is in the run log; an `ssh` login's authentication record reaches the shipped logs. | No transcript is claimed for SSH over SSM |
| req-tap-ami-access-5 | Table Is The CLI | Proposed | The CLI's state-changing subcommands are exactly the operations in this table. | A test compares the CLI with the table |
| req-tap-ami-access-6 | Channel Declared | Proposed | A declaration without `access.channels`, with an unknown channel, or with a channel missing its settings is refused, naming what is missing. | |
| req-tap-ami-access-7 | No Standing Key | Proposed | On an `ssm` or `teleport` box, no `authorized_keys` entry persists after a pipeline run, and a key pushed through Instance Connect stops working after its validity. | |

### Narrow Roles
----
RID: `req-tap-ami-iam`

Status: `Proposed`

The module and the environment's account set-up create these principals, each scoped by the box's
tags and its installation's resources:

| Principal | Holds | Never holds |
| --- | --- | --- |
| **Instance profile** | SSM core where the `ssm` channel is declared; write to its own log groups; `kms:GenerateDataKey`/`Decrypt` on the installation's key; ECR pull on the release's repositories when `image_registry` is ECR, or `GetSecretValue` on the one registry-credential name otherwise; for the ACM mode, `acm:ExportCertificate` on its one certificate; for the Route 53 mode, change rights on its one record; create, put and delete on the one `first-admin-link` secret ([`req-tap-ami-first-admin`](#the-first-admin-link-never-reaches-a-log)) | `ec2:CreateSnapshot`, `ec2:DeleteSnapshot` or any backup API, IAM, `GetSecretValue` on anything else |
| **Pipeline plan role** | Read everything the module manages, for `plan` and `drift`; trusted only by the declared OIDC subject | Any write |
| **Pipeline apply role** | Create and change the module's resources; `ssm:StartSession` with `AWS-StartSSHSession` and `ec2-instance-connect:SendSSHPublicKey` on instances tagged with this installation; trusted only by the declared OIDC subject on the protected environment | `GetSecretValue` on any secret, delete on recovery points, KMS key policy changes |
| **Break-glass role** | Start a session to the box over a declared channel, which carries `sudo`; assumed only through a separate, logged path the customer controls | Anything else; it is not used for routine operation |
| **App secrets role** | `secretsmanager:GetSecretValue` on the declared prefix, and nothing else; assumed only by the host's container-credentials service, which the instance profile may `sts:AssumeRole` into ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)) | Every other AWS action, including any write and the `first-admin-link` secret |
| **Restore-test profile** | The scratch box's instance profile ([`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule)): SSM core for the pipeline's channel, and image pulls from the declared registry | CloudWatch Logs write, any Secrets Manager secret, any snapshot or backup API |
| **Agent role** | Read logs, metrics, alarms, backup and restore-test results, `secretsmanager:DescribeSecret` | `GetSecretValue`, starting a session, running an operation that changes state ([`req-tap-ami-agent`](#agent-operation)) |

Snapshot rights sit with AWS Backup's own service role, not the instance, so a compromised `web`
container (which can reach IMDS when [`req-tap-ami-imds`](#imdsv2-only-hop-limit-declared) allows it)
cannot delete or replace the installation's backups, and Vault Lock stops the pipeline's roles deleting
them too ([`req-tap-ami-backup-retention`](#retention-and-copies)).

Nothing in this deployment asks for an AWS access key, and no TAP plugin on the box is configured with
a long-lived key when a role would do. A plugin that calls AWS keeps its credential in its own secret,
per the standing rule, and obtains AWS credentials by role.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-iam-1 | Instance Cannot Delete Backups | Proposed | The instance profile is denied `ec2:DeleteSnapshot`, `ec2:CreateSnapshot` and `backup:*`. | Policy simulator |
| req-tap-ami-iam-2 | Agent Reads No Secret | Proposed | The agent role is denied `secretsmanager:GetSecretValue` and `ssm:GetParameter` with decryption on every resource. | |
| req-tap-ami-iam-3 | Tag Scoped | Proposed | The pipeline apply role cannot start a session to, push a key to, or attach a volume on an instance not tagged with its installation. | |
| req-tap-ami-iam-4 | Shell Only By Break-Glass | Retired | Retired 2026-12-03: the pipeline's apply role now holds a session by design; `req-tap-ami-access-2` states the rule. | |
| req-tap-ami-iam-5 | Updates Only Through Runbooks | Retired | Retired 2026-12-03 with SSM Automation; updates run only behind the pipeline's gate (`req-tap-ami-pipeline-3`). | |
| req-tap-ami-iam-6 | Instance Cannot Write The Journal | Retired | Retired 2026-12-03 with the backup bucket; the journal's off-volume copy is on the root volume and in the pipeline run (`req-tap-ami-app-update`). | |
| req-tap-ami-iam-7 | Pipeline Roles Federated | Proposed | The plan and apply roles trust only the declared OIDC subject, and the apply role only from the protected environment; the plan role is denied every write. | Policy simulator |

### IMDSv2 Only, Hop Limit Declared
----
RID: `req-tap-ami-imds`

Status: `Proposed`

The module launches the instance with `http_tokens = required`, so it requires session tokens. A hop
limit of 2 lets a process inside a bridge-networked container reach the metadata service and act as the
instance profile.

Whether TAP's containers may do that is a declared choice, `imds.containers`, and the module sets
the instance's hop limit from it:

- `denied`: hop limit 1. Only host processes (the SSM or Teleport agent, the CloudWatch agent, the
  container engine's `awslogs` driver, the host tools) hold the instance's credentials. TAP inside `web` reads its
  secrets with the scoped app secrets role from the container-credentials service
  ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only)), and a plugin that needs other
  AWS credentials cannot get them from the instance.
- `allowed`: hop limit 2. Processes in `web` act as the instance profile. This is what the
  allow-listed `aws-secrets-source` distribution's ambient authentication expects
  ([`req-tap-plugin-depres-bootstrap`](spec-tap-plugin-dependency-resolution.md)), and what an AWS
  collector plugin needs to assume its own role.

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
| req-tap-ami-imds-1 | Tokens Required | Proposed | An IMDSv1 request from the host or from `web` gets no credentials. | |
| req-tap-ami-imds-2 | Denied Means Denied | Proposed | With `imds.containers: denied`, a token request from inside `web` fails. | |
| req-tap-ami-imds-3 | Matches The Declaration | Proposed | `TAP-Status` reports the instance's actual hop limit and fails when it differs from the declaration. | |
| req-tap-ami-imds-4 | Denied Refuses Host Networking | Proposed | A box declared `imds.containers: denied` whose runtime definition puts any container on host networking refuses to start, naming the container; on a running box, a token request from every container fails. | |

### Encrypted With The Customer's Key
----
RID: `req-tap-ami-kms`

Status: `Proposed`

One customer-managed KMS key per installation (created by the module, or the customer's existing key
by ARN) encrypts the data volume, the root volume, every snapshot of either, the log groups, the AWS
Backup vault, the session logs and the box's own Secrets Manager entries. A customer-managed key is
also what cross-account copies of EBS snapshots require
([`req-tap-ami-backup-retention`](#retention-and-copies)). The stock image's own snapshot is AWS's and
holds nothing of the customer's; the module encrypts the root volume at launch with the installation's
key.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-kms-1 | Everything Keyed | Proposed | After apply, every EBS volume, snapshot, log group, secret and vault the module made reports the installation's key. | AWS Config rule or a CI check |
| req-tap-ami-kms-2 | Key Policy Narrow | Proposed | The key policy lets the instance profile use the key only through EBS, Logs, SSM and Secrets Manager, by `kms:ViaService`. | |

### Ingress, Egress And Strict Egress
----
RID: `req-tap-ami-network`

Status: `Proposed`

**Ingress.** The security group allows TCP 443 from the declared CIDRs or prefix lists, TCP 80 only
when the TLS mode is ACME HTTP-01 (where port 80 answers the challenge and redirects everything else
to HTTPS), and TCP 22 only from the `ssh` channel's declared source CIDRs when that channel is
declared ([`req-tap-ami-access`](#declared-access-channels)). Nothing else. The box can sit in a private subnet with no public address; then its
hostname resolves in the customer's private DNS. In `external-terminator` mode the box's 443 is open
only to the terminator's security group (the module's ALB, or the customer's own), never to an
address range of users.

**Egress.** Every outbound destination has a declared reason. The box's own needs are fixed: the SSM,
EC2 messages, SSM messages (for the `ssm` channel), EC2 Instance Connect, CloudWatch Logs, CloudWatch,
KMS, STS and Secrets Manager endpoints, the Amazon Linux package repositories (or a mirror) for OS
updates, the declared image registry, the deploy repository's git host (for first boot's
`ansible-pull`), the Teleport proxy for the `teleport` channel, by TLS mode the ACME directory or ACM,
and the boot record's sources: its own git host and the git hosts and package index its plugins install
from at boot ([`req-tap-ami-boot-record`](#booting-a-customer-record)). An ECR registry serves image
layers from AWS-owned S3; that is AWS's storage behind ECR, not a bucket this deployment creates or
holds. TAP's
needs are its plugins': a collector reaches the systems it collects from. Core ships no transports, so
egress is a property of the record's plugins, and each plugin declares its outbound destinations
(hosts, or a pattern with a reason) in its manifest. The release manifest
([`req-tap-ami-release`](#one-release-one-manifest)) carries the union, and the usage instructions
print it, because Marketplace requires external connections to be disclosed.

**Strict egress** (`egress.mode: strict`) is the mode for a buyer whose boundary forbids open outbound
traffic. It belongs to the later baked-product-image road: a box booting a customer record pulls that
record's plugins from the internet ([`req-tap-ami-boot-record`](#booting-a-customer-record)), which strict
egress forbids. The module then creates VPC interface endpoints for each AWS service the box uses (and
the S3 gateway endpoint that ECR's layers and the Amazon Linux repositories are served through, scoped to
AWS's buckets), no NAT route, and a security group whose egress rules list only those endpoints and the
plugin destinations the customer approves. Images come from the customer's ECR mirror
([`req-tap-ami-registry`](#images-from-a-declared-registry)). Whether the gateway endpoint reaches the
Amazon Linux repositories with a bucket-scoped policy is unverified and is checked in the build (see
Development).

The declaration this needs is already specified and not built:
[`req-tap-plugin-manifest-capability-declaration`](../tap_plugins/specs/spec-tap-plugin-manifest-v0.md#capability-declaration-binaries-and-network)
(Backlog, tap#859) has plugins declare network destinations by IP or hostname, as an artifact an
operator who does not trust TAP's runtime can enforce from outside. A security group is exactly such
an outside enforcer, limited to addresses; hostname rules need an egress proxy, which that spec also
names. This spec is a consumer of that requirement, and it moves from Backlog to critical path for
strict egress. Until it lands, the release manifest's list is written by hand from each plugin's
documentation and says so.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-network-1 | One Port In | Proposed | A port scan from outside the security group finds only 443, 80 only in the HTTP-01 mode, and 22 only with the `ssh` channel declared, from its declared sources. | |
| req-tap-ami-network-2 | Egress Disclosed | Proposed | Every release manifest lists the box's fixed egress and each plugin's declared destinations, and the usage instructions print the same list. | |
| req-tap-ami-network-3 | Strict Works | Proposed | A box in strict mode, in a subnet with no NAT and no internet gateway, reaches signed-in, ships logs, takes a backup and passes a restore test. | |

### TLS Modes
----
RID: `req-tap-ami-tls`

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
| `external-terminator` | A load balancer in front of the box terminates TLS and forwards to it over a declared backend hop: an internal ALB the Terraform module creates with an ACM certificate (`tls.terminator: terraform-alb`), or the customer's own (`customer`) | ACM's, on the ALB, for `terraform-alb`; the customer's otherwise | The terminator's security group, which becomes the only allowed ingress and the only trusted proxy; a declared `tls.terminator` and `tls.backend` | The recommended way in for internal boxes (`terraform-alb`), and customers who already front everything with their own load balancer |

The brief that commissioned this spec assumed ACM certificates cannot reach an instance without an
ALB, NLB or CloudFront. That was true until 2025-06-17. ACM now issues **exportable** public
certificates: the export flag is set at request time, `ExportCertificate` returns the certificate,
chain and a passphrase-encrypted PKCS#8 key, and the feature is offered in GovCloud (US). Exported
certificates are not renewed onto the instance: ACM renews, and the box must export again. ACM for
Nitro Enclaves remains the other road to an ACM key on an instance, but it rewrites a host nginx or
Apache configuration and does not fit a terminator that runs in a container. Sources are in
Development.

**The recommended way in: an internal ALB (ruled 2026-12-02).** For a box on an internal VPC, the
Terraform module creates an internal-scheme ALB in two of the customer's subnets, with an HTTPS listener
holding an ACM certificate: a public certificate validated by one DNS record under a domain the
customer controls, or one issued by the customer's AWS Private CA. Nothing is exported and nothing is
installed on the box; ACM renews the certificate on the ALB. The hostname's alias to the ALB lives in a
Route 53 private hosted zone attached to the VPC, so it resolves only inside it. The listener uses an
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
  ([`req-tap-ami-boundary`](#authorization-boundary-documentation)).

**The ALB's health check.** An ALB target health check needs an unauthenticated path that returns
200. `tap-nginx` answers a fixed path itself, from its own configuration, and never forwards it to
TAP, so TAP gains no unauthenticated route ([`req-tap-health-exposure`](spec-tap-health-v0.md#tiered-exposure-and-projections)).
It says only that `tap-nginx` is up. TAP's own health stays the host probe's
([`req-tap-ami-health-metrics`](#health-metrics-and-alarms)). With one target, an ALB whose target is
unhealthy fails open and routes to it anyway, so nothing more is needed.

**No public DNS.** A box with no public name uses `terraform-alb` with a public name in a private
zone or a Private CA certificate, `private-ca`, `customer-supplied`, or
`acme-dns-01-route53` with a public zone that holds only the TXT record. A box reachable only through
port forwarding is a diagnostic road, not a TLS mode ([`req-tap-ami-access`](#declared-access-channels)).

**ACME is an outbound dependency.** The ACME modes need the CA's directory reachable, which strict
egress must then allow by name. Let's Encrypt's certificate lifetimes are shrinking (the default
profile moves to 64 days on 2027-02-10 and 45 days on 2028-02-16), so renewal must be automatic and
watched ([`req-tap-ami-tls-renewal`](#renewal-is-watched)), never a calendar task. The ACME client is a
shell client inside the edge image (ruled 2026-12-02, D2). It uses the image's own `openssl` for every
key, signature and TLS connection, so it adds no crypto provider. The specific client is named in the
build PR, and as a new dependency it needs approval by name there.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-tls-1 | Mode Required | Proposed | A declaration without `tls.mode`, or with a mode whose parameters are incomplete, is refused, naming what is missing. | |
| req-tap-ami-tls-2 | No Plain HTTP Service | Proposed | TAP is not reachable over plain HTTP, except on the backend port of an `external-terminator` box declared `plaintext-in-vpc`; port 80, when open, answers only ACME challenges and redirects. | |
| req-tap-ami-tls-7 | Backend Hop Declared | Proposed | An `external-terminator` declaration without `tls.terminator` or `tls.backend` is refused; with `plaintext-in-vpc`, the backend port's ingress names only the terminator's security group, and an address-range rule is refused. | |
| req-tap-ami-tls-8 | Self-Issued Only Behind The ALB | Proposed | `tls.backend: tls-self-issued` is refused unless `tls.terminator` is `terraform-alb`; with it, the box's 443 accepts connections only from the ALB's security group, and the backend certificate changes at every `tap-nginx` start. | |
| req-tap-ami-tls-9 | Health Path Stays In nginx | Proposed | The ALB's health-check path is answered by `tap-nginx` with 200 while it runs, reaches no TAP process, and returns nothing about TAP. | Keeps `req-tap-health-exposure-4` intact |
| req-tap-ami-tls-10 | Terraform ALB End To End | Proposed | A box applied by the module with `terraform-alb` serves the declared hostname through the internal ALB with its ACM certificate, and a passkey enrols on it: with a public ACM certificate, a stock browser trusts it with no root installed; with a Private CA certificate, a browser with that CA's root installed trusts it. | One case per certificate source; the public case is the X1 target of the build |
| req-tap-ami-tls-3 | Each Mode End To End | Proposed | For each mode, a box launched in CI serves a certificate for the declared hostname that a stock client trusts (the private CA's root installed for `private-ca`). | One case per mode; `acme-*` against a staging CA |
| req-tap-ami-tls-4 | Export Passphrase Ephemeral | Proposed | In the ACM modes, the export passphrase is generated per export and is not present on disk or in any log after the key is installed. | |
| req-tap-ami-tls-5 | Key Not Readable By TAP | Proposed | The TLS private key is readable by the terminator only; the `web` container has no mount that contains it. | |
| req-tap-ami-tls-6 | Trusted Proxy Derived | Proposed | `TAP_SECURE_PROXY_SSL_HEADER`, `CSRF_TRUSTED_ORIGINS`, `ALLOWED_HOSTS` and `TAP_PASSKEY_ORIGIN` are derived from the declaration's `hostname` and mode, and gunicorn trusts forwarded headers only from the terminator. | The one-source-of-truth fix tap#503 asks for |

### The TLS Edge (`tap-nginx`)
----
RID: `req-tap-ami-tls-edge`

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
with and without an ALB. `req-tap-ami-tls-edge-3` is run through the ALB with and without `tap-nginx`,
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

The TLS policy is fixed by the edge, not by each mode: TLS 1.2 and 1.3 only, FIPS-approved suites
only when `fips` is declared, and the policy printed by `TAP-Status`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-tls-edge-1 | Gunicorn Not Exposed | Proposed | gunicorn's port is reachable only from the edge. | |
| req-tap-ami-tls-edge-2 | Provider Accounted | Proposed | The edge's crypto provider appears in the box's crypto inventory with its validation status, and in FIPS mode a non-approved suite offered by a client is refused. | Executes a handshake and observes the refusal, per `spec-fips.md` |
| req-tap-ami-tls-edge-3 | Slow Client Bounded | Proposed | A client that sends headers one byte per second, and one that sends a request body one byte per second, does not hold a gunicorn worker. | Run direct and through the ALB, with and without `tap-nginx`; record all four |
| req-tap-ami-tls-edge-4 | HSTS And Redirect | Proposed | Responses carry HSTS, and a plain HTTP request is redirected to HTTPS. | |
| req-tap-ami-tls-edge-5 | Edge Built Like Web | Proposed | `tap-nginx` is built from the same base digest, `ossl-builder` stage and activation script as `tap-web`; its SBOM lists nginx and the ACME client, and its crypto-BOM finds no provider other than the FIPS module and OpenSSL's own. | A test over the Dockerfiles, plus the crypto-BOM gate |

### Renewal Is Watched
----
RID: `req-tap-ami-tls-renewal`

Status: `Proposed`

Every mode has a renewal path (the table in [`req-tap-ami-tls`](#tls-modes)) and every mode is watched
the same way: a host probe reads the certificate actually served at the declared hostname and
publishes its days to expiry as a metric. In `external-terminator` that is the terminator's
certificate (the ALB's ACM certificate for `terraform-alb`), reached through the terminator. The probe
also reads the box's own edge certificate wherever the box serves TLS, which includes an
`external-terminator` box declared `tls.backend: tls`. A `plaintext-in-vpc` backend has no certificate
on the box, and a `tls-self-issued` one is re-minted at every start and checked by no one, so for both
the probe checks only that the backend port answers. An alarm fires when it falls below a declared threshold, and a second alarm
fires when a renewal attempt fails. The threshold and the renewal schedule are declared values; they
depend on the issuing CA's lifetime, which is moving (45-day Let's Encrypt certificates by 2028, 198
days for ACM exportable certificates), and are [open decision D7](#open-decisions).

A renewed certificate is installed by reloading the edge, never by restarting `web`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-tls-renewal-1 | Served, Not Stored | Proposed | Each expiry metric is read from a certificate presented over the network (at the declared hostname, and on the box's edge where it serves TLS), never from a file on disk; a `plaintext-in-vpc` box publishes the hostname's metric and a backend reachability metric only. | A stale file must not look healthy |
| req-tap-ami-tls-renewal-2 | Expiry Alarmed | Proposed | With a certificate inside the declared threshold, the expiry alarm is in ALARM. | |
| req-tap-ami-tls-renewal-3 | Reload Not Restart | Proposed | Installing a renewed certificate drops no in-flight request and does not restart `web`. | |
| req-tap-ami-tls-renewal-4 | ACM Renewal Applied | Proposed | In the ACM modes, an ACM renewal event leads to the new certificate being served within the declared window, with no step beyond the pipeline's approval. | |

### Structured Logs Leave The Box
----
RID: `req-tap-ami-logs`

Status: `Proposed`

**What TAP writes.** As built, every TAP log record goes through one `console` handler to stderr as a
text line, through the scrubbing formatter that masks registered secret values
(`tap/logging.py:305-314`, `tap/secret_masker.py`). The record is already a structured object with
fixed fields: `v`, `ts`, `level`, `site`, optional `entity_id` and `task_result_id`, and `message`,
`message_code`, `message_data` ([`req-tap-logging-message-object`](spec-tap-logging.md#structured-message-object)).
A JSON rendering of that object is specified as an additive second formatter and not built
([`req-tap-logging-format-6`](spec-tap-logging.md#object-rendering)).

**What the box needs from core.** One lever, declared and never inferred: the `console` handler renders
either the text line or the JSON object. The box always sets JSON. The JSON object is exactly the
message object plus the logger name (the derived callsite path) and nothing else, it passes through
the same scrubbing formatter, and its schema is published with the logging spec so a consumer can
validate it. This is the logging spec's own plan, built; it is not a second log system. The reserved
signals (`FLAW`, `ABORT`, `CONCERN`) arrive as `message_code` values with their fixed `message_data`
payloads ([`req-tap-logging-reserved-signals`](spec-tap-logging.md#reserved-signals)), so a consumer
routes them by field, not by parsing prose.

The edge writes one JSON access-log line per request. The host's own logs (SSM agent, container
engine, kernel, `audit`) are in the journal.

**How it leaves.** The container engine's log driver is a declared choice, `logs.driver`:

| Driver | Path | Notes |
| --- | --- | --- |
| `journald` | Containers → journal → CloudWatch agent → CloudWatch Logs | One pipeline for host and container logs. The CloudWatch agent collects from journald (launched 2026-08-28, commercial and GovCloud). Records carry `CONTAINER_NAME`; `docker logs` keeps working |
| `awslogs` | Containers → CloudWatch Logs directly, from the engine | The engine authenticates as the instance profile, which works at hop limit 1 because the engine is a host process. Host logs then need the agent anyway |
| `local` | On the box only, rotated | For a customer whose own agent reads the engine's logs; nothing leaves unless they add it |

Every driver runs with non-blocking delivery and a declared buffer, so a slow destination cannot
stall TAP's request path; a full buffer drops records and the drop is a metric. The engine's default
`json-file` driver, which does not rotate, is never used. The log group's retention is a declared
value ([open decision D7](#open-decisions)), encrypted with the installation's key.

**The record is ephemeral; the grid is not.** Run outcomes that matter (collection jobs, run reports)
are grid state and survive in backups; the log stream is for operators and SIEMs. Nothing on the log
path writes to the grid ([`req-tap-logging-no-grid-mutation`](spec-tap-logging.md)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-logs-1 | JSON On The Box | Proposed | Every line TAP writes on the box parses as JSON and validates against the published message-object schema. | |
| req-tap-ami-logs-2 | Same Object, Same Scrub | Proposed | A registered secret value logged through any logger appears masked in the JSON rendering exactly as in the text rendering. | |
| req-tap-ami-logs-3 | Declared Lever | Proposed | The rendering is chosen by one setting; an unrecognized value fails start, and development keeps the text line. | |
| req-tap-ami-logs-4 | Delivered | Proposed | A record logged in `web` appears in the declared destination with its container name and the box's instance id. | |
| req-tap-ami-logs-5 | Never Blocks | Proposed | With the destination unreachable, request latency is unchanged and a dropped-record metric rises. | |

### SIEM Ingestion
----
RID: `req-tap-ami-siem`

Status: `Proposed`

A customer's SIEM receives the same JSON records, by one of these declared routes, none of which adds
code to TAP:

- **CloudWatch Logs subscription filter to Amazon Data Firehose**, which has a native Splunk HEC
  destination (raw or event endpoint, token from Secrets Manager, S3 backup of failures) and HTTP
  endpoint and S3 destinations. Firehose's Splunk destination requires the Splunk cluster behind a
  load balancer. Its availability in GovCloud is unverified.
- **The customer's own forwarder** reading the journal, installed by the customer through their own
  playbook. The box documents the journal fields and the JSON schema; it does not ship a SIEM
  vendor's agent.
- **Syslog**, forwarded from the journal to a declared collector over TLS. Which syslog daemon the box
  carries, if any, is part of [open decision D6](#open-decisions).

Reserved signals become CloudWatch metric filters created by the Terraform module: a `FLAW` count, an `ABORT`
count, a `CONCERN` count by domain tag, and collector run failures. A `FLAW` must never fire in correct
operation ([`req-flaw-actionable`](spec-tap-flaw-v0.md)), so any `FLAW` is worth an alarm. The domain
tags (`security`, `operational`, `data`, `config`, `integration`,
[`req-tap-logging-domain-tags`](spec-tap-logging.md)) are the routing field a SIEM rule keys on.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-siem-1 | Signal Metrics | Proposed | A `FLAW` record emitted on the box increments the shipped `FLAW` metric within one metric period. | |
| req-tap-ami-siem-2 | Splunk Route Works | Proposed | With the Firehose route declared, a TAP record reaches a Splunk HEC test endpoint with its JSON fields intact. | Commercial regions; GovCloud once verified |

### Health, Metrics And Alarms
----
RID: `req-tap-ami-health-metrics`

Status: `Proposed`

**Health, as built.** TAP has no unauthenticated network health endpoint; `/healthz` was removed on
purpose ([`req-tap-health-exposure`](spec-tap-health-v0.md#tiered-exposure-and-projections)). The
health surface is `manage.py health --set <liveness|readiness> --json`, which exits 0, 1 or 2, and the
image's `HEALTHCHECK` runs the readiness set every 120 s (`Dockerfile:497`). A single box needs nothing
more: there is no load balancer to probe it.

**Health, on the box.** A host probe runs on a declared interval. It reads the engine's health state
for each container, runs the readiness set inside `web`, checks the edge answers with the declared
hostname, and reads the certificates [`req-tap-ami-tls-renewal`](#renewal-is-watched) names for the
box's TLS mode. It publishes each as a metric. It
publishes through the CloudWatch agent's StatsD or collectd input (Classic mode), which works in
GovCloud; the agent's OpenTelemetry metrics path is not offered in GovCloud (see Development). The
probe publishes `undeclared` and `stopped` as their own states rather than as a missing metric, and
every alarm treats missing data as breaching.

**Host and Postgres metrics.** The agent publishes memory, disk use per volume, and inode use, which
EC2 does not report on its own. Postgres metrics come from SQL against the `db` container through a
host probe: connections against the derived budget, database size, the oldest transaction's age, and
lock-table use, the last being the measure that `tap#1348` makes urgent.

**The shipped alarms.** Each alarm's threshold and period is a declared value
([open decision D7](#open-decisions)); the alarm set is fixed:

| Alarm | Watches | Action |
| --- | --- | --- |
| System status check failed | EC2 | Recover the instance |
| Instance status check failed | EC2 | Reboot the instance |
| Readiness not passing | Host probe | Notify |
| Edge not answering | Host probe | Notify |
| Certificate expiring, renewal failed | Host probe | Notify |
| Data volume or root volume filling | Agent | Notify |
| Memory pressure | Agent | Notify |
| Connections near the budget; lock table near its limit | Postgres probe | Notify |
| Backup missing or failed; dump missing or failed | AWS Backup, the dump job's metric | Notify |
| Restore test failed or missing | [`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule) | Notify |
| Any `FLAW`; any `ABORT` | Metric filters | Notify |
| Drift detected; log records dropped | The pipeline's drift run; host probe | Notify |

**A gap this spec exposes and does not fill.** "Serving but not collecting" (the queue supervisor dead
while gunicorn answers) is invisible to readiness today: worker liveness is a deliberately deferred
non-goal ([`req-tap-health-nongoals`](spec-tap-health-v0.md#v0-non-goals)), and
[`req-tap-serving-process-failure-1`](spec-tap-serving.md#process-failure-is-visible) is Proposed. On a
box with nobody watching, that half-failure can last until someone notices stale data. This spec
depends on one of those two landing, and says so in the usage instructions until it does.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-health-metrics-1 | Readiness Published | Proposed | Stopping `db` turns the readiness metric to failing within two probe intervals, and the readiness alarm fires. | |
| req-tap-ami-health-metrics-2 | Missing Is Breaching | Proposed | Stopping the host probe puts every probe-fed alarm into ALARM. | |
| req-tap-ami-health-metrics-3 | Auto Recovery | Proposed | The system status alarm's action is EC2 recover, and the instance type the module allows supports it. | |
| req-tap-ami-health-metrics-4 | No Unauthenticated Endpoint Added | Proposed | Nothing in this spec adds an unauthenticated HTTP health route to TAP. | Keeps `req-tap-health-exposure-4` intact |

### A Local Dump And Locked Snapshots
----
RID: `req-tap-ami-backup`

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

**Layer 1: AWS Backup snapshots of the data volume, under Vault Lock.** An AWS Backup plan snapshots
the data volume on a declared cadence, timed after the dump, into a vault with Vault Lock and the
installation's KMS key. A snapshot is point-in-time for the whole volume, so it carries Postgres's data
directory, the file store, plugin data, the installation's identity and the latest dump, all at once:
the live database crash-consistent, and the dump application-consistent. Postgres with `fsync` on (which
[`req-tap-ami-runtime`](#the-production-runtime) guarantees) recovers from a crash-consistent copy the
way it recovers from a power cut. AWS Backup offers application-consistent snapshots only for Windows
VSS; on Linux the dump is what supplies application consistency, which is why the two are scheduled
together. Snapshots are taken by AWS Backup's own role, which neither the instance nor the pipeline can
act as, and Vault Lock stops anyone deleting a recovery point early. The module also turns on EBS's
account-level block on public snapshot sharing, so a snapshot cannot be made public by mistake.

Layer 1 is the **frozen-containers tier** that [`req-tap-backup-tiers`](spec-tap-backup.md#three-tiers-one-name-each)
names and leaves to a later spec, built for one box: it restores the machine, down to the Postgres
data-file format, and it carries secrets. It is encrypted with the installation's key and is treated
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
([`req-tap-ami-app-update`](#updating-tap-on-the-box)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-backup-1 | Snapshot Restores | Proposed | A new box given a volume made from a data-volume snapshot taken under write load starts, Postgres recovers, the grid id matches, and every entity-type row total lies between the totals committed just before the snapshot was requested and just after it was created. | Bracketed, since a crash-consistent snapshot is not a transaction boundary |
| req-tap-ami-backup-2 | Dump Kept With Digest | Proposed | Each scheduled dump lands in `box/backups/` with its `.digest`, `verify --expected-digest` on it passes, and only the declared number are kept. | |
| req-tap-ami-backup-3 | No Secrets In The Dump | Proposed | A scheduled dump contains no secret value; the backup spec's leak gate runs on it. | `req-tap-backup-secrets-1` |
| req-tap-ami-backup-4 | Failure Is Loud | Proposed | A failed or missing scheduled snapshot or dump puts its alarm in ALARM within one declared period. | |
| req-tap-ami-backup-5 | Files Carried | Proposed | A box restored from Layer 2 alone serves every file entity's bytes. | Depends on the backup spec adding the members |
| req-tap-ami-backup-6 | No Overwrite | Retired | Retired 2026-12-03 with the S3 bucket; `-7` and `-8` replace it. | |
| req-tap-ami-backup-7 | Dump In Every Snapshot | Proposed | The newest recovery point's volume holds the newest dump that completed before it was taken, and that dump verifies against its `.digest`. | |
| req-tap-ami-backup-8 | No Public Snapshot, No Container Writer | Proposed | The account's public snapshot sharing is blocked, and no container's mounts include `box/backups/`. | |

### Retention And Copies
----
RID: `req-tap-ami-backup-retention`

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
| req-tap-ami-backup-retention-1 | No Default Retention | Proposed | The module cannot be applied without a dump count and a recovery-point retention. | |
| req-tap-ami-backup-retention-2 | Copies Land | Proposed | With copies declared, a recovery point appears in the destination region and account within the declared window. | |
| req-tap-ami-backup-retention-3 | Lock Holds | Proposed | With compliance mode declared, deleting a locked recovery point fails for every role the module and account set-up create. | |

### Restores Are Tested On A Schedule
----
RID: `req-tap-ami-restore-test`

Status: `Proposed`

A backup is not called restorable until it has been restored ([`spec-tap-backup.md`](spec-tap-backup.md),
"Verified means restored"). On a declared cadence, a scheduled pipeline run (`deploy restore-test`),
the same in commercial regions and GovCloud:

1. Picks the newest recovery point.
2. Creates a volume from it and applies a **scratch box**: an instance from the same stock image, in
   an isolated subnet with no egress except AWS endpoints and the declared registry, under its own
   instance profile and tags (below), with that volume attached. Its first boot runs the same playbook
   in restore-test mode and pulls the images the volume's journal records, by digest.
3. Starts the scratch box in **restore-test mode**: no TLS on a public name, no inbound rule, no
   Steady Queue process of any kind (neither the `preflight` lane nor the scheduler nor any other
   worker, so no restored job or self-test runs, and boot's collector preflight is declared off), and no collector or emitter started at boot, so no collector or emitter acts on the outside world as this
   installation. A restored box holds the real installation's identity, which is why this mode exists.
4. Runs the checks over the pipeline's channel and records each result:
   - readiness passes;
   - the grid id equals the source's;
   - every entity-type row total (live plus retired) lies between two totals the source committed,
     one read just before the snapshot was requested and one just after it was created. A
     crash-consistent snapshot is not a transaction boundary, so an exact count taken separately
     cannot be the oracle; entity rows are retired, not deleted, so totals only grow, and the bracket
     holds. A purge between the two reads breaks that, and the run reports it as a purge, not a pass;
   - `verify --restore` of the newest dump in `box/backups/` passes, restored into a throwaway
     database container on an internal-only network with no route out
     ([`req-tap-backup-verify-2`](spec-tap-backup.md#verify)).
5. Writes the result as a JSON record into the pipeline run's artifacts, publishes a pass or fail
   metric, and destroys the scratch box and its volume, on pass or fail.

**The scratch box.** It holds the real installation's identity, so it must not act or write as the
installation.

- **Its own instance profile**, the restore-test row of [`req-tap-ami-iam`](#narrow-roles): no
  Secrets Manager secret, no CloudWatch Logs write, no snapshot or backup API. A restored process that
  tries to mint a first-admin link or read a credential is refused by IAM, not by its own good
  behaviour.
- **Its own tags.** The scratch instance and its volume carry `tap:restore-test` with the run id, and
  never the installation tag, so no update, backup or replacement run can act on it, and no snapshot of
  its volume can enter the installation's recovery points.
- **No logs leave it.** Restored code could write a secret to stdout past TAP's scrubbing formatter. So
  restore-test mode sets the `local` log driver and runs no log shipping. What the run needs leaves only
  as the run's own check results. The pipeline's channel is the other way off the box: everything a
  check runs on the scratch box redirects its output to a local file and prints only a fixed result
  token from an allow-list (`pass`, `fail` and a fixed reason code), never text that restored code
  produced.
- **Restore-test mode before first start.** The run sets the mode in the scratch instance's user
  data, which the playbook reads before anything else, so the mode is in force before the systemd
  unit starts any container. It takes precedence over the declaration copy on the restored volume for
  every field it covers (TLS, ingress, the queue supervisor, collectors and emitters, the log
  destination). The box's journal records the mode as set before the first container start, and a run
  whose journal does not is a failed run.

**What the dump can and cannot prove.** Only a host process writes `box/backups/`, and no container
mounts it, so under either `imds.containers` setting a compromised plugin cannot plant a forged dump
there; forging one needs the host. The dump is still restored only into a database with no network,
because restoring an archive runs its SQL. The run records which recovery point and which dump it
restored, and a dump pass never stands in for a snapshot pass.

**What the scratch box bootstraps from (Codex review, 2026-12-03; phase 3, does not block X1).** The
scratch box's egress reaches only AWS endpoints and the declared registry, and it holds no Secrets
Manager access, yet a normal first boot needs the deploy repository, `ansible-core` and its
dependencies, `aws-secrets-source`, the boot record and the record's plugin sources. So each deploy
release publishes a **recovery artifact set** into the declared registry (as OCI artifacts beside the
images, so no bucket): the deploy repository at its commit, the hash-pinned Python wheels for
`ansible-core` and `aws-secrets-source`, the Compose binary, and the plugin wheels the volume's journal
records. The run's user-data bootstraps from that set alone. The box restores in **inspection mode**:
the record's plugins load from the set, no live integration credential is needed or requested, and no
collector or emitter runs. The proof starts from a fresh root disk with the original git and package
services unreachable.

In commercial regions, AWS Backup restore testing can supply the snapshot half and accept a validation
result through `PutRestoreValidationResult`; it is not available in GovCloud, so the pipeline run is the
trigger everywhere.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-restore-test-1 | Checks Recorded | Proposed | Each run writes a record naming the recovery point, the dump digest, each check and its result. | |
| req-tap-ami-restore-test-2 | Catches A Bad Backup | Proposed | A recovery point whose volume has a truncated Postgres data file fails the run. | Seeded in CI |
| req-tap-ami-restore-test-6 | Archive Sandboxed | Retired | Retired 2026-12-03 with the S3 archive; `-8` replaces it. | |
| req-tap-ami-restore-test-3 | Acts On Nothing | Proposed | During a restore test, no queued job, collector or emitter runs, even with jobs pending in the restored queue, and no outbound connection leaves the scratch box except to AWS endpoints and the declared registry. | Seed a pending job before the snapshot |
| req-tap-ami-restore-test-4 | Cleans Up | Proposed | No scratch instance or volume exists after a run, on pass or fail. | |
| req-tap-ami-restore-test-5 | GovCloud Too | Proposed | The run passes in `us-gov-west-1` without AWS Backup restore testing. | |
| req-tap-ami-restore-test-7 | Scratch Box Confined | Proposed | With the restore-test profile, every CloudWatch Logs write, every snapshot and backup API and `secretsmanager:GetSecretValue` on every secret are denied; a known value written to stdout during a run reaches no log destination off the box and appears in no check's output in the pipeline run; and each run's scratch journal records restore-test mode set before the first container start. | Policy simulator, plus the journal check in every run |
| req-tap-ami-restore-test-9 | Restores Without Origin Services | Proposed | With git hosts and package indexes unreachable from the scratch box, a run bootstraps from the recovery artifact set in the declared registry and reaches a readiness-passing inspection instance, requesting no Secrets Manager value and starting no collector or emitter. | Phase 3 |
| req-tap-ami-restore-test-8 | Dump Restored Offline | Proposed | `verify --restore` runs into a throwaway database container with no network route; a seeded dump whose SQL tries to reach out reaches nothing. | |

### One Release, One Manifest
----
RID: `req-tap-ami-release`

Status: `Proposed`

TAP core and each plugin keep their own versions and release cadences: core through release-please,
each plugin from its own repository, pinned in the boot record by tag and 40-hex commit
([`req-boot-install-section`](spec-tap-boot-v0.md)). A **product release** joins them into one set of
artifacts:

- one app image digest per architecture: `tap-web@digest`. Plugins are not in it: they arrive at boot
  from the customer's record ([`req-tap-ami-boot-record`](#booting-a-customer-record)), and
  `aws-secrets-source` is installed by the playbook at a pinned version
  ([`req-tap-ami-secrets`](#secrets-from-secrets-manager-in-memory-only));
- the `tap-db` digest the release was tested with, and the range of `tap-db` images it supports: one
  Postgres major and an oldest `tap-db` release, because `db` is updated on its own
  ([`req-tap-ami-db-update`](#updating-the-database-container));
- the `tap-nginx` image digest ([`req-tap-ami-tls-edge`](#the-tls-edge-tap-nginx));
- the deploy release (a commit of the deploy repository) tested with it, and the host components
  that release pins: the Compose plugin, `aws-secrets-source` and the Amazon Linux release versions.

**What identifies a running box (Codex review, 2026-12-03).** A box's **release identity** is four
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
- the Postgres major version `tap-db` runs ([`req-tap-ami-pg-major`](#postgres-major-upgrades));
- whether the release carries schema migrations, and the oldest release it may be upgraded from
  (a required stop, so a box cannot skip a release whose migrations a later one assumes);
- the box's egress list and each plugin's declared destinations
  ([`req-tap-ami-network`](#ingress-egress-and-strict-egress));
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
| req-tap-ami-release-1 | Manifest Complete | Proposed | A release manifest lists every image the box runs by digest, and the release build fails if any image the playbook pulls is missing from it. Plugin versions are the boot record's, not the manifest's. | |
| req-tap-ami-release-2 | Signer Enforced | Proposed | A manifest attested by any workflow other than the named release workflow, or from an unprotected ref, is refused by the box's verification. | |
| req-tap-ami-release-3 | Required Stops | Proposed | An update from a release older than the target's oldest upgrade-from release is refused before any state changes, naming the stop to take first. | |
| req-tap-ami-release-4 | One Release Identity | Proposed | The update journal records the release identity (image digests, record digest, deploy commit, environment commit) before and after every play, and a rollback restores all four to their recorded values. | Retitled 2026-12-03: plugins are no longer baked into the image |
| req-tap-ami-release-5 | Supported Database Range | Proposed | Every release manifest names the Postgres major and the oldest `tap-db` release it supports, and the release build fails if the `tap-db` it was tested with is outside that range. | |

### Updating TAP On The Box
----
RID: `req-tap-ami-app-update`

Status: `Proposed`

An update moves a box from one release manifest to another. It is the `TAP-Update` operation
(`deploy update-tap`), a pipeline run of the playbook over the declared channel behind the approval gate,
never a person typing commands, and every step is written to the update journal on the data volume
before and after it runs, the way the initializer records its phases
([`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation)).

**The journal outlives a rollback.** A rollback that applied a migration replaces the data volume
from the pre-update snapshot, which erases every journal entry written after it, including the
record that the migration ran and that the rollback began. So the play also writes each entry to a
mirror on the root volume, which a rollback never replaces, before the step it records runs, and prints
it to the pipeline run's log. A re-run reads the root-volume mirror first. It records `rollback-started`
there before replacing the volume and `rollback-complete` after the previous release passes its gate,
and then rewrites the volume's journal from the mirror. A re-run that finds `rollback-started` without
`rollback-complete` finishes the rollback; it never retries the update. If the instance itself is lost
mid-rollback, the pipeline run's log is the record the operator recovers from.

Updating TAP is replacing its `web` container in place; the host is only where it runs, and is
patched on its own ([`req-tap-ami-os-update`](#updating-the-host)). Replacing the instance is not an
update road ([`req-tap-ami-replacement`](#replacing-the-instance)). Ruled 2026-12-01.

New images always come from the declared registry by digest
([`req-tap-ami-registry`](#images-from-a-declared-registry)); a box that cannot reach a public registry
uses the customer's mirror. The same holds for `db` updates. The run:

1. **Verify** the target manifest's attestation and signer, the required-stop rule, and that the
   running `tap-db` is inside the target's supported range. Refuse on any failure, before any state
   changes, naming the stop or the `tap-db` update to take first.
2. **Fetch** the images by digest from the declared registry, and check each digest after pulling.
   Nothing is retagged.
3. **Stop the app containers** (`web` today). Downtime starts here and the edge serves a maintenance
   page. `db` stays up. The Steady Queue supervisor runs only in app containers, so from here no
   request and no background job writes.
4. **Back up**: a Layer 2 dump, then a Layer 1 snapshot ([`req-tap-ami-backup`](#a-local-dump-and-locked-snapshots)),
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

- **No migration applied**: start the app containers on the previous digest, staged and gated the
  same way. Nothing else changes.
- **A migration applied**: TAP does not promise that older code runs against a newer schema, and its
  migrations are forward-only. The run stops the stack, replaces the data volume with one made from
  step 4's snapshot, and starts the previous release. Because `web` stopped before the backups were
  taken, nothing was written after the snapshot, so an immediate rollback loses nothing. A rollback after the box has served
  users on the new release loses what they wrote, and the run says so and waits for a reviewer's approval.

There is one release on the box, whose app containers start together and run `migrate` once under the
installation lock, so migrate-once-per-deploy (`tap#1017`) and the
multi-host initializer concerns do not arise here; they belong to the HA tier.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-app-update-1 | Verify Before Touch | Proposed | An update to a manifest with a bad attestation changes nothing on the box: same containers, same images, no snapshot. | |
| req-tap-ami-app-update-2 | Writes Fenced Before Backup | Proposed | The journal shows every app container (today `web`, with the queue supervisor inside it) stopped before either backup began, and both backups complete before any app container starts on the new digest. | |
| req-tap-ami-app-update-3 | Rollback Without Migration | Proposed | A release whose `web` fails readiness and applied no migration is rolled back to the previous digest automatically. | |
| req-tap-ami-app-update-4 | Rollback With Migration | Proposed | A release that applied a migration and then fails its gate is rolled back by restoring the step-4 snapshot, and the box serves the previous release with the pre-update entity counts. | |
| req-tap-ami-app-update-5 | Resumable | Proposed | Killing the run at any step and re-running it resumes from the journal and reaches either the new release or the old one, never a mix. | |
| req-tap-ami-app-update-6 | Offline Bundle | Retired | Retired 2026-12-03 with the bundle road; a customer registry mirror serves boxes with no public registry (`req-tap-ami-registry`). | |
| req-tap-ami-app-update-7 | Database Untouched | Proposed | A TAP update leaves `db` running on the same digest throughout, with no Postgres restart in its log. | |
| req-tap-ami-app-update-8 | Road Required | Retired | Retired 2026-12-03 with `updates.tap_road`; `req-tap-ami-registry-1` requires the registry instead. | |
| req-tap-ami-app-update-11 | Queue Up Before Recorded | Proposed | An app update, a database update or a replacement whose scheduler or `default` worker fails to start after stage 3 is never recorded as running and is rolled back; a successful one's journal shows both registered before it was recorded. | Seed a worker that exits at start, once per operation |
| req-tap-ami-app-update-10 | Failed Gate Ran No Job | Proposed | A release that fails its gate, with jobs pending in the queue and a schedule due, ran no scheduler tick and no `default`-queue job before its rollback, and its journal shows stage 3 never fired. | Seed a pending job and a due schedule |
| req-tap-ami-app-update-9 | Rollback Survives A Kill | Proposed | Killing the run after the volume is replaced and before the previous release passes its gate, then re-running it, completes the rollback without retrying the update, and the volume's journal afterwards records the failed update and the rollback. | |

### Updating The Database Container
----
RID: `req-tap-ami-db-update`

Status: `Proposed`

`db` is updated on its own, by the `TAP-UpdateDatabase` operation (`deploy update-db`) from the
pipeline, journaled like an app update. A `tap-db` release is a new image digest for the same Postgres major; it carries a
Postgres minor release, a base-image fix, or both. The run:

1. **Verify** the `tap-db` manifest's attestation and signer, that its Postgres major equals the data
   directory's `PG_VERSION`, and that the running TAP release lists it inside its supported range.
   A different major is refused and pointed at [`req-tap-ami-pg-major`](#postgres-major-upgrades); an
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
| req-tap-ami-db-update-1 | Web Digest Unchanged | Proposed | After a database update, `web` runs the digest it ran before. | |
| req-tap-ami-db-update-2 | Major Refused | Proposed | A `tap-db` image of another Postgres major is refused before `db` stops. | |
| req-tap-ami-db-update-3 | Range Enforced | Proposed | A `tap-db` image outside the running release's supported range is refused before any state changes. | |
| req-tap-ami-db-update-4 | Clean Stop | Proposed | Postgres logs a clean shutdown before the new image starts. | |
| req-tap-ami-db-update-5 | Rollback Without Restore | Proposed | A `tap-db` that fails its gate is restarted on the previous digest, with the pre-update entity counts and no restore. | |

### Updating The Host
----
RID: `req-tap-ami-os-update`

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
  ([`req-tap-ami-runtime-3`](#the-production-runtime)). Each reboot is downtime on a single box and the
  usage instructions say so.
- **Kernel live patching** is a declared option where the release offers it (AL2023 does, at no charge,
  patching each kernel for three months on a best-effort basis); a reboot onto a newer kernel is still
  required at least that often.
- **The container engine** updates from the same repositories, and an engine restart restarts the
  stack, so engine updates run only inside the maintenance window.

**Between major releases** (AL2023 to AL2027) the host is not upgraded in place: the instance is
replaced from the new release's stock image, configured by the playbook, keeping the data volume
([`req-tap-ami-replacement`](#replacing-the-instance)). AL2023's standard support ends 2027-06-30 and
its maintenance support 2029-06-30; AL2027 is in preview (since 2026-09-03), and this deployment leads
with it while AL2023 stays in the end-to-end matrix (ruled 2026-12-03).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-os-update-1 | Release Version Recorded | Proposed | `TAP-Status` reports the box's Amazon Linux release and release version and whether the release index lists it as tested. | |
| req-tap-ami-os-update-2 | Patches In The Window | Proposed | The host-update play installs nothing outside the declared maintenance window. | |
| req-tap-ami-os-update-3 | Reboot Returns Service | Proposed | After a patch run that reboots, readiness passes again within the declared time, with no operator action. | |
| req-tap-ami-os-update-4 | Untested Version Refused | Proposed | `TAP-UpdateHost` refuses a release version the release index does not list. | |

### Replacing The Instance
----
RID: `req-tap-ami-replacement`

Status: `Proposed`

Because the data volume is the installation ([`req-tap-ami-shape-1`](#one-box-one-installation)),
the instance can be replaced without touching the installation. Replacement is not how TAP or the host
is updated ([`req-tap-ami-app-update`](#updating-tap-on-the-box),
[`req-tap-ami-os-update`](#updating-the-host)). It is how a box recovers from a dead instance or a lost
zone ([`req-tap-ami-failure-model`](#the-single-host-failure-model)), changes architecture, and moves to
the next Amazon Linux major release.

**Terraform owns both generations (Codex review, 2026-12-03).** Marking one instance resource for
replacement cannot keep the old instance for rollback: even `create_before_destroy` destroys it in the
same apply. So the module models two instance **slots**, `current` and `previous`, each optional, with
the data volume, its `aws_volume_attachment` and the network interface as their own resources. A
replacement run is a sequence of reviewed applies that move these, and the hold period is a state
Terraform represents, not an exception to it. A volume restored from a snapshot enters the state by
`terraform import` (or an `import` block) before any apply references it, so Terraform never tries to
create or destroy a volume it does not already own.

The replacement run (`deploy replace`, one mutating operation under the installation's lock,
[`req-tap-ami-pipeline`](#driven-by-a-pipeline)):

1. Takes both backups and waits, when the old instance is still running; otherwise the volume comes
   from the newest snapshot, imported into the state.
2. Stops the old instance's stack cleanly, then stops the instance; the apply moves it to the
   `previous` slot.
3. Moves the volume attachment and the network interface to a new instance in the `current` slot,
   launched from the declared stock image in the same Availability Zone (EBS volumes are zonal), with
   the same declaration.
4. Attaches the data volume. The new instance's first boot finds an activated installation, mints
   nothing ([`req-tap-ami-first-boot-4`](#first-boot-mints-everything)), reads the `web` and `tap-db`
   digests the update journal records as running, pulls exactly those from the declared registry, and
   starts them. It never starts the declaration's `release` against a volume that records a different
   one, so a replacement never migrates.
5. Gates on health, as for an in-place update, with the queue at stage 2, and fires and confirms
   stage 3 only once the gate passes; a stage 3 that does not come up is a failed replacement, and
   the volume goes back to the old instance.
6. Keeps the old instance stopped in the `previous` slot for a declared hold time; a later apply then
   empties that slot, terminating it.

Rollback is an apply that moves the attachment and the interface back to the `previous` slot's
instance and makes it `current`; nothing migrated, so nothing needs restoring.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-replacement-1 | Same Installation | Proposed | After replacement, the grid id, users, passkeys and secrets are unchanged and readiness passes. | |
| req-tap-ami-replacement-2 | Running Release Kept | Proposed | A replacement whose declaration names a different release starts the digests the volume's journal records, and refuses, naming them, when they cannot be pulled. | |
| req-tap-ami-replacement-3 | Same Address | Proposed | Users reach the replacement at the same hostname and address without a DNS change. | Same ENI or Elastic IP |
| req-tap-ami-replacement-4 | Old Box Kept | Proposed | The old instance exists, stopped, in the `previous` slot of the Terraform state until the declared hold time passes. | |
| req-tap-ami-replacement-5 | No Destructive Correction | Proposed | After a replacement, after a failed replacement, and after a rollback, the next `terraform plan` proposes no destroy or replace of any instance, volume, attachment or network interface. | The decisive test |

### Postgres Major Upgrades
----
RID: `req-tap-ami-pg-major`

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
| req-tap-ami-pg-major-1 | Mismatch Caught Early | Proposed | An update to a release with a different Postgres major version, not declared as a major upgrade, refuses before `db` stops. | |
| req-tap-ami-pg-major-2 | Upgrade Round Trip | Proposed | A declared major upgrade ends with the same grid id and the same entity-type counts, and the old data directory still present. | |

### FIPS On The Box
----
RID: `req-tap-ami-fips`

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
| Browser to edge | TLS | The edge's module ([`req-tap-ami-tls-edge`](#the-tls-edge-tap-nginx), D2) |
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
| req-tap-ami-fips-1 | Host Mode Checked | Proposed | With `fips: true`, `TAP-Status` fails unless `/proc/sys/crypto/fips_enabled` reads `1`, and reports the host modules' validation status for the box's release. | |
| req-tap-ami-fips-2 | Containers Unchanged | Proposed | On a FIPS box, `tap.fips` and the crypto-BOM gate run and pass exactly as on any other host. | |
| req-tap-ami-fips-3 | Inventory Covers The Host | Proposed | The box's crypto inventory lists every host binary that carries its own crypto, with version and stated validation status, and the boundary document prints it. | |

### Postgres On The Box
----
RID: `req-tap-ami-postgres`

Status: `Proposed`

Postgres runs in `tap-db` with its data directory on the data volume. On the box:

- **Durable.** `fsync`, `synchronous_commit` and `full_page_writes` stay at their safe defaults
  ([`req-tap-serving-durability-1`](spec-tap-serving.md#durability-tuning-is-confined-to-disposable-databases)).
- **Connections are derived**, not chosen: the box computes `max_connections` from the same derivation
  the development stack is checked against (`tap.serving`, [`req-tap-serving-connection-budget`](spec-tap-serving.md#the-connection-budget-is-derived)),
  for the box's gunicorn worker count and queue processes. On one box there is one serving tree, so the
  task-count multiplier of `tap#1018` does not apply.
- **Memory settings come from the instance.** `shared_buffers`, `effective_cache_size`,
  `maintenance_work_mem` and the container's `/dev/shm` ([`req-tap-serving-db-shared-memory`](spec-tap-serving.md#the-database-has-room-for-shared-memory))
  are computed at each start from the instance's memory, so a resize carries them along
  ([`req-tap-ami-sizing`](#sizing-and-vertical-scaling)). The formula's fractions are numbers, and
  per the standing rule they are [open decision D12](#open-decisions), to be set from measurement.
- **The lock table.** Large GRIFT batches used to take one advisory lock per natural key and hold
  them all to commit, which exhausted Postgres's shared lock table (`tap#1348`); the reference compose
  worked around it with `max_locks_per_transaction=512`. The fix merged on 2026-12-02 (PR# 1476 - tap,
  `c266bef9`): identity locks are now row claims on `tap_identity_lock`
  ([`req-grid-entity-identity-lock`](../tap_grid/specs/spec-grid-import-grift.md), Implemented). A
  142,200-row single-batch load imported at Postgres's own `max_locks_per_transaction` of 64 with no
  exhaustion, and the importer's `pg_locks` peaked at 48 relation rows with no advisory rows
  (measured by the make-it-fast session). So the box does not override `max_locks_per_transaction`,
  and says so in `TAP-Status` as a deliberate choice, not an omission. It still publishes lock-table
  use as a metric with an alarm ([`req-tap-ami-health-metrics`](#health-metrics-and-alarms)). The
  development and CI compose files keep 512 for parallel test flushes, which is unrelated to the box.
  A release that crosses this change is never rolled across: every writer on the old code stops
  before a writer on the new code starts, which `req-tap-ami-runtime-7` already guarantees.
- **Role settings.** The search role's `temp_file_limit` is a superuser-only parameter that boot pins
  with `ALTER ROLE … SET` (`tap/settings.py:671`, `tap_grid/search_role.py`). On the box Postgres's
  superuser is the installation's own, so this works as it does today.
- **Overrides** of any derived value are declared in `postgres`, each with a reason, and `TAP-Status`
  prints derived and effective values side by side.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-postgres-1 | Durable | Proposed | `SHOW fsync`, `SHOW synchronous_commit` and `SHOW full_page_writes` return `on` on the box. | |
| req-tap-ami-postgres-2 | Budget Derived | Proposed | The box's `max_connections` equals the derivation for its worker and queue settings. | Same check as `tap/tests/test_connection_budget.py`, against the box's values |
| req-tap-ami-postgres-3 | Follows A Resize | Proposed | After a resize to an instance with twice the memory, `shared_buffers` is recomputed with no declaration change. | |
| req-tap-ami-postgres-4 | Lock Pressure Visible | Proposed | A batch that uses more than the declared share of the lock table raises the lock-table alarm before it fails. | |
| req-tap-ami-postgres-5 | Override Recorded | Proposed | An override without a reason is refused; with one, `TAP-Status` shows the derived value, the override and the reason. | |

### Sizing And Vertical Scaling
----
RID: `req-tap-ami-sizing`

Status: `Proposed`

The deploy repository publishes a small set of **presets**, each an instance type, a data volume size and gp3
performance, and each with a stated, measured capacity: the record's full boot time, collection
throughput for a stated workload, and page latency under a stated number of concurrent users. No
preset is published from estimates; each is measured on the release it ships with, the way
[`req-tap-bake-launch-budget`](spec-tap-baked-instance.md#the-launch-is-timed) times a launch. Which
instance families and how many presets is [open decision D13](#open-decisions).

The box scales **vertically** only:

- **Compute**: stop the box, change the instance type, start it. Derived settings (Postgres memory,
  connection budget) follow at start; the gunicorn worker count is a declared value
  (`TAP_WEB_WORKERS`, `tap/serving.py`) because it is an input to the connection budget.
- **Storage**: grow the data volume online (EBS elastic volumes) and grow the filesystem, through `TAP-GrowVolume`, an
  allow-listed operation. gp3 IOPS and throughput change independently of size.

Horizontal scale is the HA tier's (Future).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-sizing-1 | Presets Measured | Proposed | Each published preset cites a measurement run on the release it ships with. | |
| req-tap-ami-sizing-2 | Resize Keeps The Installation | Proposed | A stop, type change and start keeps the grid id and passes readiness. | |
| req-tap-ami-sizing-3 | Grow Online | Proposed | Growing the data volume through its document completes without stopping the stack. | |

### The Single-Host Failure Model
----
RID: `req-tap-ami-failure-model`

Status: `Proposed`

One box has no redundancy, and the usage instructions say so plainly. Each failure has a named recovery, and
each recovery's objectives are **stated from the declared cadences and measured restore times**, not
promised in the abstract:

| Failure | Recovery | Data lost (RPO) | Time to serve (RTO) |
| --- | --- | --- | --- |
| A TAP process dies | Restart policy and the systemd unit | None | Process restart |
| The instance is impaired | EC2 status-check alarm: recover or reboot | None | Instance recovery |
| A bad update | Rollback ([`req-tap-ami-app-update`](#updating-tap-on-the-box)) | None if rolled back at once | Measured per release |
| The data volume is lost or corrupt | New volume from the latest snapshot | Since the last Layer 1 snapshot | Measured restore time |
| The Availability Zone is lost | Replacement box in another zone from the latest snapshot ([`req-tap-ami-replacement`](#replacing-the-instance) with a volume from snapshot) | Since the last Layer 1 snapshot | Measured |
| The region is lost | Replacement box in the copy region | Since the last copied recovery point | Measured |
| The account is compromised | Restore from the cross-account, locked copy | Since the last cross-account copy | Measured |
| Bad data enters the grid | Clone from an earlier recovery point and compare; GRIFT history on the live grid | Choice of point | Measured |

The usage instructions state the RPO and RTO for each row for each preset, derived from
the declared cadence and the restore-test record's measured durations
([`req-tap-ami-restore-test`](#restores-are-tested-on-a-schedule)). The targets George wants to promise
are [open decision D14](#open-decisions).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-failure-model-1 | Objectives From Evidence | Proposed | Every RTO the usage instructions state cites a restore-test or replacement run that measured it. | |
| req-tap-ami-failure-model-2 | Zone Recovery Drilled | Proposed | The other-zone recovery run is exercised in the sandbox per deploy release and passes. | |

### Support Bundles
----
RID: `req-tap-ami-support-bundle`

Status: `Retired`

Retired 2026-12-03: support bundles moved to the backlog (Issue# 1510 - tap) and are out of this
deployment's first pass. The earlier draft collected a redacted bundle into the customer's S3 bucket;
whatever replaces it uses no bucket.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-support-bundle-1 | Nothing Secret | Retired | Retired 2026-12-03 with the requirement; see Issue# 1510 - tap. | |
| req-tap-ami-support-bundle-2 | Self-Describing | Retired | Retired 2026-12-03 with the requirement; see Issue# 1510 - tap. | |

### Agent Operation
----
RID: `req-tap-ami-agent`

Status: `Proposed`

An AI agent can configure and operate a box, and it does so as a proposer. Its reach has four planes:

| Plane | What the agent may do | Who applies |
| --- | --- | --- |
| **The declaration** | Draft a pull request to the environment repository, with its plan's field-level difference | The pipeline, after a human reviews and approves |
| **Runtime reads** | Assume the agent role ([`req-tap-ami-iam`](#narrow-roles)): read logs, metrics, alarms, backup and restore-test records; trigger `TAP-Status` and `TAP-Preflight`, the two operations that change nothing | Nothing to apply |
| **Changes on the box** | Propose an update, a host update, a restore or a resize, naming the operation and its parameters | The pipeline, after a human approves |
| **TAP itself** | None today. When machine actors (`tap#175`) and the MCP server (`tap#162`) exist, read and search as a named actor; draft GRIFT bundles or run configurations for a human to import | A human, through TAP's own surfaces |

**Secrets never pass through the agent.** When a record's `required_secrets` lacks a credential, the
agent names the scope, key and kind, and the Secrets Manager secret name the box expects; the customer
puts the value there; the agent re-runs `TAP-Preflight`. This is the `provision-secrets` procedure and
[`req-product-install-credentials`](spec-product-install.md#credential-hand-off) carried onto the box.

The agent's procedures are authored as skills ([`req-ai-operable-procedures`](spec-ai-integration.md)):
one for operating a box, which reads the declaration's schema, the operations' parameter schemas and
the release index, all of which are declarative and machine-legible by design. v0 AI never writes grid
state ([`req-ai-readonly-v0`](spec-ai-integration.md)) and this spec does not change that.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-agent-1 | Proposes Only | Proposed | With only the agent role, starting a session, pushing a key, every operation whose row says it changes state and every write to the environment repository's protected branch are denied; only `TAP-Status` and `TAP-Preflight` can be triggered. | Policy simulator and branch protection |
| req-tap-ami-agent-2 | Reads Enough | Proposed | With only the agent role, an agent can determine the box's release, health, last backup, last restore test and any alarm in ALARM. | |
| req-tap-ami-agent-3 | Skill Exists | Proposed | An operate-the-box skill ships with the deploy repository and drives `TAP-Status`, `TAP-Preflight` and a proposed declaration change end to end against a CI box. | |

### Marketplace Listing
----
RID: `req-tap-ami-marketplace`

Status: `Retired`

Retired 2026-12-03: this deployment builds no AMI, so there is nothing to list. If a Marketplace
listing returns, it wraps the same stock-image bootstrap and playbook ([Future](#future)), and its
policies (no credentials in the AMI, the "Test this version" scan, usage instructions, GovCloud seller
enablement) are re-checked then. The sources consulted for the earlier draft stay in Development.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-marketplace-1 | Pre-Scan Passes | Retired | Retired 2026-12-03 with the requirement. | |
| req-tap-ami-marketplace-2 | Instructions Complete | Retired | Retired 2026-12-03 with the requirement; the usage instructions this spec asks for are owed regardless. | |
| req-tap-ami-marketplace-3 | Same Build, Both Partitions | Retired | Retired 2026-12-03 with the requirement; `req-tap-ami-provision-1` covers both partitions. | |

### Authorization Boundary Documentation
----
RID: `req-tap-ami-boundary`

Status: `Proposed`

A FedRAMP 20x VDR buyer runs TAP inside their own authorization boundary: it is a component of their
system, not a separate cloud service offering, and they describe it in their package. Each release
ships what that description needs, generated from the release's own artifacts so it cannot drift:

- a data-flow diagram and table: users to the edge, the edge to `web`, `web` to `db`, the box to each
  AWS service endpoint, each collector to its source and each emitter to its destination;
- ports, protocols and services, from the security group and the egress list;
- the crypto inventory per hop ([`req-tap-ami-fips`](#fips-on-the-box)), with each module's validation
  status as derived, never asserted;
- the host SBOM and every image's SBOM, and the release manifest;
- what is logged where, and for how long, from the declaration;
- where data lives at rest and under which key; the backup copies and their locks;
- the roles and what each may do.

These are published as machine-readable JSON with a schema and rendered as a document, because the
buyer's tooling and the buyer's agent are consumers too
([`req-ai-machine-legible`](spec-ai-integration.md)). For a box, the release-level document is
completed by the box's own declaration (its region, its egress mode, its retention), which
`TAP-Status` can emit in the same schema.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-boundary-1 | Generated, Not Written | Proposed | The boundary document is produced by the release pipeline from the manifest, the Terraform module and the crypto inventory, and regenerating it from the same inputs gives the same bytes. | |
| req-tap-ami-boundary-2 | Box Completes It | Proposed | `TAP-Status` can emit the box-specific part in the boundary schema. | |

### Cost Is Stated
----
RID: `req-tap-ami-cost`

Status: `Proposed`

A buyer needs a cost breakdown before the first apply. Each deploy release publishes, per preset and per
region (GovCloud included), the monthly cost of what the Terraform module creates, computed from the AWS Price List API at release time, not from memory:

- the instance; the root and data volumes (gp3 size, IOPS and throughput above the baseline of 3,000
  IOPS and 125 MiB/s);
- snapshot storage at the declared retention, and cross-region and cross-account copies;
- CloudWatch Logs ingestion and storage at a measured log volume per preset, custom metrics and
  alarms;
- AWS Backup storage for the recovery points at the declared retention, and Vault Lock's effect on it;
- the internal ALB for `terraform-alb` (hourly plus capacity units);
- the KMS key; VPC interface endpoints in strict-egress mode, which are a noticeable share of a small
  box's cost;
- by TLS mode: ACM exportable public certificates now carry no additional charge (they were priced
  per name at launch); AWS Private CA is a monthly charge per CA (general-purpose or short-lived mode)
  plus a charge per certificate.

The TAP software charge, if any, is [open decision D15](#open-decisions).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-cost-1 | Priced Per Release | Proposed | Each release's cost table names the Price List data it was computed from and the date. | |
| req-tap-ami-cost-2 | Log Volume Measured | Proposed | The log ingestion figure per preset comes from a measured run, not an estimate. | |

### The Deployment Contract
----
RID: `req-tap-ami-contract`

Status: `Proposed`

The box is the first implementation of a **deployment contract** that the later HA tier (ALB, ECS on
Fargate, RDS, EFS) implements too. Writing it down now keeps the box from growing a box-only shape the
HA tier would have to unpick. The contract is the interface between TAP's artifacts and any host:

| Part | The contract | On the box | In the HA tier (Future) |
| --- | --- | --- | --- |
| Artifacts | Images by digest, named by a signed release manifest | Pulled from the declared registry | Pulled from the buyer's registry |
| Choices | The declaration schema (the host-independent fields) | The environment repository's variables, rendered by the playbook | The same variables, read by the stack's Terraform |
| Initializer | One per installation, under the advisory lock in the maintenance database | `web`'s start | A one-off task per release (`tap#1017`) |
| State paths | `TAP_INSTALLATION_DIR`, `TAP_SECRETS_ROOT`, `TAP_FILES_ROOT`, `TAP_PLUGIN_DATA_ROOT`, `/app/logs` | Data volume | EFS, and the platform secret store for identity and secrets |
| Process roles | One image, today one container with gunicorn and the queue supervisor; the queue starts in stages (web, preflight lane, full queue) and the host decides when stage 3 fires | The app containers: one `web` today; web, worker and scheduler from the same digest once `tap#632` lands, moving together | Separate web, worker and scheduler roles (`tap#632`) |
| Sessions and cache | In Postgres (`SESSION_ENGINE` db, `DatabaseCache`, `tap/settings.py:966-969`); the queue is Postgres-backed | Same | Same; no sticky sessions or Redis needed |
| Health | `manage.py health --set <liveness or readiness> --json` | Host probe | A liveness check the load balancer can reach, without readiness driving replacement (`tap#634`, `tap#545`) |
| Proxy trust | Derived from the declaration's hostname and terminator | The box's edge | The ALB |
| Logs | The JSON message object on stdout/stderr | The engine's driver | The task's log configuration |
| Backups | Layer 1 is the platform's snapshots; Layer 2 is the full-backup archive, kept where the platform's snapshots carry it | AWS Backup snapshots of the data volume, holding the dump | RDS and EFS backups |
| First admin | Minted on request, never logged | An allow-listed operation writing to Secrets Manager | A one-off task whose output goes to the requester only |

This table becomes its own spec when the HA tier starts. Until then it lives here, and a change to
the box that would contradict a row is a change to this requirement.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-ami-contract-1 | No Box-Only Core Change | Proposed | Every core change this spec asks for (the log lever, the first-admin suppression, the derived Postgres settings, the staged queue start) is expressed as a contract row, not as a check for "running on this deployment". | |

## Build Order

| Phase | Delivers | Requirements |
| --- | --- | --- |
| 1 | **X1**: on stock AL2027 in the GovCloud sandbox, one `terraform apply` and the first-boot Ansible run reach a signed-in first admin: nothing reachable on port 22 from outside; the first admin signs in through the record's identity provider (Okta first) on the declared hostname over a trusted certificate, with no step after boot; a credential-free collector collects a small source, the result shows, and identity and result survive a reboot; no secret in Terraform state, user-data or the pipeline's logs | `-shape`, `-provision`, `-host-config`, `-registry`, `-image-only`, `-boot-record`, `-secrets`, `-runtime`, `-declaration`, `-data-volume`, `-first-boot`, `-first-admin`, `-idp`, `-access` (`ssm`), `-iam`, `-imds`, `-kms`, `-tls` (`terraform-alb`), `-tls-edge`, `-logs`, `-health-metrics` |
| 2 | **X2**: one GitHub Actions run, authenticated by OIDC with no stored AWS key, applies the sandbox deployment and then updates TAP on the box over its declared channel, with no laptop step; the three repositories and the deploy repository's own CI | `-pipeline`, `-repos`, `-app-update` |
| 3 | Recoverable: the dump and locked snapshots, retention and copies, the restore test | `-backup`, `-backup-retention`, `-restore-test`, `-failure-model` |
| 4 | Updatable: release manifest, `db` update, host updates, replacement, Postgres major; AL2023 alongside AL2027 in the matrix | `-release`, `-db-update`, `-os-update`, `-replacement`, `-pg-major` |
| 5 | The rest: the `ssh` and `teleport` channels (Teleport built from its documentation and proved in the field), the Jenkinsfile, the other TLS modes, strict egress, FIPS hosts, the boundary document, cost tables, the agent skill | the rest |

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
  https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-getting-started-enable-ssh-connections.html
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
  Whether AL2027's repositories carry `docker` and the EC2 Instance Connect package is **unverified**;
  the OS role checks it.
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
price is to come from the Price List API at release time ([`req-tap-ami-cost`](#cost-is-stated)); no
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
| [`tap/initialize.py`](../tap/initialize.py) and [`req-tap-bake-initializer`](spec-tap-baked-instance.md#one-initializer-per-installation) | A declared way to issue no first-admin link | **Extension, in review.** `TAP_FIRST_ADMIN_LINK` (`print`, `owner`, `none`), required on every host (Issue# 1486 - tap) |
| [`tap/boot_pointer.py`](../tap/boot_pointer.py) and [`req-boot-bootstrap-stage0`](spec-tap-boot-bootstrap.md) | Stage-0 resolving a private repository's token from a pointer envelope, in memory | **Extension.** Today stage-0 reads a credential only from a `*.secret.json` file, which would put the token on disk |
| [`req-tap-plugin-depres-bootstrap`](spec-tap-plugin-dependency-resolution.md) | `aws-secrets-source` installed pre-boot by the host, pinned and hash-checked | **Consistent.** Its Decision B already allows a pre-boot install instead of a bake |
| [`docker/entrypoint.sh`](../docker/entrypoint.sh) and the Steady Queue configuration (`tap/serving.py`, `QUEUE_THREADS`) | The queue starting in stages, with a `preflight` queue for self-tests and a stage-3 trigger | **Extension.** Today the whole supervisor starts before boot; the stages keep boot's preflight working and hold real jobs until a host-chosen moment |
| [`req-tap-health-nongoals`](spec-tap-health-v0.md#v0-non-goals) | Worker liveness, or `req-tap-serving-process-failure`, for "serving but not collecting" | **Dependency.** Deferred there; the box cannot see that failure without it |
| [`req-tap-plugin-manifest-capability-declaration`](../tap_plugins/specs/spec-tap-plugin-manifest-v0.md#capability-declaration-binaries-and-network) | Plugin network destinations | **Dependency.** Backlog there; critical path for strict egress here |
| [`req-tap-serving-proxy`](spec-tap-serving.md#deployment-behind-a-proxy) | Trusted-proxy settings derived from one fact | **Dependency.** Proposed there; `tap#503` names the duplicated fact |
| `rampart-20x-playground-tap` `deploy/compose.yml` | Not a conflict with canon; the box differs from it in the named rows of [`req-tap-ami-runtime`](#the-production-runtime) | **Divergence by design** |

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

**Amazon Linux succession.** AL2023's standard support ends 2027-06-30. A box moves between major
releases by instance replacement ([`req-tap-ami-replacement`](#replacing-the-instance)), the one case
where the host changes under the installation; AL2023 leaves the end-to-end matrix by ruling, once
AL2027 is generally available with validated FIPS modules.

**A Marketplace listing.** If it returns, it wraps the same bootstrap: an AMI that is the stock image
plus nothing of TAP's, or a listing of the Terraform module, whichever the listing type allows. The
retired [`req-tap-ami-marketplace`](#marketplace-listing) records what was checked.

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
| D1 | Retired 2026-12-03 with the AMI: sshd now follows the declared channels (`req-tap-ami-access`) | — | — |
| D2 | Ruled 2026-12-02: TLS terminates in `tap-nginx`, open-source nginx on the pinned Wolfi base with TAP's FIPS provider (verified by probe), with a shell ACME client inside it; the specific client is approved by name in the build PR | Ruled | — |
| D3 | Whether containers may reach IMDS (hop limit 1 or 2) | Declared per box, no default; the environment's variables ask. Recommend `denied` unless the record has a component that needs ambient AWS identity (an AWS secret source or an AWS collector), and say in the usage instructions that `allowed` gives every process in `web` the instance role | `allowed` by habit hands the instance role to any code in `web`; `denied` by habit breaks AWS collectors and the Secrets Manager source at first preflight |
| D4 | Ruled 2026-12-01, amended 2026-12-03: TAP updates by replacing containers in place, `web` and `db` separately, from the pipeline; images always come from the declared registry (the `bundle` road is gone); instance replacement is recovery, not an update road | Ruled | — |
| D5 | Where release signatures are verified | In the deployment's pipeline before the playbook pulls, and on the box with `gh attestation verify --bundle --custom-trusted-root --signer-workflow`, which puts `gh` (a Go binary and crypto provider) on the host | Verifying only in the pipeline leaves in-place updates trusting a digest alone; adding `gh` adds an unvalidated provider to the FIPS inventory |
| D6 | Whether the box carries a syslog daemon (the runtime itself is ruled: the Compose plugin under one systemd unit, 2026-12-01) | No syslog daemon unless a buyer needs the syslog route | A daemon nobody uses is attack surface and patch load; without one, the syslog route has nothing on the host to forward through |
| D7 | Every operational number: log retention, alarm thresholds and periods, probe interval, certificate renewal lead and alert threshold, dropped-log buffer, update health-gate time, replacement hold time, the validity of `tap-nginx`'s self-issued backend certificate | Each a required declaration field; the template offers values you approve, each with its failure impact written beside it in the usage instructions | A silent default is exactly what the standing rule forbids; a missing threshold means an alarm that never fires or always fires |
| D8 | Ruled 2026-12-03: AWS Backup for Layer 1, with Vault Lock; the nightly dump supplies application consistency, so no DLM pre-script | Ruled | — |
| D9 | Which host updates the window applies, and after what delay | Security and bug-fix updates seven days after release (the AL2023 default baseline's policy, applied by the playbook), and a new tested release version in the release index with every deploy release | Too slow leaves known vulnerabilities open; too fast puts untested OS changes on customers' boxes |
| D10 | Ruled by structure 2026-12-03: with no AMI, FIPS host mode is first boot's switch with one reboot, tested in the end-to-end matrix with `fips: true` on both releases | Ruled | — |
| D11 | Bridge networking or host networking for the containers | Bridge, until a measurement on a preset shows the NAT cost matters; host networking requires binding Postgres and gunicorn to loopback explicitly, and is refused under `imds.containers: denied` (`req-tap-ami-imds-4`) | Host networking adopted on an unmeasured claim risks exposing Postgres on the instance address by one wrong bind, and hands the instance role to every container whatever the hop limit |
| D12 | The Postgres memory formula (the lock setting is settled: `tap#1348`'s fix merged 2026-12-02, and the box no longer overrides `max_locks_per_transaction`) | Fractions set from a measured run per preset; the lock-table alarm stays | Wrong fractions cause swapping or an idle cache |
| D13 | Instance families, architectures and the number of presets | x86_64 first (FIPS and GovCloud coverage are simplest to state there), two presets, each measured; arm64 later | Too many presets multiplies the measurement and test matrix; arm64 first risks a FIPS or GovCloud gap found late |
| D14 | The RPO and RTO the usage instructions promise | Promise only what restore tests measure, per preset; recommend a Layer 1 cadence that gives an RPO you are willing to state | A promised RTO without a measurement is a claim a buyer's assessor will test |
| D15 | Pricing: free or BYOL with a support offer, hourly, or a contract | Free or BYOL with a professional-services listing, which needs no metering code; any metering later goes in a plugin, never core | Hourly pricing needs a metering call from the box, which is a transport and has to live outside core |
| D16 | Whether strict egress is the default the module presents | Ask explicitly in the environment's variables, with strict recommended for GovCloud buyers | Strict by default breaks collectors whose destinations are not listed; open by default fails a boundary review |
| D17 | Whether the box refuses a data volume whose grid id differs from one the declaration names | Yes, once the declaration can carry the grid id; it stops a box attaching another installation's volume by mistake | Without it, a wrong attachment serves someone else's installation under this hostname |
| D18 | Spec name and home, now that there is no AMI | Keep this file and the `req-tap-ami-*` identifiers for now (renaming churns every reference and traceability fragment); rename to `spec-tap-deploy-aws.md` with `req-tap-aws-*` in one mechanical PR if you want the name to match | Renaming mid-build breaks claims and fragments in flight; keeping it leaves a name that says AMI on a deployment that builds none |
