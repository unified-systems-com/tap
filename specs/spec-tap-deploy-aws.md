# TAP On One AWS Instance

**Three files since 2026-12-22 (Issue# 2109 - tap).** This file holds the deployment's philosophy, goals,
build order, sources, conflicts, future and open decisions, and the requirements of the Terraform launch.
What the Ansible playbook does on the host, and the host-level requirements every launch route shares,
are in [`spec-tap-deploy-aws-host.md`](spec-tap-deploy-aws-host.md). The AWS Marketplace launch is in
[`spec-tap-deploy-aws-marketplace.md`](spec-tap-deploy-aws-marketplace.md): a standalone appliance image,
reached over SSM only. Requirements moved unchanged and kept their identifiers.

## Philosophy

**Bottom line.** The first way a customer runs TAP in their own AWS account is one EC2 instance,
in a commercial region or GovCloud, launched from a **stock Amazon Linux image** (AL2027, with AL2023
supported) and configured on the instance itself. No TAP image of an operating system is baked for this
launch; the Marketplace launch bakes one ([`spec-tap-deploy-aws-marketplace.md`](spec-tap-deploy-aws-marketplace.md)). A
Terraform module creates the AWS objects (the instance, an internal load balancer, roles, encrypted
volumes, empty secret entries, the backup plan), and an Ansible playbook, run on the instance at first
boot and again for every later change, installs the container engine and starts TAP in its published
container images, pinned by digest, with every byte of state on a separate encrypted EBS volume. The
customer's boot record lives in its own git repository and is a pinned input to the deployment. The
box's declared shape is driven from a CI pipeline (GitHub Actions first, Jenkins too) and from git;
nobody runs it from a laptop, and no S3 bucket is involved. Nobody logs in with a standing credential:
the pipeline and people reach the box over a declared access channel: SSM Run Command, which pushes
no key, or SSH or Teleport with short-lived keys. Every choice the box makes, from how it gets a TLS certificate to
how long it keeps a backup, is written in one validated declaration and is never inferred. A later
high-availability tier (ALB, ECS on Fargate, RDS) implements the same deployment contract and is out of
scope here except where the two share it.

**Phase 1 is a staging box** ([Phase 1 Is Staging](#phase-1-is-staging), aws-box Q96, 2026-12-04). It is
production-grade at the network edge, in its sign-in and in its data, but TAP's code on it is a git
checkout on the data volume, and the people and agents who sign in to the box may change that code,
restart the stack, commit and push fixes, and update packages. The hardened read-only product image is
a later phase.

The plan changed on 2026-12-03 from a baked Marketplace AMI with a CloudFormation template to this
one (rulings recorded in PR# 1500 - tap). On 2026-12-22 a baked Marketplace AMI returned as a second
launch route beside this one, in its own spec (Issue# 2109 - tap). Requirements that only the AMI plan needed are kept with the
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
([`req-tap-aws-image-only`](spec-tap-deploy-aws-host.md#the-image-is-the-only-tap-artifact), Backlog).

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
([`req-tap-aws-agent`](spec-tap-deploy-aws-host.md#agent-operation), Retired). On a staging box a person who signs in over the
declared channel may run an agent in their own session; that agent acts with that person's access, and
what it does is that person's act ([`req-tap-aws-staging`](spec-tap-deploy-aws-host.md#working-on-the-staging-box)). Secret values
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
  settings, and the timeout chain ([`req-tap-aws-tls-edge`](spec-tap-deploy-aws-host.md#the-tls-edge-tap-nginx)).
- The containers pinned at fixed addresses on the declared app subnet (aws-box Q87), so the edge
  reaches gunicorn by address and needs no resolver.
- The scoped container-credentials service, with IMDS denied to containers
  ([`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only),
  [`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared)).
- SSM-only access in the first pass, with nothing on 22 ([`req-tap-aws-access`](spec-tap-deploy-aws-host.md#declared-access-channels)).
- The internal ALB with its ACM certificate ([`req-tap-aws-tls`](#tls-modes)).
- Okta/OIDC sign-in ([`req-tap-aws-idp`](spec-tap-deploy-aws-host.md#identity-provider-at-first-boot)).
- The data volume and its backups ([`req-tap-aws-data-volume`](spec-tap-deploy-aws-host.md#the-data-volume),
  [`req-tap-aws-backup`](spec-tap-deploy-aws-host.md#a-local-dump-and-locked-snapshots)).
- Postgres with durable settings: no `fsync`, `synchronous_commit` or `full_page_writes` override
  ([`req-tap-aws-postgres`](spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container)).
- gunicorn as the server, and production settings derived from the declaration: hostname, proxy trust,
  `DEBUG` off ([`req-tap-aws-runtime-2`](spec-tap-deploy-aws-host.md#the-staging-runtime), [`req-tap-aws-tls-6`](#tls-modes)).
- The declaration and its validation ([`req-tap-aws-declaration`](#the-box-declaration)).

**Changeable, which is new (Q96d).**

- TAP runs from a **git checkout of tap on the data volume**, cloned at a declared release tag to start
  with and bind-mounted into `web` ([`req-tap-aws-runtime`](spec-tap-deploy-aws-host.md#the-staging-runtime)).
- The **venv and the uv cache are writable named volumes**, with the development stack's image-stamped
  seed mechanics ([`req-dev-multisession-volumes-one-image`](spec-dev-multisession.md#the-cache-and-venv-belong-to-one-image)).
- **Pre-boot installs the record's plugins** into that venv at every start
  ([`req-tap-aws-boot-record`](spec-tap-deploy-aws-host.md#booting-a-customer-record)).
- The **bootstrap secret source** installs through the existing development hook
  (`TAP_SECRET_SOURCE_DISTS`, `docker/entrypoint.sh`), fed the hash-locked requirements file the deploy
  release pins, with `--require-hashes` ([`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only)).
- **People and agents** sign in through the declared access channel, run an agent, edit code, restart
  the stack, commit and push fixes to GitHub, and update packages
  ([`req-tap-aws-staging`](spec-tap-deploy-aws-host.md#working-on-the-staging-box)).

**The operator's, not TAP's (addendum, 2026-12-04).** The box gives a person or agent a normal checkout
to work in. How they authenticate to GitHub, how they keep their changes visible against `main`, and how
they reconcile with it are up to them, the way they are on any developer's machine; TAP builds nothing
for these. One guarantee stays in the spec: an update never silently discards local changes. It stops,
says what it found, and the operator decides ([`req-tap-aws-app-update-15`](spec-tap-deploy-aws-host.md#updating-tap-on-the-box)).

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
the box, [`req-tap-aws-image-only`](spec-tap-deploy-aws-host.md#the-image-is-the-only-tap-artifact) and
[`req-tap-aws-runtime-1`](spec-tap-deploy-aws-host.md#the-staging-runtime) "No Development Shape". The likelier production path is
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
| req-tap-aws-pipeline | [Driven By A Pipeline](#driven-by-a-pipeline) | Proposed | One CLI wrapped by GitHub Actions (first) and Jenkins; OIDC roles only; plan and apply gated; drift detected; sandbox end-to-end per release |
| req-tap-aws-repos | [Three Repositories](#three-repositories) | Proposed | Deploy code, environment, boot record: separate lifecycles; a record change reaches a box only through a reviewed bump |
| req-tap-aws-registry | [Images From A Declared Registry](#images-from-a-declared-registry) | Proposed | `image_registry` is required (GHCR or the customer's); images by digest; credentials by role or by Secrets Manager name |
| req-tap-aws-declaration | [The Box Declaration](#the-box-declaration) | Proposed | The environment repository's variables, rendered to one JSON document, JSON-Schema-validated, every choice explicit; the box refuses to serve without it |
| req-tap-aws-iam | [Narrow Roles](#narrow-roles) | Proposed | Instance profile, pipeline plan and apply roles, break-glass, app secrets, restore-test and agent roles, each scoped by tag |
| req-tap-aws-imds | [IMDSv2 Only, Hop Limit Declared](#imdsv2-only-hop-limit-declared) | Proposed | `http_tokens = required`; whether containers may reach IMDS is a declared choice |
| req-tap-aws-kms | [Encryption Keys Are Declared](#encryption-keys-are-declared) | Proposed | `kms: aws-managed | customer` declared, no default; AWS-managed keys acceptable for the first pass |
| req-tap-aws-network | [Ingress And Egress](#ingress-and-egress) | Proposed | 443 in from the ALB's security group only; 443 out to any destination; per-plugin egress and strict egress deferred (Issue# 1528 - tap) |
| req-tap-aws-tls | [TLS Modes](#tls-modes) | Proposed | An internal ALB with an ACM certificate (recommended), or ACME HTTP-01, ACME DNS-01 (Route 53), customer-supplied, ACM exportable, Private CA, or the customer's terminator; one declared |
| req-tap-aws-backup-retention | [Retention And Copies](#retention-and-copies) | Proposed | Declared retention, cross-region and cross-account snapshot copies, Vault Lock mode |
| req-tap-aws-release | [One Release, One Manifest](#one-release-one-manifest) | Proposed | Core and plugins version independently; a signed release manifest names every digest and pinned host component |
| req-tap-aws-replacement | [Replacing The Instance](#replacing-the-instance) | Backlog | Deferred 2026-12-03 to Issue# 1526 - tap |
| req-tap-aws-sizing | [Sizing And Vertical Scaling](#sizing-and-vertical-scaling) | Proposed | Measured presets; resize by stop, change type, start |
| req-tap-aws-failure-model | [The Single-Host Failure Model](#the-single-host-failure-model) | Proposed | Named failures, stated RPO and RTO, automatic recovery where AWS offers it |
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
  ([`req-tap-aws-os-update`](spec-tap-deploy-aws-host.md#updating-the-host)).
- **A container engine** (`docker` and `containerd` from the distribution's repositories) and the
  Docker Compose plugin, installed by the playbook ([`req-tap-aws-runtime`](spec-tap-deploy-aws-host.md#the-staging-runtime)).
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
installation ([`req-tap-aws-data-volume`](spec-tap-deploy-aws-host.md#the-data-volume)). One box serves one installation. TAP
stays single-tenant (AGENTS.md, "Do not introduce multi-tenancy").

The deploy unit around the instance is the Terraform module of
[`req-tap-aws-provision`](#provisioned-by-terraform), and what runs on the instance is the playbook of
[`req-tap-aws-host-config`](spec-tap-deploy-aws-host.md#configured-on-the-host-by-ansible). There is no AMI build, no Packer and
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
- the CloudWatch log groups, metric filters and alarms ([`req-tap-aws-health-metrics`](spec-tap-deploy-aws-host.md#health-metrics-and-alarms) (deferred, Issue# 1524 - tap));
- the AWS Backup vault (with Vault Lock), plan and selection, and the account-level block on public
  EBS snapshot sharing ([`req-tap-aws-backup`](spec-tap-deploy-aws-host.md#a-local-dump-and-locked-snapshots)).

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
repository ([`req-tap-aws-host-config`](spec-tap-deploy-aws-host.md#configured-on-the-host-by-ansible)). It carries no secret and
no choice beyond that commit and the declaration it hands the playbook. Anyone with
`ec2:DescribeInstanceAttribute`, and any process on the host that can reach IMDS, can read user-data,
so nothing in it may be secret.

**User-data never changes the instance after launch.** With the AWS provider,
changing an instance's `user_data` stops and starts it, or replaces it when `user_data_replace_on_change`
is set, before any play runs. That would bypass the ordered update every play performs. So the instance
resource carries `lifecycle { ignore_changes = [user_data] }` and never sets
`user_data_replace_on_change`: user-data is read once, at launch, to bootstrap. Every later change (a new
deploy commit, a new declaration, a new record) reaches the host only through a pushed play
([`req-tap-aws-host-config`](spec-tap-deploy-aws-host.md#configured-on-the-host-by-ansible)). A deliberate replacement is the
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
  ([`req-tap-aws-host-config`](spec-tap-deploy-aws-host.md#configured-on-the-host-by-ansible)) is the second line.
- **The pipeline is a privileged host administrator.** Once the apply role holds a session on the box,
  it can do anything there: Ansible needs root and runs arbitrary modules, so no per-command allowlist
  on the host constrains it, and this spec does not claim one. What protects that authority is around
  the session, not inside it: OIDC federation with no stored key, the protected environment with
  required reviewers, approval bound to every input (below), keys valid for 60 seconds, and one
  operation at a time. A deployment that needs finer limits on what automation may do on the host uses
  the `teleport` channel and Teleport's role-based access control
  ([`req-tap-aws-access`](spec-tap-deploy-aws-host.md#declared-access-channels)).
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
them into memory ([`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only)).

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
([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap), [`req-tap-aws-restore-test`](spec-tap-deploy-aws-host.md#restores-are-tested-on-a-schedule) (deferred, Issue# 1525 - tap)).
The usage instructions state that as the customer's obligation for a private registry.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-registry-1 | Registry Required | Proposed | A declaration without `image_registry` is refused, naming the field. | |
| req-tap-aws-registry-2 | Same Digests Anywhere | Proposed | A release pulled from GHCR and from a mirror runs the same digests, and a digest that differs from the release manifest's is refused after the pull. | |
| req-tap-aws-registry-3 | No Credential On Disk | Proposed | With a private non-ECR registry, no file on the host holds the registry credential after a pull. | After registry login exists; phase 1 refuses the credential (`-4`) |
| req-tap-aws-registry-4 | Credential Refused Until Login Exists | Proposed | Phase 1: a declaration naming `image_registry.credential` is refused, naming the field, because no role logs in to a registry yet; a declared credential is never silently ignored. | Code review of tap-deploy-aws PR 2, 2026-12-07 |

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
naming it, [`req-tap-aws-staging-5`](spec-tap-deploy-aws-host.md#working-on-the-staging-box)) rather than preventing it; the
hardened phase is where the copy becomes something the box's own operators cannot change. A box with no applied copy is **undeclared**: it starts no TAP
container and waits ([`req-tap-aws-shape-4`](#one-box-one-installation)).

The declaration holds choices, never secret values. It names where each secret lives. Its schema
requires every field in the first table, and none has a default:

| Field | What it decides | Requirement |
| --- | --- | --- |
| `release` | The release manifest digest the box runs | [`req-tap-aws-release`](#one-release-one-manifest) |
| `os` | The Amazon Linux release (AL2027 or AL2023) and its locked release version | [`req-tap-aws-shape`](#one-box-one-installation) |
| `image_registry` | Where images are pulled from, and the Secrets Manager name of its credential if it needs one | [`req-tap-aws-registry`](#images-from-a-declared-registry) |
| `boot_record` | The boot record's repository, path, commit and sha256, and its token's Secrets Manager name if private | [`req-tap-aws-boot-record`](spec-tap-deploy-aws-host.md#booting-a-customer-record) |
| `secrets` | The Secrets Manager prefix every `secret_id` must sit under | [`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only) |
| `access` | The access channels and each one's settings | [`req-tap-aws-access`](spec-tap-deploy-aws-host.md#declared-access-channels) |
| `hostname` | The hostname users reach, which also fixes the passkey relying-party ID | [`req-tap-aws-tls`](#tls-modes) |
| `tls` | The TLS mode and its parameters | [`req-tap-aws-tls`](#tls-modes) |
| `backup` | Dump cadence and local retention; snapshot cadence, retention, copies and Vault Lock mode | [`req-tap-aws-backup`](spec-tap-deploy-aws-host.md#a-local-dump-and-locked-snapshots) |
| `kms` | `aws-managed` or `customer` (and the key's ARN when the customer supplies one); no default | [`req-tap-aws-kms`](#encryption-keys-are-declared) |
| `imds` | Whether containers may reach the instance metadata service | [`req-tap-aws-imds`](#imdsv2-only-hop-limit-declared) |
| `fips` | Whether the host runs in FIPS mode | [`req-tap-aws-fips`](spec-tap-deploy-aws-host.md#fips-on-the-box) |
| `updates` | The host patch window, the reboot policy and live patching | [`req-tap-aws-os-update`](spec-tap-deploy-aws-host.md#updating-the-host) |
| `postgres` | `max_connections` and `max_locks_per_transaction`, the two server settings the box starts `tap-db` with | [`req-tap-aws-postgres`](spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container) |
| `login_url` | Where TAP sends a visitor who is not signed in, and where logout lands | [`req-tap-aws-idp`](spec-tap-deploy-aws-host.md#identity-provider-at-first-boot) |
| `ingress` | Who may reach the HTTPS front door: `"internal"`, a non-empty list of IPv4 CIDRs, or `"any"` | [`req-tap-aws-network`](#ingress-and-egress) |

Fields that belong to deferred requirements are **not accepted** in the first pass: the schema refuses
them, naming the issue, rather than requiring them. They arrive with their feature:

| Field | Arrives with |
| --- | --- |
| `logs` | Structured logs leaving the box (Issue# 1521 - tap) |
| `restore_test` | Scheduled restore testing (Issue# 1525 - tap) |
| `egress` | Per-plugin declared egress and strict mode (Issue# 1528 - tap); until then egress is fixed at outbound TCP 443 |

The first admin is not a declaration field: it comes from the boot record's `auth` section
([`req-tap-aws-idp`](spec-tap-deploy-aws-host.md#identity-provider-at-first-boot)).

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
| **Break-glass role** | Start a session to the box over a declared channel, which carries `sudo`; assumed only through a separate, logged path the customer controls. On a phase 1 staging box it is also the role people use to work on the box ([`req-tap-aws-staging`](spec-tap-deploy-aws-host.md#working-on-the-staging-box)) | Anything else; outside staging it is not used for routine operation |
| **App secrets role** | `secretsmanager:GetSecretValue` on the declared prefix, and nothing else; assumed only by the host's container-credentials service, which the instance profile may `sts:AssumeRole` into ([`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only)) | Every other AWS action, including any write |
| **Restore-test profile** | The scratch box's instance profile ([`req-tap-aws-restore-test`](spec-tap-deploy-aws-host.md#restores-are-tested-on-a-schedule) (deferred, Issue# 1525 - tap)): SSM core for the pipeline's channel, and image pulls from the declared registry | CloudWatch Logs write, any Secrets Manager secret, any snapshot or backup API |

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
  ([`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only)), and a plugin that needs other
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
channel is declared ([`req-tap-aws-access`](spec-tap-deploy-aws-host.md#declared-access-channels)). Nothing else. The box sits in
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
([`req-tap-aws-access-1`](spec-tap-deploy-aws-host.md#declared-access-channels)). Switching an existing box between internal and public replaces its ALB (AWS cannot change a scheme in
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
repository's git host, the identity provider ([`req-tap-aws-idp`](spec-tap-deploy-aws-host.md#identity-provider-at-first-boot)),
and the boot record's sources: its git host and the git hosts and package index its plugins install
from ([`req-tap-aws-boot-record`](spec-tap-deploy-aws-host.md#booting-a-customer-record)).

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
([`req-tap-aws-health-metrics`](spec-tap-deploy-aws-host.md#health-metrics-and-alarms) (deferred, Issue# 1524 - tap)). With one target,
an ALB whose target is unhealthy fails open and routes to it anyway, so nothing more is needed. `/healthz`
stays parked for the single box (ruled 2026-12-03); whether it returns is decided with the RDS / multi-box
option (Issue# 1516 - tap), and then only as the scorecard projection, reachable only from the ALB's
security group.

**No public DNS.** A box with no public name uses `terraform-alb` with a public name in a private
zone or a Private CA certificate, `private-ca`, `customer-supplied`, or
`acme-dns-01-route53` with a public zone that holds only the TXT record. A box reachable only through
port forwarding is a diagnostic road, not a TLS mode ([`req-tap-aws-access`](spec-tap-deploy-aws-host.md#declared-access-channels)).

**ACME is an outbound dependency.** The ACME modes need the CA's directory reachable, which strict
egress must then allow by name. Let's Encrypt's certificate lifetimes are shrinking (the default
profile moves to 64 days on 2027-02-10 and 45 days on 2028-02-16), so renewal must be automatic and
watched ([`req-tap-aws-tls-renewal`](spec-tap-deploy-aws-host.md#renewal-is-watched) (deferred, Issue# 1522 - tap)), never a calendar task. The ACME client is a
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

### One Release, One Manifest
----
RID: `req-tap-aws-release`

Status: `Proposed`

TAP core and each plugin keep their own versions and release cadences: core through release-please,
each plugin from its own repository, pinned in the boot record by tag and 40-hex commit
([`req-boot-install-section`](spec-tap-boot-v0.md)). A **product release** joins them into one set of
artifacts:

- one app image digest per architecture: `tap-web@digest`. Plugins are not in it: they arrive at boot
  from the customer's record ([`req-tap-aws-boot-record`](spec-tap-deploy-aws-host.md#booting-a-customer-record)), and
  `aws-secrets-source` is installed by the playbook at a pinned version
  ([`req-tap-aws-secrets`](spec-tap-deploy-aws-host.md#secrets-from-secrets-manager-in-memory-only));
- the `tap-db` digest the release was tested with, and the range of `tap-db` images it supports: one
  Postgres major and an oldest `tap-db` release, because `db` is updated on its own
  ([`req-tap-aws-db-update`](spec-tap-deploy-aws-host.md#updating-the-database-container));
- the `tap-nginx` image digest ([`req-tap-aws-tls-edge`](spec-tap-deploy-aws-host.md#the-tls-edge-tap-nginx));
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
- the Postgres major version `tap-db` runs ([`req-tap-aws-pg-major`](spec-tap-deploy-aws-host.md#postgres-major-upgrades));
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
volume and the plugin data volume ([`req-tap-aws-data-volume-4`](spec-tap-deploy-aws-host.md#the-data-volume)). A preset fills
them in; a declaration without a preset states each one.

The box scales **vertically** only:

- **Compute**: stop the box, change the instance type, start it. Postgres's two settings are
  declared, not derived ([`req-tap-aws-postgres`](spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container)), so a resize that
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
| A bad update | Rollback ([`req-tap-aws-app-update`](spec-tap-deploy-aws-host.md#updating-tap-on-the-box)) | None if rolled back at once |
| The data volume is lost or corrupt | A new volume from the latest snapshot, through Terraform, as the update rollback does; the one-time snapshot-restore test ([`req-tap-aws-backup`](spec-tap-deploy-aws-host.md#a-local-dump-and-locked-snapshots)) is the proof | Since the last snapshot |
| The plugin data volume is lost or corrupt | The stack refuses to start without its mount ([`req-tap-aws-data-volume-4`](spec-tap-deploy-aws-host.md#the-data-volume)). Terraform makes a new volume from that volume's latest snapshot, independently of the data volume | Plugin data since its last snapshot, and nothing more is promised. A plugin whose data is a corpus it can download again may refresh it; reconciling older plugin data with a newer database is each plugin's own concern. The installation's own state is unaffected |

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
HA tier would have to unpick. The contract is the interface between TAP's artifacts and any declared host. The
Marketplace appliance is not one: it has no declaration, and its contract is the host requirements it
adopts and its difference table
([`spec-tap-deploy-aws-marketplace.md`](spec-tap-deploy-aws-marketplace.md#philosophy)), so this table does
not bind it:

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
| First admin | From the identity provider; break-glass `enroll_admin`, a single-use, short-lived link that the deployment never writes to its own logs | The record's `initial_admins` or `group_roles`; break-glass in a native Session Manager shell. The one exception, ruled for this shape (Q65b) and extended to the Marketplace appliance on the same conditions (Q15, 2026-12-22): the session's recorded transcript shows the link (accepted: redeem it at once and confirm it is spent, see `req-tap-aws-first-admin-8`) | The same IdP path; break-glass as a one-off task whose output goes to the requester only |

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
| Marketplace | The standalone appliance image and its listing ([`spec-tap-deploy-aws-marketplace.md`](spec-tap-deploy-aws-marketplace.md)), built beside phases 1 to 5: buildable and testable before the seller account exists, submitted only after it does (Issue# 2109 - tap) | `-marketplace`, `-appliance`, `-appliance-build`, `-appliance-first-boot`, `-appliance-access`, `-appliance-first-admin`, `-appliance-scan` |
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
| `rampart-20x-playground-tap` `deploy/compose.yml` | Not a conflict with canon; the box differs from it in the named rows of [`req-tap-aws-runtime`](spec-tap-deploy-aws-host.md#the-staging-runtime) | **Divergence by design** |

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
requirements are kept in Backlog: [`req-tap-aws-image-only`](spec-tap-deploy-aws-host.md#the-image-is-the-only-tap-artifact) and
[`req-tap-aws-runtime-1`](spec-tap-deploy-aws-host.md#the-staging-runtime). Whether it is built before the managed-service shape
(RDS, Issue# 1516 - tap; the container deploy beyond one box, Issue# 1613 - tap) is George's call; the
ruling expects the managed-service shape to ship first (aws-box Q96).

**Amazon Linux succession.** AL2023's standard support ends 2027-06-30. A box moves between major
releases by instance replacement ([`req-tap-aws-replacement`](#replacing-the-instance) (deferred, Issue# 1526 - tap)), the one case
where the host changes under the installation; AL2023 leaves the end-to-end matrix by ruling, once
AL2027 is generally available with validated FIPS modules.

**The Marketplace image as this launch's AMI.** The Marketplace launch
([`spec-tap-deploy-aws-marketplace.md`](spec-tap-deploy-aws-marketplace.md)) builds a standalone appliance
image. This module could later offer that image as the instance's AMI, in place of stock Amazon Linux
plus first-boot configuration (George, 2026-12-22), so that both routes run one image.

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
| D12 | ~~The Postgres memory formula~~ | Withdrawn 2026-12-03: the box uses the shipped `tap-db` configuration with no box-specific tuning ([`req-tap-aws-postgres`](spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container)) | |
| D13 | Instance families, architectures and the number of presets | x86_64 first (FIPS and GovCloud coverage are simplest to state there), two presets, each measured; arm64 later | Too many presets multiplies the measurement and test matrix; arm64 first risks a FIPS or GovCloud gap found late |
| D14 | The RPO and RTO the usage instructions promise | Promise only what restore tests measure, per preset; recommend a Layer 1 cadence that gives an RPO you are willing to state | A promised RTO without a measurement is a claim a buyer's assessor will test |
| D15 | Pricing: free or BYOL with a support offer, hourly, or a contract | Ruled 2026-12-22 for the Marketplace listing: hourly, with a free trial of about 30 days; the rate is not set. Whether plain hourly pricing needs any metering call is [decision M3](spec-tap-deploy-aws-marketplace.md#open-decisions); any metering later goes in a plugin, never core | Ruled |
| D16 | Whether strict egress is the default the module presents | Deferred 2026-12-03 with strict egress (Issue# 1528 - tap) | |
| D17 | Whether the box refuses a data volume whose grid id differs from one the declaration names | Yes, once the declaration can carry the grid id; it stops a box attaching another installation's volume by mistake | Without it, a wrong attachment serves someone else's installation under this hostname |
| D18 | Spec name and home, now that there is no AMI | Ruled 2026-12-03 (Q52): renamed to `spec-tap-deploy-aws.md` with `req-tap-aws-*` in one mechanical PR (Issue# 1515 - tap), after the AMI-era `spec-tap-deploy-ami.md` and `req-tap-ami-*` | Renaming mid-build breaks claims and fragments in flight; keeping it leaves a name that says AMI on a deployment that builds none |
| D19 | What phase 1's box is | Ruled 2026-12-04 (aws-box Q96, Q96b to Q96d, and its addendum): a staging box, production-grade at the edge, network, sign-in and data, with TAP's code a checkout people and agents on the box may change, restart, commit, push and update packages in ([Phase 1 Is Staging](#phase-1-is-staging)). The package layer (Issue# 1661 - tap) and base product image (Issue# 1665 - tap) are parked for a later hardened phase, whose requirements move to Backlog; the network-side hardening stays as built. GitHub credentials, keeping local changes visible against `main`, and reconciling with it are the operator's; the one guarantee is that an update never silently discards local changes (`req-tap-aws-app-update-15`) | Ruled | — |
