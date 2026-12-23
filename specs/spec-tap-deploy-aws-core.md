# TAP On One AWS Instance: What TAP's Own Code Implements

The single-instance AWS deployment's specs live in
[unified-systems-com/tap-deploy-aws](https://github.com/unified-systems-com/tap-deploy-aws/tree/main/specs)
since 2026-12-23 (Q16; Issue# 2109 - tap), as that repository's canon. The six requirements here stay in
tap because TAP's own code cites them, and for four of them its tests too
(`boot-record`, `runtime`, `secrets`, `tls-edge`). They moved here unchanged from
`spec-tap-deploy-aws.md` and `spec-tap-deploy-aws-host.md`; only link targets changed, and their
identifiers are unchanged.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-aws-tls | [TLS Modes](#tls-modes) | Proposed | An internal ALB with an ACM certificate (recommended), or ACME HTTP-01, ACME DNS-01 (Route 53), customer-supplied, ACM exportable, Private CA, or the customer's terminator; one declared |
| req-tap-aws-boot-record | [Booting A Customer Record](#booting-a-customer-record) | Proposed | A required `boot_record` variable: a git commit and sha256, a private repo's token named beside it; fetched, verified, bind-mounted; not hermetic |
| req-tap-aws-secrets | [Secrets From Secrets Manager, In Memory Only](#secrets-from-secrets-manager-in-memory-only) | Proposed | The record's `secrets` section points at Secrets Manager; values live only in TAP's memory; a scoped container-credentials endpoint |
| req-tap-aws-runtime | [The Staging Runtime](#the-staging-runtime) | Proposed | A staging definition of the reference compose under one systemd unit; images by digest, no build, durable Postgres; TAP's code from a checkout on the data volume, venv and cache as stamped named volumes |
| req-tap-aws-first-admin | [The First Admin Comes From The Identity Provider](#the-first-admin-comes-from-the-identity-provider) | Proposed | `TAP_FIRST_ADMIN_LINK=none`; the first admin comes from the IdP; break-glass is `enroll_admin` in a native Session Manager shell |
| req-tap-aws-tls-edge | [The TLS Edge (`tap-nginx`)](#the-tls-edge-tap-nginx) | Proposed | `tap-nginx`, a buffering terminator in front of gunicorn, inside the crypto-BOM; FIPS cipher policy |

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
[Development](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#development).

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
  ([Authorization Boundary Documentation](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#authorization-boundary-documentation) (deferred, Issue# 1527 - tap)).

**The ALB's health check.** An ALB target health check needs an unauthenticated path that returns
200. `tap-nginx` answers a fixed path itself, from its own configuration, and never forwards it to
TAP, so TAP gains no unauthenticated route ([`req-tap-health-exposure`](spec-tap-health-v0.md#tiered-exposure-and-projections)).
It says only that `tap-nginx` is up. TAP's own health is read with `manage.py health` over the declared
channel by the pipeline and the X1 check, and later by the host probes
([Health, Metrics And Alarms](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#health-metrics-and-alarms) (deferred, Issue# 1524 - tap)). With one target,
an ALB whose target is unhealthy fails open and routes to it anyway, so nothing more is needed. `/healthz`
stays parked for the single box (ruled 2026-12-03); whether it returns is decided with the RDS / multi-box
option (Issue# 1516 - tap), and then only as the scorecard projection, reachable only from the ALB's
security group.

**No public DNS.** A box with no public name uses `terraform-alb` with a public name in a private
zone or a Private CA certificate, `private-ca`, `customer-supplied`, or
`acme-dns-01-route53` with a public zone that holds only the TXT record. A box reachable only through
port forwarding is a diagnostic road, not a TLS mode ([Declared Access Channels](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#declared-access-channels)).

**ACME is an outbound dependency.** The ACME modes need the CA's directory reachable, which strict
egress must then allow by name. Let's Encrypt's certificate lifetimes are shrinking (the default
profile moves to 64 days on 2027-02-10 and 45 days on 2028-02-16), so renewal must be automatic and
watched ([Renewal Is Watched](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#renewal-is-watched) (deferred, Issue# 1522 - tap)), never a calendar task. The ACME client is a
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

### Booting A Customer Record
----
RID: `req-tap-aws-boot-record`

Status: `Proposed`

The box boots one boot record ([`spec-tap-boot-v0.md`](spec-tap-boot-v0.md)) that the customer
provides: plugins, auth, population and the secrets it needs, in TAP's own validated format. For the
first pass the customer writes a full record. Layered overlays on a product record are deferred.

The record lives in its own git repository ([Three Repositories](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#three-repositories)), and the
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
([First Boot Mints Everything](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#first-boot-mints-everything), steps 3 and 4).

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
([Ingress And Egress](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#ingress-and-egress)).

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
| req-tap-aws-boot-record-3 | Changed Only By An Update Run | Proposed | Merging a new `boot_record` into the environment repository and rebooting the box, without an update run, leaves the box on the old record; the update run then boots the new one. | Same rule as [The Box Declaration, criterion 6](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#the-box-declaration) |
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
Pod Identity use. The credentials are for the app secrets role ([Narrow Roles](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#narrow-roles)),
which may only call `secretsmanager:GetSecretValue` on the declared prefix. `imds.containers` stays
`denied` ([IMDSv2 Only, Hop Limit Declared](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#imdsv2-only-hop-limit-declared)), so no container holds the instance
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

Phase 1 runs a **staging** runtime ([Phase 1 Is Staging](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#phase-1-is-staging), aws-box Q96d,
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
([The Data Volume](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#the-data-volume)). tap is a public repository, so this clone needs no
credential; pushing back is the operator's credential, never the box's. The runtime definition bind-mounts
the checkout read-write at
`/app` in every app container, as the development compose mounts a worktree. The image supplies the
runtime: the interpreter, the pinned FIPS provider, the system libraries and the wheel seed. The checkout
supplies TAP's code and its `uv.lock`. From then on the checkout belongs to the people who work on the
box ([Working On The Staging Box](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#working-on-the-staging-box)): the playbook does not converge it, drift
does not report edits in it, and only an update moves it
([Updating TAP On The Box](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#updating-tap-on-the-box)).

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
| `POSTGRES_PASSWORD: bootstrap-replaced-at-first-start`, a constant in a public file | A random bootstrap password generated on the box at first boot ([First Boot Mints Everything](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#first-boot-mints-everything)) |
| `TAP_SERVE_PROFILE: development` | `production` ([`req-tap-serving-delta`](spec-tap-serving.md#the-devprod-delta-is-enumerated)) |
| `/app/logs` on a 64 MB tmpfs | `/app/logs` on the data volume, because file logs and boot run records belong in a backup ([`req-tap-backup-logs`](spec-tap-backup.md#file-logs)) |
| Port published on loopback for a laptop | gunicorn reachable only from the TLS edge, the containers at fixed addresses on the declared app subnet (aws-box Q87); Postgres published nowhere |
| Named volumes in the engine's store | Installation state in bind mounts into the data volume's fixed layout ([The Data Volume](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#the-data-volume)); only the venv and uv cache stay named volumes |
| TAP's code from the image's `/app` | The checkout at `src/tap/` on the data volume, bind-mounted read-write at `/app` (phase 1) |
| No venv or cache volume | Writable `venv` and `uv_cache` named volumes, with the image-stamped seed (phase 1) |
| No restart policy | Restart on failure for every service, and the whole stack under one systemd unit ordered after the data volume's mount and the engine |
| Writable root | `web`'s root is not made read-only in phase 1: it writes to the checkout, the venv and the cache. `/run/tap-gunicorn` stays a tmpfs as it is today. The read-only root (`req-tap-bake-immutable-env-1`) arrives with the hardened phase; the edge already runs read-only ([`req-tap-aws-tls-edge`](#the-tls-edge-tap-nginx)) |
| No logging section | The declared log driver ([Structured Logs Leave The Box](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#structured-logs-leave-the-box) (deferred, Issue# 1521 - tap)) |
| `max_connections=162`, `max_locks_per_transaction=512` as literals | The shipped `tap-db` configuration, unchanged; no lock-table override after `tap#1348` ([Postgres In The Shipped Container](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container)) |

**The app containers.** The containers that run TAP's code against the database are the **app
containers**. Today there is one, `web`, which runs gunicorn and the Steady Queue supervisor side by
side (`docker/entrypoint.sh`). Splitting the queue workers and the scheduler into their own containers
from the same image is `tap#632`, the next build after `tap#1348` (ruled 2026-12-02). So that the split
needs no rework here, every rule in this spec, and in the host spec in tap-deploy-aws
([`spec-tap-deploy-aws-host.md`](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md)), that stops, starts, updates, fences, rolls back or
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
([Restores Are Tested On A Schedule](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#restores-are-tested-on-a-schedule) (deferred, Issue# 1525 - tap)): a self-test executes restored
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
contract row ([The Deployment Contract](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#the-deployment-contract)), not a check for this deployment. The
`preflight` worker is one more queue process, so the derived connection budget
([Postgres In The Shipped Container](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#postgres-in-the-shipped-container)) counts it. After `tap#632`, stage 3 is starting the
worker and scheduler containers, which the host does only after the gate.

The systemd unit is the only way the stack starts. It starts on boot, stops `web` before `db` on
shutdown within the container stop allowance that
[`req-tap-serving-budgets`](spec-tap-serving.md#the-four-time-budgets) derives, and refuses to start
when the declaration is missing or invalid.

The definition is a Compose file run by the Docker Compose plugin, under one systemd unit that runs
`docker compose up` and `docker compose down` (ruled 2026-12-01). Compose is the same shape as the
reference compose, and it updates one service while the other keeps running (`docker compose up -d
--no-deps db` leaves `web` alone), which [Updating The Database Container](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#updating-the-database-container)
relies on.

Compose is not packaged in the AL2023 repositories (see [Development](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#development)), so the playbook installs one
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

### The First Admin Comes From The Identity Provider
----
RID: `req-tap-aws-first-admin`

Status: `Proposed`

Today the initializer's Finish prints a one-time admin enrolment link to stdout on first activation,
valid for an hour (`tap/initialize.py`, `[i1a6]`). On a laptop that is fine. On the box, stdout is a log
other people read, so the link, a bearer credential for the first admin, must not be printed there.

On the box the initializer issues **no** link: the box declares `TAP_FIRST_ADMIN_LINK=none`
(`req-tap-bake-initializer-10`). The first admin comes from the identity provider
instead ([Identity Provider At First Boot](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#identity-provider-at-first-boot)): the record's `initial_admins`, or a
`group_roles` mapping to `tap_admin`, makes the right person an admin on their first sign-in, and a group
mapping counts as a declared admin path for TAP's last-admin rule (Issue# 1514 - tap). There is no
first-admin secret, no enrolment play and no Secrets Manager grant for one (ruled 2026-12-03).

**Break-glass.** When the identity provider is broken or misconfigured, an operator opens a native Session
Manager shell (the break-glass path, [Declared Access Channels](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#declared-access-channels)), runs
`manage.py enroll_admin --if-admin-exists add --print-token` inside `web`, redeems the link immediately,
then confirms it is spent (a second use is refused). The link is single-use and short-lived. It does appear in that session's recorded transcript, which is
accepted: by the time anyone could read the transcript, the link is used or expired. Further admins are
invited inside TAP by an admin.

A passkey enrolled on the box, through break-glass or later by an admin, is bound to the declared
`hostname` as its relying-party ID, and the IdP's redirect URI is registered for it too. Changing the hostname later orphans every passkey, so the
declaration's `hostname` is a field the box refuses to change once a passkey exists
([The Box Declaration](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#the-box-declaration)).

**A box with no identity provider (George, Q135 a, 2026-12-07; Backlog: no deployment needs it yet).**
A box may run with passkeys only: the boot record's `auth` section declares no provider and
`local_password_enabled: false`, and the declaration's `login_url` names TAP's passkey page
(`/auth/passkey/login/`). TAP closes self-registration on every install (`is_open_for_signup` is false),
so on such a box a person gets an account only from a one-time passkey invitation.

The first admin's road is then a declared choice, never inferred from the record: when this is built,
the declaration gains a required `first_admin`, with no default (it is not in the first-pass schema and
not in [the declaration's field table](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#the-box-declaration) until then), which is `idp` (the first admin comes from the identity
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
and the result recorded in [Development](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws.md#development), so the slow-body question is settled by measurement.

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
FIPS provider (3.5.9, `fips.so`, see [FIPS On The Box](https://github.com/unified-systems-com/tap-deploy-aws/blob/main/specs/spec-tap-deploy-aws-host.md#fips-on-the-box)), which `openssl list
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
