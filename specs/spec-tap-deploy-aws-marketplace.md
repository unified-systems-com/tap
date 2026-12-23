# TAP On One AWS Instance: Marketplace Launch

Part of the single-instance AWS deployment. The deployment's philosophy, goals, build order, sources,
conflicts, future and open decisions live in [`spec-tap-deploy-aws.md`](spec-tap-deploy-aws.md); this spec holds the AWS
Marketplace launch route. Its first requirement moved here unchanged from that spec on 2026-12-22
(Issue# 2109 - tap) and was reopened the same day; its identifier is unchanged.

## Philosophy

**Bottom line.** The Marketplace launch is one Amazon Machine Image that a buyer launches from the AWS
Marketplace website, choosing only the instance type, and that reaches a healthy TAP with nothing else
supplied: no user data, no instance role, no attached volume, no declaration and no boot record. TAP is
inside the image as a product image, pinned by digest, so nothing is fetched to start. Operating
system access is AWS Systems Manager only, with no SSH, and the first admin signs in through SSM port
forwarding to `http://localhost`. Every installation mints its own identity on first boot, so two
launches of one image share nothing.

**Why this route exists.** George reversed the 2026-12-03 ruling against a baked image on 2026-12-22
(ami-build r6 to r8; Issue# 2109 - tap): the Marketplace is TAP's production route on AWS, and AWS says
a Launch from Website AMI
[can't require user data at instance creation](https://docs.aws.amazon.com/marketplace/latest/userguide/product-and-ami-policies.html).
The Terraform launch ([`spec-tap-deploy-aws.md`](spec-tap-deploy-aws.md)) stays beside it for
deployments that want the declared, pipeline-driven box.

**What it shares and where it differs.** The appliance runs the host spec's data layout and initializer
([`spec-tap-deploy-aws-host.md`](spec-tap-deploy-aws-host.md)), and its image is built
by the same playbook roles, split into a bake phase and a first-boot phase. It differs from the
Terraform launch in the places below, each stated here rather than as an exception in the other specs.

The appliance adopts only these host requirements: from
[`req-tap-aws-data-volume`](spec-tap-deploy-aws-host.md#the-data-volume), its layout table without the
`src/tap/` checkout row and its criteria `-1` and `-4` (not `-2`, which describes the staging runtime, nor
`-3`, since encryption is the buyer's duty, Q14);
and [`req-tap-aws-postgres`](spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container). A host requirement not in that list
does not apply to the appliance until this spec adopts it; among those are the TLS edge, the identity
provider, staging changes, pipeline pushes, backups, the update requirements (Postgres major upgrades
included) and host FIPS. Updates
reach the appliance as new image versions. The table explains where the two routes part:

| The Terraform launch | The Marketplace launch | Owned here by |
| --- | --- | --- |
| The box refuses to serve without a declaration (`req-tap-aws-declaration`) | No declaration: the appliance's configuration is fixed in the image | [`req-tap-aws-appliance`](#a-standalone-appliance) |
| The first admin comes from the record's identity provider (`req-tap-aws-first-admin`) | The first admin is enrolled by an operator over SSM, on `localhost` | [`req-tap-aws-appliance-first-admin`](#the-first-admin-on-localhost) |
| TLS is one declared mode, always with a certificate (`req-tap-aws-tls`) | No TLS in the first version: TAP listens on loopback only | [`req-tap-aws-appliance-access`](#ssm-only-access) |
| TAP's code is a checkout on the data volume (`req-tap-aws-runtime`) | TAP is a product image; nothing installs at start | [`req-tap-aws-appliance`](#a-standalone-appliance) |
| A customer record is fetched from git (`req-tap-aws-boot-record`) | The generic core record is baked into the image | [`req-tap-aws-appliance`](#a-standalone-appliance) |
| Terraform creates every AWS object (`req-tap-aws-provision`) | The buyer launches the AMI; the image declares its own volumes | [`req-tap-aws-appliance-first-boot`](#first-boot-on-the-appliance) |
| The data volumes are encrypted by the module with the installation's key (`req-tap-aws-data-volume-3`) | The AMI's snapshots are unencrypted, as Marketplace requires; encrypting the volumes at launch is the buyer's stated duty, which the appliance does not check (Q14) | [`req-tap-aws-appliance-build`](#one-command-builds-the-image) |
| Secrets come from Secrets Manager, and the record's `secret_key` points at an entry (`req-tap-aws-secrets`, `req-tap-aws-first-boot`) | No Secrets Manager: the record's `secret_key` is `mint`, and everything is minted into `installation/` | [`req-tap-aws-appliance-first-boot`](#first-boot-on-the-appliance) |
| Access channels are declared, and sessions are open only to the pipeline's apply role and the break-glass role (`req-tap-aws-access-2`, `-6`) | No declaration and no pipeline: SSM is the only channel, reached through whatever instance role the buyer attaches, and no sshd runs | [`req-tap-aws-appliance-access`](#ssm-only-access) |
| The playbook sets host FIPS mode (`req-tap-aws-fips`) | Host FIPS is not set in the first image, and the listing does not claim it | Not adopted; see [Future](#future) |

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-aws-marketplace | [Marketplace Listing](#marketplace-listing) | Proposed | Reopened 2026-12-22 (Issue# 2109 - tap): an AMI listing, Limited first, passing AWS's "Test this version" |
| req-tap-aws-appliance | [A Standalone Appliance](#a-standalone-appliance) | Proposed | Launches with no user data, role, volume, declaration or record; a product image with the generic core record |
| req-tap-aws-appliance-build | [One Command Builds The Image](#one-command-builds-the-image) | Proposed | Amazon Linux 2023 x86_64, pinned inputs, the playbook's bake phase, a cleaned image, IMDSv2, unencrypted snapshots |
| req-tap-aws-appliance-first-boot | [First Boot On The Appliance](#first-boot-on-the-appliance) | Proposed | Per instance: prepare the data volumes, mint the database password and the identity, start the stack |
| req-tap-aws-appliance-access | [SSM Only Access](#ssm-only-access) | Proposed | No sshd, no Instance Connect, root locked; nothing listens off the host; TAP on loopback, reached by SSM port forwarding |
| req-tap-aws-appliance-first-admin | [The First Admin On Localhost](#the-first-admin-on-localhost) | Proposed | One operator command over SSM prints a one-time link; passkeys bound to `localhost`; no link in any log |
| req-tap-aws-appliance-scan | [The Image Is Scanned](#the-image-is-scanned) | Proposed | No unpatched critical or high CVEs in the OS or the containers; a clean secrets scan; rebuilt to stay that way |

### Marketplace Listing
----
RID: `req-tap-aws-marketplace`

Status: `Proposed`

Retired 2026-12-03 with the AMI plan and reopened 2026-12-22 (Issue# 2109 - tap). TAP is listed as an
AMI product with hourly pricing and a free trial of about 30 days (George, 2026-12-22; the rate is not
set). The first submission is a Limited listing, visible to the seller and an allowlist, and moving it
to Public is a separate decision. CloudFormation delivery is a later version
([Future](#future)).

The listing follows the AWS Marketplace
[AMI product policies](https://docs.aws.amazon.com/marketplace/latest/userguide/product-and-ami-policies.html),
rechecked before each submission. The source AMI is built in, or copied into and owned by, the seller's
account in `us-east-1`. The seller account is a commercial account paired with a GovCloud account,
and GovCloud is required for the product, so the image carries no commercial-only endpoint or ARN.

Submitting a version, and moving a listing between Limited and Public, are outward acts that need
George's go-ahead each time.

**[Usage instructions](https://docs.aws.amazon.com/marketplace/latest/userguide/ami-container-product-usage-instructions.html)** (up to 4,000 characters, or a link) say, first, that operating system access needs
an instance role with `AmazonSSMManagedInstanceCore` and a route to the SSM endpoints, and then cover what
AWS asks for: sensitive data, encryption at launch, key rotation, backup and recovery, health, quotas,
cost and upgrades. A backup and restore procedure appears in them only after it has been run on the
appliance. The **external dependency list** names everything the running appliance reaches outside the
instance.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-marketplace-1 | Pre-Scan Passes | Proposed | AWS's "Test this version" check succeeds on the submitted image. | Reopened 2026-12-22; needs the seller account |
| req-tap-aws-marketplace-2 | Instructions Complete | Proposed | The usage instructions cover every topic the version form asks for, put SSM access first, and describe a backup and restore that has been run on the appliance; the external dependency list names every destination the running appliance reaches. | Reopened 2026-12-22 |
| req-tap-aws-marketplace-3 | Same Build, Both Partitions | Proposed | The build and the image contain no partition-specific endpoint, ARN or Region name, so the same build runs in a commercial Region and in GovCloud. | Reopened 2026-12-22; a search over the image's configuration |
| req-tap-aws-marketplace-4 | Outward Steps Are Approved | Proposed | No version is submitted and no listing changes visibility without a recorded go-ahead from George. | |
| req-tap-aws-marketplace-5 | Encryption Is The Buyer's Duty | Proposed | The usage instructions state, before any launch step, that the buyer must turn on EBS encryption by default or choose encrypted volumes, and that the appliance does not check it. | Q14, 2026-12-22 |

### A Standalone Appliance
----
RID: `req-tap-aws-appliance`

Status: `Proposed`

A launch from the image needs only an instance type. It reads no user data, needs no instance role to
start (only to be reached, [`req-tap-aws-appliance-access`](#ssm-only-access)), finds its data volumes in
the image's block device mapping, and reads no declaration and no customer record.

TAP is in the image as a product image
([`req-tap-bake-product-image`](spec-tap-baked-instance.md#the-product-image)): every container is
preloaded by digest, and a product image installs nothing at start
([`req-tap-bake-immutable-env-2`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images)).
The baked boot record is the generic core profile with no customer data (George, Q6b, 2026-12-22); more
profiles are added later. Its identity block declares `grid_id: "mint"` and `secret_key: "mint"`
([`req-tap-bake-identity-declared`](spec-tap-baked-instance.md#the-record-declares-the-identity)).

The appliance has no declaration. Its fixed configuration (loopback serving, the passkey relying party,
`TAP_FIRST_ADMIN_LINK=none`) is part of the image, and the playbook reaches it through a separate
standalone entry point rather than by loosening the declaration's schema, where every field is required on
purpose ([`req-tap-aws-declaration`](spec-tap-deploy-aws.md#the-box-declaration)). Packages added after the
image is built wait on a declared writable package layer (Issue# 1661 - tap); until then, adding a
plugin means a new image.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-appliance-1 | Nothing Supplied | Proposed | An instance launched from the image with no user data, no instance role and no volume attached by hand reports TAP healthy on loopback (`manage.py health --set readiness`). | |
| req-tap-aws-appliance-2 | No Network To Start | Proposed | The same launch, with all outbound traffic denied, still reports TAP healthy. | Proves [`req-tap-bake-immutable-env-3`](spec-tap-baked-instance.md#the-deployed-environment-is-the-images) on this host |
| req-tap-aws-appliance-3 | Generic Record | Proposed | The baked record names no customer, deployment, hostname or credential. | |

### One Command Builds The Image
----
RID: `req-tap-aws-appliance-build`

Status: `Proposed`

One command builds the image from a public Amazon Linux 2023 x86_64 AMI, whose ID it records. AL2027 is
a [public preview](https://aws.amazon.com/linux/amazon-linux-2027/), and AWS advises production to stay on AL2023 until it is generally available. Every
input is pinned: the base image ID, the deploy commit, the product image digest, and every container
digest. The build runs the host spec's playbook in its bake phase: the operating system role, the
container engine, every container image, the compose definition and the systemd unit. It never starts
TAP, so the image holds no database, identity, secret or `.env` file.

The image's block device mapping declares two blank volumes: the data volume and the plugin data volume
(George, Q10, 2026-12-22), so the host layout and its mount gate
([`req-tap-aws-data-volume-4`](spec-tap-deploy-aws-host.md#the-data-volume)) are the same on both routes. Marketplace requires unencrypted snapshots, so the build leaves
them unencrypted. Encrypting the launched volumes is the buyer's duty (George, Q14, 2026-12-22): the
usage instructions say, before any launch step, to turn on EBS encryption by default in the Region or to
choose encrypted volumes at launch, and that the appliance does not check it, because it cannot see a
volume's encryption without an instance role it otherwise does not need. The image is
registered with IMDSv2 required (`--imds-support v2.0`) and with a name and description that match the
listing.

The build runs end to end in a GitHub Actions workflow in `tap-deploy-aws`, beside the playbook it runs
(George, Q11, 2026-12-22). It reaches AWS only through GitHub's OIDC tokens, assuming a role that highbar's
infrastructure pipelines create, `tap-ami-builder-gha`. That role trusts `tap-deploy-aws` only from a
protected `ami-build` environment, which has the maintainer as required reviewer and deploys only from
the protected `main` branch (George, Q12, 2026-12-22), and only the build workflow's own file: the repository's OIDC subject is customised to
include `job_workflow_ref`, and the trust names that workflow,
because the repository is public and trust on it alone would let a pull request assume the role. Its
rights are scoped to `tap-ami-*`. The job that assumes the role runs only the triggering `main`
commit's build entry point, with its third-party actions pinned by commit SHA, so the credentials only
ever reach reviewed code. No AWS secret is stored in the repository, the workflow or the build
host.

Clean-up runs last, following AWS's
[shared AMI guidance](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/building-shared-amis.html):
root locked; SSH host keys, `authorized_keys`, shell history and logs removed; cloud-init state, the
machine ID and any SSM registration reset; no registry login left behind.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-appliance-build-1 | One Command, Pinned | Proposed | One command builds the image; its log names the base AMI ID, the deploy commit and every image digest, and a second build from the same inputs uses the same ones. | |
| req-tap-aws-appliance-build-2 | Nothing Of TAP's State | Proposed | A mounted snapshot of the built image holds no Postgres data directory, installation state, `.env` file, SSH host key, `authorized_keys` content, shell history or registry credential, and its machine ID is empty. | |
| req-tap-aws-appliance-build-3 | Registered As Marketplace Needs | Proposed | The image is EBS-backed, HVM, x86_64, with unencrypted snapshots and IMDSv2 required. | |
| req-tap-aws-appliance-build-4 | Two Blank Volumes | Proposed | The image's block device mapping declares the data volume and the plugin data volume, both blank, and a launch with neither changed mounts each at its host-layout path. | Q10, 2026-12-22 |
| req-tap-aws-appliance-build-5 | Built On GitHub, No Stored Secret | Proposed | The image is built by the `tap-deploy-aws` workflow through OIDC from the protected `ami-build` environment; the repository, its secrets and the build host hold no AWS access key; the job that holds the role's credentials checks out only the `main` commit that triggered it and runs only that commit's build entry point, with every action pinned by commit SHA; a run from a fork or an unapproved environment cannot assume the role, and the `ami-build` environment deploys only from the protected `main` branch, so an approved run from any other ref cannot assume it either; a different workflow file, even on `main` in the same environment, cannot assume it. | X3; Q11 and Q12, 2026-12-22 |

### First Boot On The Appliance
----
RID: `req-tap-aws-appliance-first-boot`

Status: `Proposed`

The playbook's first-boot phase runs once per instance, from the systemd unit, with no network fetch.
It prepares the data volumes in the host spec's fixed layout
([`req-tap-aws-data-volume`](spec-tap-deploy-aws-host.md#the-data-volume)), refusing a volume that has a
filesystem without that layout and never formatting one. It mints the database bootstrap password
locally, then starts the stack. The initializer mints the grid id and the secret key into
`installation/` ([`req-tap-bake-minted-secrets`](spec-tap-baked-instance.md#the-install-mints-what-it-can-generate)).
Nothing is read from Secrets Manager. The left-out pieces of the Terraform box are not run: the
checkout, the container-credentials endpoint, record fetching, the load balancer settings and `sshd_local`.

The stack refuses to start when `/var/lib/tap` is on the root volume, as on every box.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-appliance-first-boot-1 | Two Launches Share Nothing | Proposed | Two instances launched from one image have different machine IDs, grid ids, secret keys and database passwords, and neither carries an SSH host key from the image. | |
| req-tap-aws-appliance-first-boot-2 | Survives Reboot And Stop | Proposed | After a reboot, and after a stop and start, the grid id, the admin and the data are unchanged and first boot does not run again. | |
| req-tap-aws-appliance-first-boot-3 | No Secrets Manager | Proposed | First boot and serving make no Secrets Manager call. | |

### SSM Only Access
----
RID: `req-tap-aws-appliance-access`

Status: `Proposed`

Operating system access is AWS Systems Manager only (George, 2026-12-22): no SSH and no operating system
usernames or passwords. The image has no sshd running and no EC2 Instance Connect, and root is locked.
An operator's Session Manager shell runs as `ssm-user`, which has `sudo`, which meets AWS's requirement
that Linux users can get full administrative access. Reaching the instance needs an instance role with
`AmazonSSMManagedInstanceCore` and outbound access to the SSM endpoints; TAP starts without it, but
nobody can reach TAP until one is attached.

TAP listens on loopback only. The web UI is reached by SSM port forwarding from the operator's computer
to `localhost`, which needs the AWS CLI, its Session Manager plugin and permission to start sessions. On
this route port forwarding is the supported road, not the diagnostic one it is on the Terraform box
([`req-tap-aws-access`](spec-tap-deploy-aws-host.md#declared-access-channels)). No web port is open, so
the first version needs no hostname and no certificate.

AWS's published vetting route for Linux images is SSH, and its SSH rules apply to "AMIs providing SSH
access". The version form calls the scanning port
[optional](https://docs.aws.amazon.com/marketplace/latest/userguide/single-ami-versions.html).
Whether an image with no SSH passes is unproven until "Test this version" runs on it
([decision M2](#open-decisions)).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-appliance-access-1 | No SSH | Proposed | On a launched instance no sshd process runs, nothing listens on TCP 22, Instance Connect is not installed, and root's password is locked. | |
| req-tap-aws-appliance-access-2 | Nothing Listens Outside | Proposed | A port scan from outside the instance, with a security group that allows all inbound traffic, finds no open port. | |
| req-tap-aws-appliance-access-3 | SSM Shell And Forward | Proposed | With an SSM instance role attached, a Session Manager shell opens and `sudo -n true` succeeds in it, and port forwarding shows TAP's sign-in page at `http://localhost:<port>` on the operator's computer. | |

### The First Admin On Localhost
----
RID: `req-tap-aws-appliance-first-admin`

Status: `Proposed`

The initializer issues no link (`TAP_FIRST_ADMIN_LINK=none`,
[`req-tap-bake-initializer-10`](spec-tap-baked-instance.md#one-initializer-per-installation)). An operator,
in a Session Manager shell, runs one short command that wraps
`manage.py enroll_admin --if-admin-exists refuse --print-token` in `web`, and opens the one-time link
through the port forward. If the buyer records Session Manager sessions, the transcript holds the link; that
is accepted on the conditions Q65b set for the Terraform box (George, Q15, 2026-12-22): the operator
redeems it at once and confirms it is spent. The command needs no email address: AWS forbids
[requiring personal information](https://docs.aws.amazon.com/marketplace/latest/userguide/aws-marketplace-listing-checklist.html)
to use the product, so `enroll_admin` must accept no `--email`.

Passkeys work on `http://localhost` because browsers treat it as a secure context
([Chromium's rule](https://chromium.googlesource.com/chromium/src/+/main/content/browser/webauth/origins.md)). The image sets
`TAP_PASSKEY_RP_ID=localhost` and `TAP_PASSKEY_ORIGIN` to the exact scheme, host and port. The port is one
fixed local port chosen at build time: the operator command prints the port-forwarding command for that
port beside the link, so the origin, the tunnel and the link always agree. A passkey made
on `localhost` does not work at a later real hostname, so an admin re-enrols if the installation later
gains one. TAP requires secure cookies when debug is off; the browsers whose behaviour over
`http://localhost` has been tested are named in the usage instructions.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-appliance-first-admin-1 | One Link, Once | Proposed | The operator command prints a link that enrols an admin once; a second use is refused; with an admin present the command refuses. | |
| req-tap-aws-appliance-first-admin-2 | No Link In A Log | Proposed | After first boot, the operator command, the link's redemption and the refused second use, no container log, request log or journal entry contains the link or its token. | The operator's own Session Manager transcript is the one exception, extended to the appliance under the same conditions (George, Q15, 2026-12-22; see `-6`) |
| req-tap-aws-appliance-first-admin-3 | No Email Required | Proposed | The operator command succeeds with no email address supplied. | |
| req-tap-aws-appliance-first-admin-4 | Browsers Named | Proposed | The first admin enrols and signs in through the port forward in each browser the usage instructions name. | |
| req-tap-aws-appliance-first-admin-5 | One Origin | Proposed | The port in the image's `TAP_PASSKEY_ORIGIN`, the port in the forwarding command the operator command prints, and the port in the printed link are the same, and enrolment through that tunnel succeeds. | |
| req-tap-aws-appliance-first-admin-6 | Redeemed At Once, Then Spent | Proposed | The usage instructions tell the operator to open the printed link at once and then confirm it is spent; in the end-to-end test the link is redeemed within the same session that printed it, and a second use is refused. | Q15 extends Q65b's transcript exception to the appliance on these conditions |

### The Image Is Scanned
----
RID: `req-tap-aws-appliance-scan`

Status: `Proposed`

Every candidate image is scanned before it is offered: the operating system and every container, for
vulnerabilities, and the mounted snapshot, for secrets. AWS does not name its own scanner, so a clean local
scan is a good sign, not a guarantee; "Test this version" is the real check. A listed image must stay free
of critical and high findings, so the build is cheap to rerun on new patches.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-aws-appliance-scan-1 | No Critical Or High | Proposed | Trivy or Amazon Inspector reports no unpatched critical or high finding in the image's operating system or in any of its containers. | |
| req-tap-aws-appliance-scan-2 | Secrets Scan Clean | Proposed | A secrets scan of the mounted snapshot finds nothing. | |

## Future

**CloudFormation delivery.** AWS allows a
[CloudFormation template](https://docs.aws.amazon.com/marketplace/latest/userguide/cloudformation.html) to be added to an AMI product in a later
version. It would create the SSM instance role and the security group the usage instructions now ask the
buyer for.

**The Terraform launch selecting this image.** The Terraform module could offer the Marketplace image as
the instance's AMI, in place of stock Amazon Linux plus first-boot configuration (George, 2026-12-22).
The two routes would then share one image and differ only in what Terraform adds around it.

**Hostnames and certificates.** The first version serves only `localhost`. A later version offers, in
order: the buyer's own certificate, then ACME, then a load balancer, reusing the TLS edge
([`req-tap-aws-tls-edge`](spec-tap-deploy-aws-host.md#the-tls-edge-tap-nginx)).

Left out of the first image: an on-box agent, a FedRAMP VDR profile, a demo selector, Secrets Manager
entries, automated backups, host FIPS, arm64 and a runtime product-code check. None is needed for AWS's
automated checks; host FIPS is not claimed in the listing.

## Open Decisions

| # | Decision | Recommendation | Failure impact |
| --- | --- | --- | --- |
| M1 | One data volume or two in the image (the host layout has a separate plugin data volume, `req-tap-aws-data-volume-4`) | Ruled 2026-12-22 (George, Q10): two blank volumes in the block device mapping. The first "Test this version" run checks that AWS accepts a two-volume image | Ruled |
| M2 | Whether an image with no SSH passes AWS's check | Run "Test this version" on an early build as soon as the seller account exists; if AWS rejects it for lacking SSH, bring that result to George rather than adding SSH | Building the whole route before learning it is rejected |
| M3 | Whether plain hourly pricing needs metering code | None: AWS bills hourly by instance type; recheck the [pricing page](https://docs.aws.amazon.com/marketplace/latest/userguide/pricing-ami-products.html) before submission, against D15 in the parent spec | A missing metering call found at review |
