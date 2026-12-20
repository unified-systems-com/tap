# SAML Sign-In Specification

Status: `Proposed`. Owner rulings Q132–Q135 are in; no code is built until George approves this spec.

- Origin: atc2's Q132, where George answered "Q132a - it's Enterprise, latest release." and "b SAML".
- Reframed by Q133, where George ruled that this is "just a standard saml thing next to oidc, we should be able to just slap in the allauth plugin and configure it and go" (S8), and "if we can do this all as a base saml implementation and not have to build anything teleport specific let's do that first" (S12).
- Settled by Q134: "134a keep tap's, b we want people to only have to log in once - to teleport, then tap will accept that. if that means that teleport is the saml provider that's the easy path. we're not worrying about how someone gets to the host via teleport. c yes".
  - (a) TAP keeps its own session length; nothing SAML-specific changes it.
  - (b) The goal is one sign-in: a person signs in to the IdP once and TAP accepts it. How a person or an agent reaches the host is out of scope.
  - (c) `tap_grid/specs/spec-grid-user-saml-BACKLOG.md` is folded in here and marked superseded ([Folded From The SAML Backlog Spec](#folded-from-the-saml-backlog-spec)).
- Settled by Q135: "q135 all of the recs, just go". The metadata fetch waits at most 10 s, fetched metadata is kept 1 hour, redirects are refused, and v0 has no record-declared CA bundle (S13, S14).

## Philosophy

SAML is a second standard sign-in type beside OpenID Connect. Like `openid_connect`, it is allauth's stock provider, configured from the boot record. TAP adds no SAML protocol code, only policy: which IdP is trusted, which attribute is the identity key, who may sign in, and which person each identity is.

The aim is one sign-in (Q134b): a person who has signed in to the IdP reaches TAP signed in, with no second prompt and no TAP login page.

Nothing in this spec is specific to one IdP. Teleport's SAML IdP is the first one it is tested against, and [First IdP: Teleport](#first-idp-teleport) gives its configuration as an example.

Every choice an instance makes is declared in its boot record and validated at boot. Nothing is inferred from the environment, from an absent field, or from a library default (Q85c, explicit over silent defaults).

## Sources

Each claim carries a marker:

- **read**: seen in a source;
- **inferred**: reasoned from the sources;
- **to verify**: needs a real IdP or the pinned package.

The sources:

- django-allauth 65.23.0, `allauth/socialaccount/providers/saml/{provider,utils,views,urls}.py`. TAP pins `>=65.23.1,<65.24`, so the build re-reads the pinned copy.
- python3-saml 1.16.0 (the current PyPI release, sdist read 2026-12-14): `onelogin/saml2/constants.py`, `idp_metadata_parser.py`.
- TAP origin/main 078e2e53:
  - `tap_auth/adapter.py`, `tap_auth/providers/{base,openid_connect}.py`, `tap_auth/allauth_surface.py`, `tap_auth/boot.py`
  - `tap_auth/specs/spec-tap-auth-v0.md`, `tap_auth/schemas/auth-boot-section.schema.json`
  - `Dockerfile`, `pyproject.toml`, `tap/fips.py`
  - `specs/spec-tap-serving.md` (`req-tap-serving-proxy-1`)
  - `docs/misc/doc-plugin-dependency-scoping-backlog.md`
- Teleport docs, fetched 2026-12-14 (for the Teleport example only): `identity-governance/idps/saml-guide.md`, `reference/access-controls/saml-idp.md`, `identity-governance/idps/saml-attribute-mapping.md`, `identity-governance/idps/saml-idp-rbac.md`, `enroll-resources/application-access/protect-apps/connecting-apps.md`.

## What allauth's SAML provider already does

All of the following is **read** from allauth 65.23.0 unless marked. It is what "slap in the allauth plugin and configure it" gets, and it decides what TAP must still write.

- **One app per IdP.** Each IdP is a `SocialApp` under provider `saml`, addressed by its `client_id` (the "organization slug"). Its routes are `saml/<slug>/login/`, `acs/`, `acs/finish/`, `sls/` and `metadata/`.
- **IdP trust, two modes.**
  - `idp.metadata_url` plus `idp.entity_id`: the IdP's metadata is fetched with python3-saml's `parse_remote` and cached in Django's cache. The fetch happens when a login is built and the cache is empty. The defaults are a 10 s fetch timeout (`metadata_request_timeout`) and a 4 h cache (`metadata_cache_timeout`).
  - Or `idp.entity_id`, `idp.sso_url` and `idp.x509cert` stated directly.
  - The fetch verifies the server's TLS certificate against the system trust store (python3-saml's `validate_cert=True` default, which allauth does not change). It uses `urllib`, which follows HTTP redirects (**inferred** from `urllib.request.urlopen`'s default handlers).
  - A fetch failure is not caught. It propagates from `build_auth` into the login and ACS views (**inferred**: no handler around `fetch_metadata_url_config`).
- **The identity key.** `extract_uid` takes `uid` from `attribute_mapping`. If the mapped attribute is absent, it silently falls back to the NameID.
- **Attribute mapping.** `attribute_mapping` maps allauth's fields (`uid`, `email`, `email_verified`, `first_name`, `last_name`, `username`) to SAML attribute names. Only the first value of each attribute is kept. Without it, allauth uses its own default mapping.
  - If no email was mapped and the NameID format is `emailAddress`, the NameID silently becomes the email.
  - `extra_data` holds every attribute with all its values (`get_attributes()`), so a multi-valued attribute such as a role list is available there whole.
- **No group gate and no role mapping.** allauth's SAML provider has neither. TAP's adapter already has both, for any provider type (below).
- **Security settings.** allauth builds python3-saml's security block from an `advanced` dict. Its defaults: `strict` true, `want_assertion_signed` false, `want_message_signed` false, `reject_deprecated_algorithm` true, `reject_idp_initiated_sso` true, `want_name_id` false, `want_attribute_statement` true, SHA-256 signature and digest.
- **Request state.** An SP-initiated login stashes its request id in the session, and `finish_acs` unstashes it once against the Response's `InResponseTo`. There is no cache of assertion IDs.
- **ACS.** The ACS view is CSRF-exempt. It stores the POST, the raw `SAMLResponse` included, in a separate temporary session (`LoginSession`, a row in Django's session store under its own cookie), then redirects to `acs/finish/`. `finish_acs` reads that session and deletes it before doing the checks (`acs_session.delete()`, **read**). The ACS URL, the SP metadata and the AuthnRequest's ACS URL are all built from the request's `Host` header (`build_sp_config`, `request.build_absolute_uri`, **read**).
- **State consumption is not atomic.** `statekit.unstash_state` reads the session's stashed states, deletes the one it finds, and saves the session (**read**). With TAP's database session backend (`SESSION_ENGINE = ...backends.db`, **read**) nothing locks the session row between that read and that save, so two overlapping `finish_acs` requests in one browser session can both find the same state (**inferred**). Locking the row is not enough either: Django saves the whole session dict, so any concurrent request in that browser that loaded the session before the consume can write the consumed state back when it saves (**inferred** from `SessionBase.save` writing the full encoded dict).
- **State is namespaced by provider.** Each stashed state carries the provider's `sub_id`, and `unstash_state` returns it only when `stashed_state[2] == provider_id` (**read**). `sub_id` is `app.provider_id or app.provider` (`providers/base/provider.py`, **read**). TAP's provider wiring already sets `provider_id` to the TAP provider id on every APPS entry (`tap_auth/providers/wiring.py`, **read**), so with that set for `saml` entries too, two SAML providers do not share a namespace. Without it every SAML app's `sub_id` would be `saml`.
- **SP entity ID** is `advanced`-independent: `sp.entity_id` if set, otherwise the metadata URL built from the request's host.
- **Clock skew** is python3-saml's `ALLOWED_CLOCK_DRIFT = 300` seconds (**read**, 1.16.0).

## What TAP already has for any provider

- **The provider framework** (`req-tap-auth-providers`): `validate_config`, `resolve_secrets`, `self_test`, `build_allauth_settings`. Two types exist today, `openid_connect` and `github_oauth`.
- **The social adapter** (`tap_auth/adapter.py`) is the chokepoint for every social login:
  - `pre_social_login` runs the provider's `evaluate_access` before any user exists;
  - it refuses a new identity whose verified email matches an existing user (linking disabled);
  - `required_groups` and `group_roles` read the claim named by `groups_claim` and accept a list (`OpenIdConnectProvider.groups`);
  - `save_user` writes the `ExternalIdentity` row.
- **A gap this spec must close.** `auto_provision: false` does not mean "no sign-up" today. allauth then sends a new person to its social signup form, and `socialaccount_signup` is still served, deferred to tap#705 (`allauth_surface.py`, **read**). `auto_provision` also defaults to true when unstated (`ProviderConfig.from_dict`, **read**).

## Requirements

| RID | Section | Status | Summary |
| --- | --- | --- | --- |
| req-tap-auth-saml-dependency | [Dependency And Image](#dependency-and-image) | Proposed | allauth's `saml` extra in every image, with `xmlsec` and `lxml` built from source against the image's own libxml2, xmlsec1 and OpenSSL, so the FIPS provider governs SAML signature checks |
| req-tap-auth-saml-provider | [The saml Provider Type](#the-saml-provider-type) | Proposed | A generic `saml` provider type beside `openid_connect`, on allauth's stock SAML app, with IdP metadata fetched from a declared URL and every allauth setting stated |
| req-tap-auth-saml-identity | [Identity And Linking](#identity-and-linking) | Proposed | The key is provider id plus a declared subject attribute; no sign-up; the record links its first operator at boot, and a command links others |
| req-tap-auth-saml-assertion | [Assertion Checks](#assertion-checks) | Implemented | Signed assertion required, strict mode, SP-initiated only, single-use request state, 300 s skew |
| req-tap-auth-saml-lockdown | [Single Sign-In Method](#single-sign-in-method) | Proposed | A record can declare a SAML provider the only way in: every other login method stated on or off, and the login wall's page shows that provider's one button, which POSTs to the IdP, so one IdP sign-in is the only sign-in (Q183) |
| req-tap-auth-saml-session | [Session And Logout](#session-and-logout) | Proposed | TAP keeps its own session length; logout sends the person to a declared IdP logout URL |
| req-tap-auth-saml-e2e | [End-to-End Lane](#end-to-end-lane) | Implemented | An opt-in lane signs a real browser in through a real SAML IdP (Keycloak) to a TAP served behind its own TLS edge, and refuses an unlinked IdP user |

---

### Dependency And Image
----
RID: `req-tap-auth-saml-dependency`

Status: `Proposed`

#### Implementation

- **The pin.** `pyproject.toml` goes from `django-allauth[socialaccount]>=65.23.1,<65.24` to `django-allauth[socialaccount,saml]>=65.23.1,<65.24`.
  - The extra brings `python3-saml`, `xmlsec` (the Python binding to libxmlsec1), `lxml` and `isodate`. None was in `uv.lock` before this requirement's first change (**read**, 2026-12-15); the four are locked now, with the versions below.
  - Each is pinned through the lock, with a reviewed inventory like the allauth bump's.
- **Built from source, as `cryptography` is.** The image builds `cryptography` with `--no-binary` against the system OpenSSL, so one OpenSSL, governed by the FIPS provider, serves the process (`Dockerfile` header, `[tool.uv] no-binary-package`, **read**). `xmlsec` and `lxml` join that list.
  - The lock picks `python3-saml` 1.16.0, `xmlsec` 1.3.18, `lxml` 6.2.1 and `isodate` 0.7.2 (**read**, `uv.lock`). An `xmlsec` wheel bundles its own libxmlsec1, libxml2 and OpenSSL; a bundled OpenSSL would be a second crypto core in the process, outside the FIPS boundary. Built from source, the installed distributions are tagged `linux_*` and carry no `.libs` directory (**tested**).
  - `lxml` must link the same libxml2 as `xmlsec`; python-xmlsec refuses a mismatch at import. Built from source, both report libxml2 2.15.4 (**ran**).
  - The `base` stage adds `xmlsec`, `xmlsec-openssl`, `xmlsec-dev`, `libxml2-16`, `libxml2-dev`, `libxslt` and `libxslt-dev`, pinned to exact revisions and tracked by Renovate's apk group. Wolfi's `xmlsec` and `xmlsec-openssl` 1.3.13-r1 link `so:libcrypto.so.4`, the image's one OpenSSL line (**read**, APKINDEX). `libxml2-16` replaces the `libxml2` package an earlier dependency pulled in.
- **The FIPS self-check sees SAML.**
  - `tap.fips` refuses a second OpenSSL core in `/proc/self/maps` (`_assert_single_openssl_core`, **read**). It sees only loaded libraries, so the boot gate imports `xmlsec` before the check. It does so on every FIPS boot, not only where a `saml` provider is configured: the gate runs in its own process (`python -m tap.fips`), so the serving process still imports `xmlsec` only where configured. After the import the process maps one libcrypto, `/usr/lib/libcrypto.so.4` (**ran**, in a FIPS image).
  - Positive control: an RSA-SHA256 signature signed and verified through `xmlsec` under `TAP_FIPS=1`. Negative control: RSA-SHA1 *signing* refused by the provider. These run in the web image's test suite (`tap_auth/tests/test_saml_dependency.py`), not in `docker/prove-fips-governs.sh`: that script is shared with the nginx and postgres images, which carry neither Python nor xmlsec.
  - **SHA-1 verification is not a FIPS refusal** (measured 2026-12-15). Under the FIPS provider an RSA-SHA1 signature made elsewhere verifies, through `xmlsec` and through the `openssl` CLI alike: FIPS 140-3 allows SHA-1 for verifying legacy signatures. So two application layers refuse SHA-1, in both FIPS modes, each tested with the other off (ruled Q159a): python3-saml's `reject_deprecated_algorithm` (-6), and TAP's own allow-list of RSA-SHA256/384/512 signatures and SHA-256/384/512 digests, run on the Response before python3-saml sees it (`tap_auth/providers/saml_algorithms.py`, -7). The ACS view that calls the check lands with the provider type.
- **OpenSSL pins.** No pin moves: xmlsec links the OpenSSL the image already pins. The `bump-openssl-fips` skill gains one line: libxmlsec1 consumes the pinned OpenSSL, so a bump re-runs the SAML controls.
- **CVE scan.** libxml2 and libxmlsec1 enter the image SBOM, the release CVE scan and `grype-nightly.yml` as system packages, and `lxml`, `xmlsec` and `python3-saml` as Python packages. Nothing is exempted. Tags only after the release CVE scan passes, as for every release.
- **In every image, active only where configured** (S1, ruled). The packages are in every image. The SAML routes are mounted, and `xmlsec` imported by serving processes, only on an instance whose record names a `saml` provider. The FIPS boot gate is the one exception: it imports `xmlsec` in its own process on every FIPS boot, so a second OpenSSL core is seen before anyone configures SAML (-1). A record that names one on an image where `xmlsec` cannot be imported fails boot (the dependency-scoping note's "fail loud at boot", **read**).
- **Future packaging.** George's stated direction is to ship SAML as an installable add-on rather than in every image (S1: "we should be able to ship this as an allauth plugin, for now i'm okay baking it in every image"). That waits on the dependency-scoping work, and nothing here blocks it: the provider type and its checks move with the package.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-dependency-1 | One OpenSSL Core | Implemented | In a `TAP_FIPS=1` image, after `xmlsec` is imported, the process maps exactly one OpenSSL core and boot's FIPS check passes. The check imports `xmlsec` on every FIPS boot, whether or not a `saml` provider is configured. A module whose import raises `ImportError` loads no library, so it adds no core and is skipped like the other optional modules; failing loud when it is missing is -4. Any other error while importing it aborts the FIPS boot (fail closed). | Amended 2026-12-18 (PR# 1985 review): the text said "with a `saml` provider configured", narrower than the gate it describes. |
| req-tap-auth-saml-dependency-2 | FIPS Governs Signatures | Implemented | Under `TAP_FIPS=1`, calling `xmlsec` directly, an RSA-SHA256 signature signs and verifies, and RSA-SHA1 signing is refused by the crypto backend. FIPS does not refuse SHA-1 *verification* (FIPS 140-3 allows verifying legacy signatures), so a SHA-1 signed assertion is refused by application policy in both modes: python3-saml's `reject_deprecated_algorithm` (-6) and TAP's algorithm check (-7). | Amended 2026-12-15 (Q138, ruled Q159a): the measured RSA-SHA1 verify passed under FIPS. |
| req-tap-auth-saml-dependency-3 | Built From Source | Implemented | `xmlsec` and `lxml` are in `no-binary-package`, and the image build fails if either resolves to a wheel. | |
| req-tap-auth-saml-dependency-4 | Fail Loud At Boot | Implemented | A record naming a `saml` provider on an image where `xmlsec` cannot be imported fails boot with the provider id and the reason. | |
| req-tap-auth-saml-dependency-5 | Scanned | Proposed | The SBOM lists libxml2, libxmlsec1, `lxml`, `xmlsec` and `python3-saml`, and the release CVE scan covers them. | |
| req-tap-auth-saml-dependency-6 | Policy Refuses SHA-1 | Implemented | With the FIPS provider not loaded, an RSA-SHA1 signed assertion is refused by the application policy (`reject_deprecated_algorithm: true`) on its own. | |
| req-tap-auth-saml-dependency-7 | TAP Refuses Weak Algorithms | Implemented | Before python3-saml validates a Response, TAP refuses it with `signature_algorithm_refused` when any `ds:SignatureMethod` inside a `ds:Signature`, at any depth, is not RSA-SHA256, RSA-SHA384 or RSA-SHA512, any `ds:DigestMethod` inside one is not SHA-256, SHA-384 or SHA-512, any `ds:Transform` or `ds:CanonicalizationMethod` inside one is not enveloped-signature, Exclusive C14N or inclusive C14N (with or without comments), a signature contains a `ds:RetrievalMethod`, an `Algorithm` is missing, a signature's `SignedInfo` names no `SignatureMethod`, or any of its `Reference` elements names no `DigestMethod`. A `ds:DigestMethod` outside every signature (RSA-OAEP key transport in an encrypted assertion) is not a signature algorithm and is not this check's. A refusal repeats the refused `Algorithm` only when it is one of the identifiers TAP knows (the allow-lists and the common weak ones); any other value is not echoed. Tested with `reject_deprecated_algorithm` off, and -6 is tested without this check, so neither layer masks the other. | Q159a. Amended 2026-12-18 (PR# 1985 review): scoped to signatures, every `Reference` checked, refusals echo only a known algorithm identifier. Amended 2026-12-18 (PR# 2017 review): transforms and canonicalization allow-listed, RetrievalMethod refused, before python3-saml verifies. |

---

### The saml Provider Type
----
RID: `req-tap-auth-saml-provider`

Status: `Proposed`

#### Implementation

- **A generic type.** `saml` is a third `providers` type beside `openid_connect` and `github_oauth`, filed under allauth's `saml` provider (`allauth_provider = "saml"`). Each TAP provider is one allauth SAML app whose slug and `provider_id` are both the TAP provider id, so allauth keeps each provider's request state apart (`sub_id`). It goes through the existing framework: `validate_config`, `resolve_secrets`, `self_test`, `build_allauth_settings` (`req-tap-auth-providers`).
- **Required fields**, with no defaults:
  - `idp_entity_id`: the IdP's entity ID. allauth needs it beside the metadata URL to pick the IdP out of the metadata.
  - `idp_metadata_url`: an `https://` URL. A plain `http://` URL is refused at boot.
  - `sp_entity_id`: TAP's entity ID as registered at the IdP. Declared, because allauth would otherwise use a URL built from the request's host.
  - `want_message_signed`: `true` or `false`, whether the IdP signs the whole Response as well as the assertion. Required with no default, because what an IdP signs differs by IdP; an absent value fails boot (Q85c). The assertion signature is required either way (Assertion Checks).
  - `subject_attribute`: the SAML attribute name that carries the identity key (see Identity And Linking).
  - `email_attribute`: the attribute name for the email, or `none` to declare that the IdP sends none.
  - `auto_provision`: must be stated, and must be `false`. The schema refuses `true` and refuses an absent field for this type.
  - `email_match`: `null` (no email auto-join), or an object stating `email_attribute`, `issuer_vouches_for_email: true`, `allowed_domains` (at least one) and `allowed_emails` (owner ruling Q216a, 2026-12-17). It mirrors `auth.idp_jwt`'s `email_match`. SAML carries no verified flag, so the operator's statement that the IdP vouches for the address is the only way it acts. The schema refuses an absent field, any other value of the vouch, and an empty domain list (Identity And Linking).
- **Optional fields:** `groups_attribute` with `required_groups`, the gate (S5, ruled: "gate yes, map later"). This reuses the adapter's `groups_claim` and `required_groups` code unchanged, with `groups_claim` set to the declared attribute name; the attribute's full value list comes from `extra_data`. `group_roles` is refused for this type in v0.
- **IdP trust comes from the metadata URL** (S3, ruled: "fetch metadata at login ... i'm fine trusting the tls / dns that get us to the metadata endpoint").
  - The signing certificate and SSO URL come from the IdP's metadata, fetched at login. The trust anchor is the TLS certificate of the metadata server, checked against the image's trust store.
  - TAP fetches the metadata itself rather than through allauth's `metadata_url` mode, because python3-saml's fetch follows redirects (S14, ruled: refuse them). TAP's fetch uses `https` only, refuses any redirect, waits at most 10 seconds, and keeps the parsed IdP block for 1 hour (S13, George's numbers). It hands allauth the parsed entity ID, SSO URL and signing certificate as an ordinary `idp` block, so allauth's own fetch never runs.
  - The fetched document is parsed with python3-saml's `OneLogin_Saml2_IdPMetadataParser.parse`, which goes through `OneLogin_Saml2_XML.to_etree` and so `xmlparser.fromstring(..., forbid_dtd=True, forbid_entities=True)` (**read**, 1.16.0 `xml_utils.py`, `xmlparser.py`). A document with a DTD or an entity declaration is refused. A test pins that, so a library change that loosens it is seen.
  - python3-saml does not check the SSO URL's scheme (**read**: `parse` copies `SingleSignOnService/@Location` as given). TAP refuses metadata whose SSO URL is not `https://`, so the browser is never sent to a plain-http IdP.
  - The two numbers are TAP constants named in this spec, not record fields. The cache length is how long a rotated or revoked IdP certificate keeps being trusted.
  - No CA bundle in the record for v0 (S14). An IdP whose certificate chains to a private CA fails the fetch; a record-declared CA bundle is backlog on tap#1954.
  - A pinned IdP certificate is backlog, as a configurable option for whoever asks: tap#1954.
  - A metadata fetch that fails is caught by TAP, logged with the provider id and reason, and shown as a sign-in-unavailable page, not a server error.
  - The live self-test fetches the metadata once and reports the IdP entity ID and signing certificate fingerprint it found, so a wrong URL is seen at boot rather than at the first login.
- **Where it is built.** `tap_auth/providers/saml.py` (the type), `tap_auth/saml_metadata.py` (the fetch), `tap_auth/saml_gate.py` (the canonical-origin gate, the algorithm check before python3-saml, and the sign-in-unavailable answer to a metadata failure), and `TapSocialAccountAdapter.list_apps`, which fills a SAML app's `idp` block from TAP's fetch only when allauth asks for that one app, so a page that lists providers never fetches.
- **The `advanced` block is written in full by TAP**, so no allauth default is relied on. The values are in Assertion Checks. The SP fields (`x509cert`, `private_key`) are left out: TAP does not sign requests or decrypt assertions (S4, ruled no). So the type has no secret, and `resolve_secrets` returns nothing.
- **`attribute_mapping` is written in full by TAP** from the declared fields: `uid` from `subject_attribute`, `email` from `email_attribute`. `use_nameid_for_email` is set false. allauth's default mapping is never used.
- **TAP's SP metadata** is served at `saml_metadata`, so an IdP can register TAP from it. The ACS URL in it is `<canonical origin>/auth/saml/<provider id>/acs/`.
- **Every SAML URL comes from the canonical origin, never from the request's `Host`.**
  - The origin is TAP's existing `canonical_origin()` (`tap_auth/origin.py`), the same one the agent OAuth issuer uses. It must be `https://`. No new field is added.
  - allauth builds the ACS URL, the SP metadata and the AuthnRequest's ACS URL from `Host` (above). `req-tap-serving-proxy-1` makes the scheme trustworthy, because the forwarded scheme header is believed only from a declared proxy. It does nothing for the host: forwarded host is not trusted (`USE_X_FORWARDED_HOST` stays off), and `ALLOWED_HOSTS` may list more than one name. So the `Host` header alone cannot be trusted to be TAP's public address.
  - TAP therefore refuses any request to the four SAML routes whose scheme, host and port are not the canonical origin's, with a 400, before allauth builds anything. The rule is the one `sp_entity_id` uses: the request's scheme (after `req-tap-serving-proxy-1`) and its `Host` header are parsed, the default port is made explicit, and scheme, host and port must each equal the canonical origin's exactly. A `Host` with another port, a longer name such as `<canonical host>.evil`, or a userinfo form such as `<canonical host>@evil` is refused. Every URL allauth builds on an accepted request is then the canonical one. Python3-saml's Destination check, which compares against the same host-derived URL, never compares against a host the client chose.
  - `sp_entity_id` must be an `https://` URL on the canonical origin, or boot fails. The check parses the URL and compares scheme, host and port with the canonical origin's, each exactly (default ports made explicit). It is not a string-prefix check: `https://tap.example.com.evil/` and `https://tap.example.com@evil/` are refused for a canonical origin of `https://tap.example.com`.
- **Routes.** `saml_login`, `saml_acs`, `saml_finish_acs` and `saml_metadata` join `req-tap-auth-allauth-surface`'s enumerated set, each with a disposition. `saml_sls` is closed: v0 does no SAML single logout. allauth's SAML provider has no `saml_callback`; its return leg is `saml_acs`, ruled by name (`tap_auth.allauth_surface.NO_CALLBACK_PROVIDERS`).
- **Installed only where configured** (S1). Settings append allauth's `saml` provider app only when the record names a `saml` provider (`tap_auth.installed.SAML_APP`), so its routes mount, and python3-saml and xmlsec import, only there. A record naming one on an image where xmlsec cannot be imported stops at settings import with the provider id and the reason (`saml_providers_needing_xmlsec`, `req-tap-auth-saml-dependency-4`); the provider's self-test reports the same as a FAIL.
- **Sign-in starts with a POST, never a GET** (owner ruling Q183a, 2026-12-17). `SOCIALACCOUNT_LOGIN_ON_GET` stays `False`, as `tap/settings.py` pins it for every provider, with or without `auth.only_provider`. A GET of `saml_login` shows allauth's confirm page and sends no one to the IdP, so a crafted link cannot start a sign-in. TAP's login page starts it with a POST form (Single Sign-In Method).
- **Sign-in start is throttled** by the passkey spec's ceremony throttle: `saml_login` counts POST, the method that starts a sign-in, at `30/m/ip` per client. A GET spends no budget, because any page can make a visitor's browser send one, matched by URL name under any namespace (`req-tap-auth-passkey-webauthn-17`, `spec-tap-auth-passkey-v0.md`, Q140c, Q144a). The ACS is not throttled there: each Response must match a request this browser's session started.
- **One signing certificate.** allauth's `idp` block takes one `x509cert`, so TAP uses the metadata's single signing certificate, or the first of several (`x509certMulti.signing`). An IdP rolling its signing key publishes both for a while; until the old one leaves the metadata, a Response signed with the new key fails. Field-check on a rotation; a multi-certificate `idp` block is backlog.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-provider-1 | Declared Fields | Implemented | A `saml` entry missing any required field (including `want_message_signed`), with an `http://` metadata URL, with an `sp_entity_id` whose parsed scheme, host or port differs from the canonical origin's (a test includes `https://<canonical host>.evil/` and a userinfo form), with `auto_provision` absent or `true`, or with `email_match` absent, missing a field, without the vouch or with no allowed domain, fails schema validation at boot. | Q85c; Q216a |
| req-tap-auth-saml-provider-2 | Settings Stated | Implemented | The built allauth app has `attribute_mapping`, `use_nameid_for_email` and every `advanced` key in Assertion Checks stated explicitly; a test reads them back. | |
| req-tap-auth-saml-provider-3 | Metadata Failure | Implemented | When the metadata URL is unreachable or returns no matching entity, login shows the sign-in-unavailable page with no server error, and the log names the provider. | |
| req-tap-auth-saml-provider-4 | Enumerated Routes | Implemented | Only the four named SAML routes serve, and only for a configured provider; `saml_sls` is closed: its route answers 403 and no single-logout handler runs. | |
| req-tap-auth-saml-provider-5 | No Role Mapping | Implemented | A `saml` entry with `group_roles` fails boot in v0. | S5 |
| req-tap-auth-saml-provider-6 | Metadata Fetch Bounds | Implemented | The metadata fetch refuses an `http://` URL and any redirect, waits at most 10 seconds for a connection and for each read, stops reading once 10 seconds have passed since it started (so an IdP that trickles bytes cannot stretch it read by read), and is not repeated by the same serving process within 1 hour of its last successful fetch. Fetched metadata with a DTD or an external entity is refused, and metadata whose SSO URL is not `https://` is refused. | S13, S14; Q232 (per process; a shared cache is backlogged as tap#2047) |
| req-tap-auth-saml-provider-7 | Canonical ACS URL | Implemented | A request to any SAML route whose parsed scheme, host or port differs from the canonical origin's gets a 400 (tested with `Host` values `<canonical host>:<other port>`, `<canonical host>.evil` and `<canonical host>@evil`, and with the scheme not https), and no host-derived URL appears in a response, the SP metadata or an AuthnRequest; on the canonical host, the advertised and requested ACS URLs are `<canonical origin>/auth/saml/<provider id>/acs/`. | `req-tap-serving-proxy-1` |

---

### Identity And Linking
----
RID: `req-tap-auth-saml-identity`

Status: `Proposed`

#### Implementation

- **The key** is the provider id plus the value of `subject_attribute`, as `req-tap-auth-external-identity` already says for SAML ("NameID or configured stable subject", **read**).
  - allauth falls back to the NameID when the attribute is absent. TAP refuses that instead: an assertion without the declared attribute is refused with `subject_missing`. There is no NameID option in v0, because no IdP in scope needs it.
  - The attribute must be stable for a person. Which attribute that is depends on the IdP, and the record says it.
- **A link is bound to the IdP and the subject attribute it was made under.** Each link records the `idp_entity_id` and the `subject_attribute` in force when it was made (columns beside the subject on the external identity). A login matches only a link whose provider id, entity ID, subject attribute and subject value all agree.
  - So repointing a provider at a different IdP (a changed `idp_entity_id` under the same provider id), or keying it on a different attribute (a changed `subject_attribute`), carries no existing link over. A value of the new attribute that happens to equal an old subject value matches nothing. The old links stop matching; nobody from the new IdP signs in as a person linked under the old one, even with an equal subject value.
  - Boot reports how many links of each provider were made under another entity ID or subject attribute, as a warning naming the provider. The operator clears them with `unlink_external_identity` and relinks with `link_external_identity`. Boot never relinks (owner ruling Q234b).
  - This is separate from signing-certificate rotation. A new certificate under the same entity ID changes nothing about links.
- **Email is a profile field**, never a key (`req-tap-auth-email-not-identity`). SAML carries no `email_verified`, so TAP treats a SAML email as unverified. It does not feed `initial_admins` or `initial_grants`, which are keyed on a verified email.
- **Email auto-join, per provider and off unless stated** (owner rulings Q184 and Q216, 2026-12-17). With `email_match` stated, an assertion whose subject has no link row at all joins the one existing active TAP user whose email is the value of `email_match.email_attribute`. The domain must be in `allowed_domains`, and the address must be on `allowed_emails` when that list is non-empty.
  - It joins no one when the attribute is absent or carries more than one value, when the address is outside the lists, or when no active user or more than one has it: a shared email joins no one.
  - It never creates a user.
  - The first join writes an `ExternalIdentity` link for that subject, bound like any link (`idp_entity_id`, `subject_attribute`). It is audited like a manual link (`[e3a3]`, naming the provider, the user and the reason `email_match`). From then on the subject signs in through the link alone; the email is not read again.
  - A link row in any state blocks the join. A deactivated link (an unlink) is never bypassed by an email match, so an unlinked person is never re-joined. A link bound to an older IdP or attribute is not replaced either: the operator clears it and relinks.
  - An explicit link always wins, because the join is tried only when no row exists.
  - With `email_match` `null`, an unlinked subject is refused `identity_not_linked`, as before.
- **Each provider type declares its link contract** (owner ruling Q182, 2026-12-16; scope Q184 and Q216). The contract says where the subject comes from, what a link is bound to, and whether email auto-join is possible. One service, `tap_auth/identity_links.py`, links, unlinks and auto-joins for every type with a contract, and refuses a type with none:
  - `saml`: subject from `subject_attribute`; bound to `idp_entity_id` and `subject_attribute`; auto-join through `email_match` with the issuer's vouch.
  - `idp_jwt` (an `auth.idp_jwt` issuer, which is not an allauth provider): subject from `user_claim`; bound to the issuer URL and user claim (`link_provider_id`); auto-join through its `email_match`, on the same rule (`req-tap-auth-idp-jwt-10`, Q184d).
  - `openid_connect` and `github_oauth`: their behaviour today (Q184a, below). No email auto-join; sign-up only through `auto_provision`.
  - allauth's own email login stays off: `SOCIALACCOUNT_EMAIL_AUTHENTICATION` is pinned `False`, so no provider joins by email outside this rule.
- **No sign-up.** The adapter's `pre_social_login` refuses an assertion whose subject is not linked to a TAP user, with the reason `identity_not_linked`, before allauth's signup step, unless the provider's `email_match` joins it to one existing user (-7). No user is ever created. So the still-served `socialaccount_signup` form is never reached from a `saml` provider. The log carries the provider id and a hashed subject. The page says an administrator must link the person.
- **The record links its first operator** (S2, ruled: "recond also link the first operator, this should be able to come up from boot ready to go").
  - A `saml` entry may carry `links: [{subject, email, roles, reason}]`.
  - At boot each link ensures a TAP user exists for that subject, writes the `ExternalIdentity` row, and grants the listed roles. It is recorded as the record's act (tap#1903's principle).
  - A link whose subject is already linked to a different user fails boot.
  - Boot never relinks a subject an operator unlinked (owner ruling Q234b). A record link whose subject has a deactivated link is skipped, its roles are not granted, and boot warns naming the provider. Only `link_external_identity` relinks.
  - A link's `subject` is the exact value: not blank, and no space at either end (owner ruling Q237b). The login path trims the asserted value, so a padded subject could never sign in; the schema refuses it at boot.
  - The last-admin invariant (`req-tap-auth-boot`) counts a link that grants `tap_admin` as a declared admin, so a record with only a SAML operator passes boot without `initial_admins`.
- **A command links others on a running instance** (owner ruling Q181c: one command for `saml` providers and `auth.idp_jwt` issuers, `--provider` naming exactly one of them, v0.8.0's idp_jwt-only flags removed; `tap_auth/identity_links.py`):

  ```
  manage.py link_external_identity --provider <id> --subject <value> --user-id <tap user id> --as <admin username> --reason "<why>"
  ```

  - It requires `auth.manage_users` and writes the `ExternalIdentity` row and an audit record.
  - It refuses a subject already linked to another user. `--user-id` is authoritative, as in `req-tap-auth-user-lookup`.
  - `unlink_external_identity` is its mirror, and also ends that user's sessions from this provider.
- **The other provider types keep their behaviour as their link contract** (owner ruling Q184a, 2026-12-17). `openid_connect` (Google) and `github_oauth` declare what they do today: no auto-join by email, and sign-up only through their stated `auto_provision`. How they sign in does not change. The contracts of `saml` and `auth.idp_jwt` are stated above (Q216).
- **This amends** `req-tap-auth-external-identity`'s "no boot/admin linking unless explicitly added later". This spec is that explicit addition, for the `saml` type only.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-identity-1 | No Sign-Up | Implemented | A valid assertion for an unlinked subject creates no user and never reaches the signup form. With `email_match` null it is refused with `identity_not_linked`; with `email_match` stated it either joins the one matching existing user (-7) or is refused. | Q85c. Amended 2026-12-18 (PR# 2015 review): agrees with -7 (Q216a). |
| req-tap-auth-saml-identity-2 | Ready From Boot | Implemented | A record whose `saml` entry links one subject with `tap_admin` boots with no `initial_admins`, and that subject's first assertion signs in as an administrator. | S2 |
| req-tap-auth-saml-identity-3 | Explicit Link | Implemented | After `link_external_identity`, the same assertion signs in as the linked user; the link carries an audit record naming the administrator and the reason. | |
| req-tap-auth-saml-identity-4 | No Email Linking Unless Stated | Implemented | With `email_match` `null`, an assertion for a new subject whose email matches an existing user is refused, not linked. | `req-tap-auth-external-identity`; amended by Q216a |
| req-tap-auth-saml-identity-5 | No NameID Fallback | Implemented | An assertion without the declared subject attribute is refused with `subject_missing`, even when it carries a NameID. | Q85c |
| req-tap-auth-saml-identity-6 | Links Bound To The IdP | Implemented | After a provider's `idp_entity_id` changes, an assertion from the new IdP with a subject linked under the old one is refused with `identity_not_linked`; after its `subject_attribute` changes, an assertion whose new attribute's value equals a subject linked under the old attribute is refused the same way; boot warns with the provider and the count of such links; after a signing-certificate change with the same entity ID, the same link still signs in. | |
| req-tap-auth-saml-identity-7 | Email Auto-Join Writes A Link | Implemented | With `email_match` stated and the subject unlinked, an assertion whose stated attribute names one active user inside the allow-lists signs in as that user and writes one active, audited `ExternalIdentity` link bound to the current IdP and attribute. The next assertion signs in through that link even after the user's email changes. No user is ever created. An address outside `allowed_domains`, or off a non-empty `allowed_emails`, an absent attribute, and an address shared by two active users are each refused with `identity_not_linked` and write nothing. | Q216a, Q216b |
| req-tap-auth-saml-identity-8 | Unlinked Is Never Re-Joined | Implemented | After `unlink_external_identity`, an assertion for that subject whose email still matches is refused with `identity_not_linked`, and the link stays deactivated. A link to another user wins over a matching email. | Q216b |
| req-tap-auth-saml-identity-9 | Every Type Declares Its Contract | Implemented | `saml`, `idp_jwt`, `openid_connect` and `github_oauth` each declare a link contract (subject source, binding fields, whether email auto-join is possible). Linking or auto-joining for a provider type with no contract is refused. `SOCIALACCOUNT_EMAIL_AUTHENTICATION` is `False`. | Q182; Q184a |
| req-tap-auth-saml-identity-10 | Boot Never Relinks | Implemented | A record link whose subject's link was deactivated by `unlink_external_identity` leaves the link deactivated at the next boot, grants none of its roles, and boot warns naming the provider; `link_external_identity` then relinks it. | Q234b |
| req-tap-auth-saml-identity-11 | Exact Record Subject | Implemented | A record link whose `subject` is blank or has a space at either end fails schema validation at boot. | Q237b |

---

### Assertion Checks
----
RID: `req-tap-auth-saml-assertion`

Status: `Implemented`

#### Implementation

TAP writes allauth's `advanced` block in full:

| Key | Value | allauth default | Why |
| --- | --- | --- | --- |
| `strict` | true | true | Destination, Audience, Issuer, time window and SubjectConfirmation are checked (python3-saml strict mode, **inferred** from its documentation) |
| `want_assertion_signed` | true | false | The assertion itself must be signed; a signed Response around an unsigned assertion is the shape of XML-signature wrapping |
| `want_message_signed` | the record's required `want_message_signed` | false | Set to what the IdP actually signs; no default. Not settled by Teleport's docs: field-filled (First IdP: Teleport) |
| `reject_deprecated_algorithm` | true | true | SHA-1 refused by policy. FIPS does not refuse SHA-1 *verification* (dependency-2), so this and TAP's own check (dependency-7) are what refuse it |
| `signature_algorithm`, `digest_algorithm` | RSA-SHA256, SHA-256 | the same | Stated |
| `reject_idp_initiated_sso` | true | true | Replay defence, below |
| `want_assertion_encrypted`, `authn_request_signed` | false | false | S4, ruled no |
| `want_name_id` | false | false | The key is an attribute |
| `want_attribute_statement` | true | true | The key is an attribute |

- **SP-initiated only.** A person starting from the IdP's app tile reaches TAP's URL, and TAP sends them to the IdP. IdP-initiated responses are refused.
  - Every accepted Response's `InResponseTo` must match request state stashed in this browser's session, used once (`unstash_redirect_state`, **read**). So a captured assertion cannot be replayed into another session, nor twice into the same one.
  - The correlation must rest on signed data. allauth calls `process_response(request_id=None)` and looks the state up by `get_last_response_in_response_to()`, the outer Response's attribute (**read**). With `want_message_signed: false` that attribute is unsigned. python3-saml compares it with a request ID only when one is passed, and compares the assertion's `SubjectConfirmationData/@InResponseTo` with it only when both are present (`response.py`, `in_response_to and irt and irt != in_response_to`, **read**, 1.16.0). A missing one in the assertion passes.
  - So TAP adds its own check after validation: the signed assertion's bearer `SubjectConfirmationData` must carry an `InResponseTo`, and it must equal the request ID whose state is consumed. Missing or different is refused with `in_response_to_mismatch`. This holds whatever `want_message_signed` says.
  - **Every confirmation check holds on one element.** python3-saml 1.16.0 loops over the assertion's `Subject/SubjectConfirmation` elements and accepts the first that passes its checks (`response.py`, `any_subject_confirmation = True; break`, **read**). Each check there passes when its attribute is absent:
    - a missing `Method` is not skipped (only a non-bearer one is);
    - a missing `InResponseTo`, `Recipient` or `NotOnOrAfter` passes;
    - `Recipient` is tested as a substring (`current_url not in recipient`).

    So the element that python3-saml accepted can lack the very fields TAP's other checks then read from a different element.
  - TAP therefore runs one check over the signed assertion's `SubjectConfirmation` elements. It accepts the login only if at least one element satisfies all of the following:
    - `Method` is exactly the bearer URI;
    - it has a `SubjectConfirmationData` whose `Recipient` equals the canonical ACS URL exactly;
    - `NotOnOrAfter` is present and not passed (with the 300 s skew);
    - `NotBefore`, if present, is not in the future (same skew);
    - `InResponseTo` equals the consumed request ID.

    Evidence split across elements is refused: no single element passes, for example one element with the right `InResponseTo` and another with the right `Recipient`. The `InResponseTo` check above is this same check.
  - **Audience must be present.** python3-saml 1.16 checks the audience only when the assertion names one (`response.py`, `if valid_audiences and sp_entity_id not in valid_audiences`, **read**), so an assertion with no `AudienceRestriction` passes it. TAP requires the signed assertion's `Conditions/AudienceRestriction/Audience` to include this provider's `sp_entity_id` (tap#1957 must-fix 1).
  - **One refusal code per failure** (tap#1957 must-fix 2). The checks run in this order, and the first that fails names the refusal:

    | Code | Failure |
    | --- | --- |
    | `audience_missing` | No `Audience` in the signed assertion names this SP |
    | `subject_confirmation_invalid` | No element has `Method` bearer and a `Recipient` equal to the canonical ACS URL |
    | `confirmation_expired` | Among those, none has a `NotOnOrAfter` that is present and not passed |
    | `confirmation_not_yet_valid` | Among those, every one within `NotOnOrAfter` has a `NotBefore` in the future |
    | `in_response_to_mismatch` | Among those in time, none has an `InResponseTo` that is present and equal to the Response's outer `InResponseTo` (the request whose state allauth unstashes). An IdP-initiated Response, with no `InResponseTo`, ends here |
    | `request_state_consumed` | The outstanding-request record for that ID, this provider and this browser session is absent: used already, started on another provider or in another session, or older than its lifetime |

  - **Where TAP's checks run.** allauth's `FinishACSView.dispatch` validates with python3-saml and completes the login in one method, with no hook between (**read**, 65.23). TAP mounts its own `saml_finish_acs` view in place of allauth's: the same sequence, with the checks above and the consume run after python3-saml's validation and before any login (`tap_auth/saml_finish.py`). The route's ruling (SERVE) is unchanged. A test pins allauth's `dispatch` by hash, so an allauth upgrade that changes it fails until TAP's copy is reviewed against it.
  - Used once has to hold under concurrency, and against a stale session save, and allauth's session-held state guarantees neither (What allauth's SAML provider already does). So the single-use check does not live in the session.
  - **The outstanding-request record.** When TAP sends an AuthnRequest, it writes one database row: the request ID, the provider id, a hash of the browser's session key, and the time. `finish_acs` consumes it with a `DELETE ... WHERE request_id = ? AND provider_id = ? AND session_key_hash = ?` and proceeds only if that statement removed the row. The database lets exactly one caller remove it; a second overlapping completion, or any later one, deletes nothing and is refused with `request_state_consumed`.
  - A session save cannot undo it, because the row is not in the session. allauth's stashed state is still read for `process` and `next`, but a login proceeds only when the row was deleted by this request.
  - The row lives at most allauth's own state lifetime (`STATE_TTL = 600` s, **read**, `statekit.py`); older rows count as absent and are swept. No new number is introduced.
  - This records TAP's own outstanding requests, not assertions the IdP sent, so it is not the assertion-ID cache S6 ruled out. It keeps nothing after a login.
  - The provider id in the row, and allauth's per-provider namespace, both refuse a completion on another provider than the one that started the login.
  - No cache of assertion IDs is added (S6, ruled no).
- **Clock skew** is python3-saml's 300 s (S7, ruled yes). The spec records the number; it is not overridden.
- **Host.** Every SAML URL comes from the canonical origin, and a request on another host is refused (The saml Provider Type). Behind a proxy, the proxy must therefore send TAP's public host, and the scheme must arrive as https through `TAP_SECURE_PROXY_SSL_HEADER` and `TAP_TRUSTED_PROXY_IPS` (`req-tap-serving-proxy-1`). Otherwise every login is refused, which fails closed.
- **Raw assertions.**
  - The only place a raw `SAMLResponse` is kept is allauth's temporary ACS session. It lives from the ACS POST to `finish_acs`, which deletes it before checking. An abandoned one expires with the session store's own cleanup. Nothing else in TAP stores a raw assertion (`req-tap-auth-external-identity`).
  - Errors are logged with the reason, never the assertion or its attributes.
  - A real assertion captured from an IdP (Field Verification) never goes into a log, an issue, a PR or a committed fixture. Committed tests use synthetic assertions signed by a test key. Anything kept from a real capture is redacted first: subject, email, other attribute values and signature values removed, only the structure left.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-assertion-1 | Unsigned Refused | Implemented | An assertion that is unsigned, signed by a key not in the IdP metadata, or wrapped (a signed Response around an unsigned assertion) is refused. | python3-saml refuses all three before TAP's checks |
| req-tap-auth-saml-assertion-2 | Audience And Destination | Implemented | An assertion for another audience, or that names no audience, is refused with `audience_missing`; one posted to another ACS URL is refused. | tap#1957 must-fix 1: python3-saml passes an assertion with no audience |
| req-tap-auth-saml-assertion-3 | No Replay | Implemented | The same Response posted twice, or into a second browser session, is refused with `request_state_consumed`; an IdP-initiated Response is refused. | |
| req-tap-auth-saml-assertion-4 | Time Window | Implemented | A confirmation past `NotOnOrAfter` plus 300 s, or with no `NotOnOrAfter`, is refused with `confirmation_expired`; one whose `NotBefore` is more than 300 s in the future is refused with `confirmation_not_yet_valid`. | S7; tap#1957 must-fix 2 adds `NotBefore` |
| req-tap-auth-saml-assertion-5 | Group Gate | Implemented | With `required_groups`, an assertion whose groups attribute names none of them is refused with the existing group-gate reason. | S5 |
| req-tap-auth-saml-assertion-6 | One Login Per State | Implemented | Two overlapping `finish_acs` requests carrying the same valid Response in the same browser session produce at most one login; the other is refused with `request_state_consumed`. | S6. Rests on one `DELETE` removing the row for exactly one caller; the test consumes twice in sequence |
| req-tap-auth-saml-assertion-7 | Temporary ACS State Only | Implemented | After `finish_acs`, whether it succeeds or fails, no session row holds the raw `SAMLResponse`, and no log line from a refused assertion contains its attribute values. | |
| req-tap-auth-saml-assertion-8 | Signed Correlation | Implemented | With `want_message_signed: false`, a Response whose signed assertion's bearer confirmation has no `InResponseTo`, or one that differs from the outer `InResponseTo`, is refused with `in_response_to_mismatch`; one whose signed `InResponseTo` names no outstanding request of this session and provider is refused with `request_state_consumed`. | tap#1957 must-fix 2: one code per failure |
| req-tap-auth-saml-assertion-9 | Stale Session Save | Implemented | After a login consumes a request, a concurrent request that loaded the session before the consume saves it (writing the old stashed state back); a later `finish_acs` with the same Response is still refused with `request_state_consumed`. | S6 |
| req-tap-auth-saml-assertion-10 | Same Provider Only | Implemented | With two `saml` providers configured, a Response for a request started on provider A, posted to provider B's ACS, is refused, and the outstanding request on A is left unconsumed. | |
| req-tap-auth-saml-assertion-11 | One Confirmation Holds All | Implemented | An assertion is accepted only when a single bearer `SubjectConfirmation` carries `Method` bearer, a `Recipient` equal to the canonical ACS URL, an unexpired `NotOnOrAfter`, no future `NotBefore`, and an `InResponseTo` equal to the consumed request ID. Evidence split across two confirmations is refused with the code of the first check no single element passes (assertion-4, -8, or `subject_confirmation_invalid`); a `Recipient` that merely contains the ACS URL, a confirmation with no `Method`, and a non-bearer one are refused with `subject_confirmation_invalid`. | tap#1957 must-fix 2 |

---

### Single Sign-In Method
----
RID: `req-tap-auth-saml-lockdown`

Status: `Proposed`

This covers Q132's "TAP reachable only through the IdP's proxy" generically. It adds no IdP-specific header check (S9, ruled no).

#### Implementation

- **`TAP_TRUSTED_PROXY_IPS` is not a lockdown.** It decides whose forwarded headers TAP believes. It does not stop anyone else connecting (`req-tap-serving-proxy-1`, **read**). "Reachable only through the proxy" is the network's job: TAP's port accepts connections only from the proxy. That belongs to the deploy (aws-box, `tap-deploy-aws`), not to this spec.
- **What TAP does: every other login method stated.** A record may declare `auth.only_provider: <id>`, naming a `saml` provider. It must then also state each of these, and boot refuses the record if any is unstated:
  - `local_password_enabled`: false, or true.
  - `passkeys_enabled`: a new field. Passkeys have no switch in the record today (**read**), and `LOGIN_URL` is the passkey page.
  - each other `providers` entry: `also_allowed: true` or `also_allowed: false`. An entry that leaves it unstated is refused. With `false`, none of that provider's routes is mounted (404) and it is not offered on any page: for an OIDC or GitHub provider its login and callback routes; for a `saml` provider `saml_login`, `saml_acs`, `saml_finish_acs` and `saml_metadata`.
- **TAP's login page offers each SAML provider** (owner ruling Q183b, 2026-12-17). The login wall's page, `/auth/passkey/login/` (`LOGIN_URL`), shows one sign-in button per `saml` provider that serves. Each button is its own form that POSTs to that provider's `saml_login` with the CSRF token and `next`. allauth's `/auth/login/` (the local password page) is unchanged. Without this, a `saml` provider has no visible way in: the page offered only passkeys and the password link.
- **The login wall under `only_provider`.** `LOGIN_URL` stays that page, and the page shows only the one button: `only_provider`'s. The passkey ceremony and the password link are not on it. Providers stating `also_allowed: true` keep their routes but get no button (Q183b: "just that one button"). The page itself is served whatever `passkeys_enabled` says. With passkeys off, the page shows no passkey control, and its options and verify endpoints still answer 404. The wall does not depend on a GET start (Q183a): a signed-out person lands on TAP's page and clicks once. With the IdP session still live, they are signed straight back in without a prompt there (not settled by Teleport's docs; checked in Field Verification), and they land on the page they asked for. This amends Q134b's "never see a TAP login page" to one click on TAP's page, as Q183 ruled.
- **Recovery** with every other method off is the out-of-band management command, as `req-tap-auth-local` already says. Nothing new is added.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-lockdown-1 | Unstated Is Refused | Implemented | A record with `auth.only_provider` that leaves `local_password_enabled`, `passkeys_enabled` or another provider's `also_allowed` unstated fails boot. | Q85c |
| req-tap-auth-saml-lockdown-2 | Other Doors Closed | Implemented | With the others off, the passkey options and verify endpoints and the passkey enrollment routes (whose verify signs the person in) return 404, and the login page shows no passkey control and no password link. Every provider with `also_allowed: false` has all its routes return 404 (OIDC and GitHub: login and callback; `saml`: `saml_login`, `saml_acs`, `saml_finish_acs`, `saml_metadata`). The login wall redirects to TAP's login page, which shows only `only_provider`'s button. | Q183b |
| req-tap-auth-saml-lockdown-3 | One Sign-In | Implemented | With `auth.only_provider` set, a signed-out request for a TAP page lands on TAP's login page showing one button. Its POST goes to the IdP, and a browser already signed in there ends on the requested page signed in. | Q134b as amended by Q183b. TAP's half is tested: the wall reaches the page, and the one button's POST reaches the IdP with `next` kept. The IdP not re-prompting is Field Verification. |
| req-tap-auth-saml-lockdown-4 | Buttons On TAP's Login Page | Implemented | Without `only_provider`, TAP's login page shows one POST form per serving `saml` provider, labelled with its `display_name`, beside the passkey control and, when allowed, the password link. Each form carries the CSRF token and `next`, and its POST reaches that provider's IdP. A provider that does not serve has no button. | Q183b |
| req-tap-auth-saml-lockdown-5 | No GET Start | Implemented | `SOCIALACCOUNT_LOGIN_ON_GET` is `False` with and without `only_provider`. A GET of `saml_login` sends no one to the IdP and spends no throttle budget. | Q183a |

---

### Session And Logout
----
RID: `req-tap-auth-saml-session`

Status: `Proposed`

#### Implementation

- **TAP keeps its own session** (Q134a: "keep tap's"). A SAML sign-in gets the same session as any other sign-in. TAP sets no SAML-specific lifetime and does not read the assertion's `SessionNotOnOrAfter`. When TAP's session ends, the login wall sends the person back to the IdP, which under one sign-in (Q134b) signs them straight back in if their IdP session is still live.
- **Logout.** A `saml` entry may declare `logout_redirect_url`. TAP's logout ends the TAP session, then redirects there. For Teleport that is `/teleport-logout` on TAP's public address, which ends the Teleport application session (**read**). There is no SAML single logout in v0.
- **Invalidation.** `auth_sessions` (`req-tap-auth-sessions`) works unchanged. Unlinking an identity rotates its user's session auth salt (`tap_auth.User.session_auth_salt`) in the same transaction as the link's status change. The salt feeds `get_session_auth_hash()`, so Django's own `get_user()` signs every older session of that user out on its next request: no TAP middleware and no scan of the session table (tap#2049, the mechanism `spec-tap-auth-v0` recommends). A sign-in in flight when the unlink runs read the user, and so the salt, no later than its link check; the session it saves carries a hash of the old salt and ends on its next request. allauth's `SocialLogin.save()` does a full `user.save()` on a subject's first sign-in, so `User.save()` never writes the salt unless `update_fields` names it, and that stale instance cannot write the old salt back. A relink never restores an old salt, so it revives nothing. An empty salt is Django's own hash, so the upgrade that added it signed nobody out; its migration ends, once, the sessions the earlier per-link middleware would still have ended.
- **Per-user scope.** The rotation ends **every** session of the user, whichever way it signed in (passkey, another provider), where the earlier middleware ended only the sessions from the unlinked link. Unlinking an `idp_jwt` subject rotates too, so it also ends that user's browser sessions. Only `unlink_external_identity` deactivates a link; an edit made directly in the Django admin or the database rotates nothing and ends no session.
- **Inactive users.** A TAP user with `is_active` false cannot sign in through SAML, whatever the IdP says (carried from `req-grid-usersaml-provision-5`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-session-1 | TAP Session Length | Implemented | A session signed in through `saml` has the same lifetime settings as any other TAP session. | Q134a |
| req-tap-auth-saml-session-2 | Logout Redirect | Implemented | With `logout_redirect_url` declared, TAP logout ends the TAP session and redirects there. | |
| req-tap-auth-saml-session-3 | Inactive Refused | Implemented | A linked subject whose TAP user is inactive is refused. | |
| req-tap-auth-saml-session-4 | Unlink Ends Late Sessions | Implemented | Unlinking a subject rotates its user's session auth salt in the same transaction, so every session of that user, including one a sign-in in flight saved after the unlink, is signed out on its next request; a full `User.save()` never writes the salt, so a first sign-in's save racing the unlink cannot undo the rotation; a relink (only `link_external_identity` relinks; boot never does, Q234b) revives no session; an empty salt keeps Django's own hash. | tap#2049 (replaced the per-link middleware of AI review, PR# 2017 - tap, and the relink scan of PR# 2016 - tap) |

---

### End-to-End Lane
----
RID: `req-tap-auth-saml-e2e`

Status: `Implemented`

Trace: `non-python` — scripts/saml-e2e

#### Implementation

Owner ruling Q179 ("Q179 yes"): a real IdP in a dev/test profile, an opt-in lane separate from the core_ci lines. The unit and flow tests above use a synthetic IdP, which signs what TAP expects; this lane checks TAP against an IdP that TAP's authors did not write.

- **What runs.** `scripts/saml-e2e` is the whole procedure; `.github/workflows/saml-e2e.yml` runs it on dispatch or on a pull request labelled `saml-e2e`, and nothing else calls it. It is not a required check.
- **The stack** (`docker-compose.saml-e2e.yml`, test only, layered on the developer or CI compose files):
  - Keycloak 26.8.1, pinned by digest, with realm `tap` and a SAML client for TAP, imported from `tap_auth/tests/e2e_saml/realm.template.json` with passwords filled in at run time. The client signs the Response and the assertion with RSA-SHA256 and sends `uid` (`urn:oid:0.9.2342.19200300.100.1.1`) and `mail` in `uri` NameFormat, as Teleport does.
  - TAP behind tap-nginx, its own TLS edge, built from the tree in CI. The edge sends TAP the bare server name, so TAP's canonical origin is `https://tap.e2e.test` on 443, as behind a deployment's load balancer. Gunicorn does not terminate TLS (`req-tap-serving-proxy`).
  - Boot record `saml_e2e`: core with no plugins, one `saml` provider for the realm, and a `links` entry making Keycloak user `ada` the first operator. No superuser is minted: the link alone has to bring the instance up with an administrator.
- **Secrets.** A test CA, Keycloak's certificate and every password are made per run in a temporary directory and removed at exit. The test CA is trusted only by the web container (`REQUESTS_CA_BUNDLE`), for TAP's metadata fetch. The browser does not trust it; that hop is not under test.
- **The browser** is drive-browser's hash-pinned Playwright and Chromium (`tap_auth/tests/e2e_saml/drive.py`). Journey 0 GETs the provider's login URL and checks it stays on TAP (Q183a: no GET start). Journey 1 opens a protected page, lands on TAP's login page, presses the provider's button (a CSRF-protected POST, Q183b), signs in at Keycloak and follows the Response back (e2e-1, e2e-4).
- **Measured.** Locally, the whole lane takes about 60 s: Keycloak serves the realm in about 18 s, and TAP is healthy behind the edge at about 53 s. CI adds image provision and the browser install.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-saml-e2e-1 | Linked User Signs In | Implemented | Keycloak user `ada`, linked only by the boot record, opens TAP's home page in a real browser. The login wall sends her to TAP's login page, she clicks its Keycloak button (a POST, Q183b), signs in at Keycloak, and reaches the home page with a TAP session. | Evidence: `scripts/saml-e2e` (`drive.py`, journey 1); not a pytest test |
| req-tap-auth-saml-e2e-4 | No GET Start Against A Real IdP | Implemented | In the same browser, a GET of the provider's `saml_login` stays on TAP and never reaches Keycloak. | Q183a. Evidence: `scripts/saml-e2e` (`drive.py`, journey 0) |
| req-tap-auth-saml-e2e-2 | Unlinked User Refused | Implemented | Keycloak user `eve`, with no link, signs in at Keycloak and TAP refuses her as not linked, with no TAP session. | Evidence: `scripts/saml-e2e` (`drive.py`, journey 2) |
| req-tap-auth-saml-e2e-3 | Test Only | Implemented | The IdP, its realm and the `saml_e2e` record are used by the lane alone: no shipped image, product compose file or other workflow reads them, and nothing secret is committed. | |

---

## Out Of Scope

- **Reaching the host** (Q134b: "we're not worrying about how someone gets to the host via teleport"). How a browser, `tsh proxy app` or an MCP client reaches TAP through a proxy is not part of this spec. Agent access through a proxy's local tunnel stays with tap#1906 and tap#1907.
- **Agent OAuth is unchanged.** The agent OAuth server (`spec-tap-auth-agent-oauth-v0.md`) keeps its issuer, audience, tokens, scopes, consent and bearer routes. Its authorize step is an ordinary TAP page, so a SAML user signs in there through SAML like anywhere else.
- **No IdP-specific request check** (S9, ruled no). TAP does not verify Teleport's `Teleport-Jwt-Assertion` header.

## Folded From The SAML Backlog Spec

`tap_grid/specs/spec-grid-user-saml-BACKLOG.md` is superseded by this spec (Q134c). `spec-tap-auth-v0.md` already listed it as superseded under § Supersedes; the file now says so too. Where each of its requirements went:

| Backlog RID | Where it lives now |
| --- | --- |
| req-grid-usersaml-backend | allauth's SAML provider and Django sessions; after sign-in, nothing in TAP sees SAML (The saml Provider Type) |
| req-grid-usersaml-linkage | The existing `ExternalIdentity` row, keyed on provider id plus subject (Identity And Linking) |
| req-grid-usersaml-mapping | `subject_attribute` and `email_attribute` declared, `attribute_mapping` written in full (The saml Provider Type). Its per-field sync policy ("write once", "sync always") is backlog, below |
| req-grid-usersaml-provision | No sign-up; record links and the link command; no email reconciliation (Identity And Linking). Inactive users refused (Session And Logout). Its auto-provisioning option is not taken: `auto_provision` must be false |
| req-grid-usersaml-authz | Unchanged TAP authorization: a SAML user is an ordinary TAP user (`req-tap-auth-external-identity`) |
| req-grid-usersaml-multiidp | Met in part: each `saml` provider is its own entry with its own id and mapping, and the identity key includes the provider id. Routing by domain or tenant is backlog, below |

**Backlog, kept from that spec:**

- Login routing among several IdPs by domain, tenant or explicit choice, beyond the login page listing each provider.
- Per-field profile sync policy: which IdP-supplied fields are refreshed on each sign-in and which are TAP-owned.
- A shared "external auth provider" administration surface above OIDC and SAML.

## First IdP: Teleport

This section is an example configuration and a list of facts to check. It adds no requirement and no Teleport-specific code (S12).

- **What Teleport provides** (**read** unless marked):
  - The SAML IdP is part of Identity Governance, Enterprise only. George's cluster is Enterprise, latest release.
  - Metadata at `https://<proxy>/enterprise/saml-idp/metadata`; SSO at `https://<proxy>/enterprise/saml-idp/sso`; no single logout documented.
  - TAP is registered as a `saml_idp_service_provider` with `entity_id` and `acs_url`, or with TAP's SP metadata as `entity_descriptor`. Signing in through it needs `read,list` on the resource and matching `app_labels`.
  - Default attributes: `uid` (`urn:oid:0.9.2342.19200300.100.1.1`), the Teleport username; `eduPersonAffiliation` (`urn:oid:1.3.6.1.4.1.5923.1.1.1.1`), all the user's roles. Email must be mapped from a trait in `attribute_mapping`.
- **Example record entry:**

  ```json
  {
    "id": "teleport",
    "type": "saml",
    "display_name": "Teleport",
    "description": "Teleport's SAML IdP for <cluster>; people sign in to TAP through it",
    "auto_provision": false,
    "idp_entity_id": "<from Teleport's metadata>",
    "idp_metadata_url": "https://<proxy>/enterprise/saml-idp/metadata",
    "sp_entity_id": "https://<TAP's public host>/auth/saml/teleport/metadata/",
    "want_message_signed": "<true or false, from the captured assertion>",
    "subject_attribute": "urn:oid:0.9.2342.19200300.100.1.1",
    "email_attribute": "email",
    "email_match": null,
    "groups_attribute": "urn:oid:1.3.6.1.4.1.5923.1.1.1.1",
    "required_groups": ["<a Teleport role>"],
    "logout_redirect_url": "/teleport-logout",
    "links": [{"subject": "<operator's Teleport username>", "email": "<operator email>", "roles": ["tap_admin"], "reason": "first operator"}]
  }
  ```

- **What the key means for Teleport.** A Teleport username is fixed for a local user. For an SSO user it is whatever the Teleport connector maps it from. If that changes, TAP sees a new subject, refused until linked (**inferred**).
- **Settled from Teleport's documentation** (read 2026-12-16; owner direction: build to the standard and Teleport's docs, field-test last):
  - The default attributes are `uid` (`urn:oid:0.9.2342.19200300.100.1.1`, the Teleport username) and `eduPersonAffiliation` (`urn:oid:1.3.6.1.4.1.5923.1.1.1.1`, every Teleport role), both with NameFormat `urn:oasis:names:tc:SAML:2.0:attrname-format:uri` (https://goteleport.com/docs/reference/access-controls/saml-idp/, "Assertions"; https://goteleport.com/docs/identity-governance/idps/saml-attribute-mapping/, "Default Attributes"). The example's `subject_attribute` and `groups_attribute` are these. Teleport puts free-form role names in `eduPersonAffiliation`, not eduPerson's fixed vocabulary.
  - There is no default email attribute. An `attribute_mapping` entry on the service provider adds one (same page); otherwise the record states `email_attribute: none`.
  - The metadata URL is `https://<proxy>/enterprise/saml-idp/metadata`; the SSO URL is `https://<proxy>/enterprise/saml-idp/sso` and takes the HTTP-Redirect and HTTP-POST bindings (saml-idp reference, "Metadata URL", "Single Sign-On Service URL"). TAP sends HTTP-Redirect.
  - Both SP-initiated and IdP-initiated sign-in exist (same page). TAP refuses IdP-initiated (Assertion Checks).
- **Not settled by the docs, so declared or field-checked, never coded around** (the IdP code is closed source):
  - What Teleport signs (Response, Assertion or both) and with which algorithm. `want_message_signed` is a required record field with no default; the assertion signature is required either way, and TAP's allow-list refuses anything but RSA with SHA-256/384/512.
  - The NameID format: TAP does not use NameID (`want_name_id: false`).
  - The validity window, whether `InResponseTo`, `Recipient` and `AudienceRestriction` are sent as the standard's Web Browser SSO profile requires (`saml-profiles-2.0-os` §4.1.4.2, cited from the standard, not reread this session): TAP's checks (Assertion Checks) refuse a Response that lacks them, so a gap shows as a clear refusal in the field, not a silent acceptance.
  - Whether the metadata URL needs authentication or redirects: TAP refuses a redirect (S14), and the live self-test reports a failure at boot.
  - Which `Host` header Teleport forwards: irrelevant to SAML, because every SAML URL comes from the canonical origin and other hosts are refused.
  - One sign-in (Q134b): whether a person with a Teleport web session gets an assertion with no second prompt.
  - Whether a deleted Teleport username can be re-created for someone else. The docs show SSO users are re-created at each login and nothing stops a name being reused (https://goteleport.com/docs/reference/access-controls/user-types/), so treat a username as reusable: an operator unlinks a person who leaves (tap#1957).
  - Single logout on the IdP side: undocumented; v0 does none.
- **The field check** (George's Teleport capture, `handoffs/2026-12-15-saml-pause/saml-capture-kit/STEPS.md`) fills the record's `want_message_signed` and confirms the last group. Nothing in it can force a code change.

## Owner Rulings

| # | Ruling |
| --- | --- |
| S1 | Every image for now; shipping SAML as an installable add-on is the direction (Q133) |
| S2 | The record links its first operator, so an instance comes up ready (Q133) |
| S3 | IdP metadata fetched at login, trusting its TLS and DNS; a pinned certificate is backlog, tap#1954 (Q133) |
| S4 | No SP request signing and no encrypted assertions (Q133) |
| S5 | Gate on IdP groups yes; role mapping later (Q133) |
| S6 | No assertion-ID cache (Q133) |
| S7 | Keep python3-saml's 300 s clock skew (Q133) |
| S8 | A generic `saml` type beside OIDC (Q133) |
| S9 | No IdP-specific request header check (Q133) |
| S10 | TAP keeps its own session length (Q133, Q134a) |
| S11 | One sign-in at the IdP; reaching the host is out of scope (Q133, Q134b) |
| S12 | Base SAML first, nothing Teleport-specific; the old backlog spec folded in and superseded (Q133, Q134c) |
| S13 | Metadata fetch timeout 10 s, cache 1 hour (Q135) |
| S14 | Metadata fetch refuses redirects; no record CA bundle in v0, backlog on tap#1954 (Q135) |
| S15 | Sign-in never starts on a GET: `SOCIALACCOUNT_LOGIN_ON_GET` stays False, also under `only_provider` (Q183a, 2026-12-17) |
| S16 | TAP's login page shows one POST button per serving `saml` provider; under `only_provider` only that one button (Q183b, 2026-12-17) |
| S17 | Google and GitHub sign-in declare their current behaviour as their link contract, with no change (Q184a, 2026-12-17) |
| S18 | SAML email auto-join is a per-provider `email_match`, `null` for off, acting only with `issuer_vouches_for_email: true` (Q216a, 2026-12-17) |
| S19 | The first email auto-join writes an audited link; later sign-ins use only the link; unlink deactivates and is never bypassed by email (Q216b, 2026-12-17) |

## Field Verification

Owner direction, 2026-12-16 (via atc2): build PRs 1 to 4 to the SAML standard and Teleport's documentation, with synthetic signed assertions in tests, and field-test last. The Teleport capture (`STEPS.md` in the capture kit) is that last check: it fills `want_message_signed` and confirms the items above marked not settled by the docs. The capture stays on the capturing machine and out of logs, issues, PRs and commits; only its redacted structure is kept (Assertion Checks, Raw assertions).
