---
name: new-project
description: Start a brand-new TAP initiative — from "I have an idea" to a running, login-able instance built from exactly one new anchor plugin plus a starter set of EXISTING plugins. Use when someone says "let's build a new demo/product/instance", "I need to stand up something new to explore an idea", or asks how to start a project similar to how samsite or git-serious-double-tap started. NOT for adding one plugin to an already-running setup (that's /new-plugin) and NOT for getting a bare machine to a running TAP session at all (that's /get-started — this skill assumes that part is already done).
allowed-tools: Read Write Edit Glob Grep Skill AskUserQuestion Bash(scripts/uuid7 *)
argument-hint: "[project-name]"
metadata:
  tap-audience: development
---

# New Project: Idea → Running, Login-able Anchor

> **Skill source-of-truth.** Canonical location: `tap_boot/skills/new-project/SKILL.md`. `.claude/skills/…`
> is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is
> `tap_plugins/specs/spec-tap-plugin-architecture.md`; where this skill and the spec disagree, the spec wins and
> this skill is the bug. It pre-approves `scripts/uuid7` only. Every `gh` and remote `git` call reaches GitHub
> and prompts (owner ruling 2026-12-04, Q58e), as do the spawn and every other command.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Keep projects to data** (1): an instance plugin is bundles, Searches, Pages, panel configs, tags and layout hints.
- **Grow the owning plugin when a capability is missing** (2): add it once, by reviewed PR, where the concept lives, then use it from data.
- **Edit a live grid through the service layer, in named batches** (10): every change gets a batch, history and validation.
- **Write Python for collectors, when asked** (9): the collector is the home for source-specific code.


## Philosophy

This skill exists because TAP already has a working, load-bearing example of the shape it produces —
`git_serious_double_tap`: one thin **instance plugin** whose entire job is composing *existing* plugins
(`git_core`, `identity_core`, `administrivia`, `compliance_core`, `github_core`, `zizmor`) into one specific,
login-able, subject-specific stack, pinned in its own boot record. Nobody mapped out everything that instance
plugin could ever need before building it. What got built first was the smallest thing that could boot,
log in, and give a real system to iterate against — the visualization work, the products-row derivation,
the panel refinements all came *after*, against a running stack, not before.

This skill generalizes that shape into a repeatable path: **one new anchor plugin, a starter boot record
built from the existing plugin catalog, get to a logged-in login as fast as honestly possible, defer
everything else.** It is not a full architecture-planning tool. If you already know you're modeling a
brand-new domain nothing in the org has vocabulary for, this skill still gets you to a running anchor first
— `build-domain-vocabulary` and friends are what you reach for *after*, once you're looking at a real system
and can tell what it's actually missing.

Same rule [`get-started`](../get-started/SKILL.md) lives by: **re-implements nothing.** This skill is a
conversational front door onto `new-plugin`, `create-plugin-spec`, and `spawn-session.sh` — it makes the few
decisions that are genuinely new to this situation (what's the project, which existing plugins does it start
from) and hands everything else to the skill that already owns it. If a step here looks like it's
duplicating what `new-plugin` already does, that's a bug in this skill, not a reason to add a shortcut.

## Step 0 — Recognize which situation you're in

- **No TAP session running anywhere on this host** → stop here, run [`get-started`](../get-started/SKILL.md)
  first. This skill assumes a working TAP install exists; it is the layer above that, not a replacement
  for it.
- **A half-written spec or plugin checkout already exists for this idea** → don't restart from Step 1. Read
  what's there, confirm with the author what's still accurate, and resume from wherever it actually left off.
- **Genuinely starting cold** → proceed.

## Step 1 — The decisions only a human can make (ask in one batch)

1. **Project name.** Short, becomes three things at once: the anchor plugin's `slug`, its display name, and
   the `name` field of the Keystone node seeded in Step 5. Keep it consistent across all three — don't let
   the plugin slug and the project's "real" name drift apart.
2. **One-paragraph description of the idea.** What it's for, who it's for, what it observes or simulates.
   This becomes the Keystone's `description` (the prose anyone landing cold reads first) and the plugin
   spec's one-line purpose. Doesn't need to be final — it needs to be *honest about right now*, since the
   Keystone can be re-seeded later as the idea sharpens.
3. **Repo owner** (org or personal account) and **visibility** — same question `new-plugin`'s own Step 1
   asks, asked once here so it doesn't have to be re-asked when this skill hands off to it.
4. **What should someone see first?** When anyone opens this instance's root URL, which page should that
   be, and what should it tell them in the first few seconds? Offer examples, not a menu: *what is wrong
   right now* (a status wall), *what do we have* (a list of the key things), *how does it fit together*
   (a graph), *what is this* (the Keystone's description). "I don't know yet" is a valid answer; it gets the
   smallest honest page in Step 5b, not nothing. Record the answer in the plugin spec next to the purpose.

Say why you are asking, in plain words, before you ask item 4 — an author who has never seen the
mechanism will not know it is a decision they have to make:

> One more question, and it is about the end of the road, not the start. When you open this instance, TAP
> sends you to one page, and which page is **your choice**: the instance's boot record names exactly one
> page for the root URL. If the record names none, TAP does not guess and does not pick some other page; it
> shows a setup placeholder. So if I skip this, we would do all the work of getting a login and a Keystone
> and then land on a page nobody designed for this project. In a sentence: what should the first screen
> tell you? I will build the smallest page that does that, and wire it in at the end. The page is data,
> so you can change your mind later.

Do not ask about plugin architecture, domain models, or anything downstream of "can I log in yet" — that's
explicitly out of scope for this pass (see Philosophy). Item 4 is the exception that proves the rule: it is
not about the plugin's insides, it is about what logging in *shows*, and it is a decision most authors do not
know exists until they hit the placeholder.

## Step 2 — Search the existing plugin catalog

Don't guess what's available — enumerate it, the way this session actually did it:

```bash prompts
gh repo list unified-systems-com --json name,description -L 100 \
  --jq '.[] | select(.name | startswith("tap-plugin-") or endswith("-tap")) | .name'
```

For each candidate plugin worth a look, pull its manifest rather than assume from the name:

```bash
gh api "repos/unified-systems-com/<repo>/contents/tap_plugin/<slug>/tap-plugin.toml" \
  --jq '.content' | base64 -d     # prompts: gh api is never pre-approved
```

Sort what you find into two buckets, out loud, so the author can correct you:

- **Substrate** — needed to get to a running login at all, independent of the project's subject matter
  (`identity_core` for auth, `administrivia` for the admin pages and grid landing, `git_core` if anything
  Git-shaped is involved).
- **Subject-matter** — what the project is actually *about* (for a FedRAMP VDR demo: `compliance_core`,
  `fedramp_20x_ksi`, maybe `github_core` if it's observing a real or simulated GitHub-hosted product).

Present the candidate starter set — substrate first, subject-matter second — and get an explicit yes/adjust
before scaffolding anything. A plugin genuinely missing from the catalog is a real, useful finding: name it,
don't silently work around it by picking something close enough.

## Step 3 — Scaffold the one anchor plugin

Invoke [`new-plugin`](../../../tap_plugins/skills/new-plugin/SKILL.md). It will refuse without a spec and
run [`create-plugin-spec`](../../../tap_plugins/skills/create-plugin-spec/SKILL.md) first — that's correct,
don't route around Gate 0.

**One deliberate fast-path for this specific case, named so it isn't confused with skipping rigor
generally:** an anchor/instance plugin in its first pass has no models or edges of its own — its whole job
is composing and seeding pages against *other* plugins' vocabulary (see `git_serious_double_tap`'s own
`grift/` — `home`, `tap-machinery`, `tap-repository`: composition and panel wiring, zero new entity types).
`create-plugin-spec`'s interview can move quickly for exactly that reason: skip the deep domain / prior-art
analysis its own process would run for a plugin introducing new vocabulary, and keep the spec to identity +
purpose + "this plugin carries data only: no models, no edges, no code."

**The anchor stays data for its whole life, not just its first pass** (AGENTS.md, *No bespoke code in a
project*). Its GRIFT bundles, Searches, Pages, panel configs, tags and layout hints are the project. When the
project needs a new node or edge type, that vocabulary goes into the vocabulary plugin that owns the concept
(a `*_core` substrate, a vendor plugin, or a new vocabulary plugin through the full `create-plugin-spec`
rigor), and the anchor uses it as data. When a page cannot be drawn or queried from data, the capability is
added to the plugin that owns it (tap_viz, tap_web, Gryphon) by a reviewed PR. The anchor's only code path is
a programmatic JavaScript layout written through the [`create-layout`](../../../tap_viz/skills/create-layout/SKILL.md) skill (AGENTS.md, *Best practices for TAP*,
item 8).

## Step 4 — Author the starter boot record

Model it directly on an existing instance plugin's own record — `git_serious_double_tap`'s
`boot/git_serious_double_tap.boot.json` is the worked reference: an `install.plugins` list naming the
Step 2 starter set, a `population.steps` list seeding whatever pages/panels the anchor wants plus
(Step 5) the Keystone bundle. Every record declares the installation's identity (`req-tap-bake-identity-declared`,
tap#1731): `"identity": {"grid_id": "environment", "secret_key": "environment"}` for a record a dev session
boots; a record a deployment boots declares `"mint"` (or a named grid id and a `secrets` pointer for the key).

**Pin every plugin by commit SHA, not by tag alone.** A tag is movable: retagging changes the code an
UNCHANGED boot record installs, so "the record did not change" stops meaning "the same thing boots."
That is the hazard `tap#493` and `tap#200` exist to remove, and both are still open, which makes a new
record pinned by tag a new instance of the problem rather than an inherited one.

Resolve the SHA at the moment you write the record — and mind the difference between a tag object
and the commit it points at:

```bash prompts
git ls-remote https://github.com/<owner>/<repo> 'refs/tags/<tag>*'
```

An **annotated** tag prints two lines. The plain `refs/tags/<tag>` line is the SHA of the tag OBJECT;
the `refs/tags/<tag>^{}` line is the commit. **Record the peeled `^{}` one.** A **lightweight** tag
prints a single line, which is already the commit.

This is not hypothetical here — every TAP plugin tag checked is annotated:

```
$ git ls-remote https://github.com/unified-systems-com/github-core-tap 'refs/tags/v0.9.0*'
76635dca571cc024bdaf9aa0ab0de68e75e80aa1  refs/tags/v0.9.0        <- tag object, NOT what installs
796a782adefc026a8da34bce10295ac8e21d3f2b  refs/tags/v0.9.0^{}     <- the commit, record this
```

Copy-paste form, which handles both kinds:

```bash
git ls-remote <url> 'refs/tags/<tag>*' | awk '{sha=$1; ref=$2} END{}; /\^\{\}$/{print $1; found=1} END{if(!found) print sha}'     # prompts (awk)
```

Keep the tag beside the SHA for legibility — the tag says which release a human meant, the SHA says
what actually installs. Only the second one is a guarantee.

An earlier draft of this skill said the opposite, on the grounds that a demo in the make-it-work phase
could defer pin hygiene to a later fleet sweep. Two things were wrong with that. A skill sets the
DEFAULT for every project made through it, so "just this once" written into a procedure is not just
once. And it cited an in-session authorization as its justification, which a reader cannot check — the
reasoning has to stand on its own or it is not a reason.

## Step 5 — Seed the Keystone

A small GRIFT bundle in the new anchor plugin, one `keystone` node:

- `name` — the Step 1 project name.
- `description` — the Step 1 one-paragraph idea, verbatim or lightly cleaned up.
- `context_json` / `context_schema_json` — fine to start minimal (an empty object and a permissive schema);
  the keystone is meant to be re-seeded as the idea sharpens, not authored once and frozen
  (`tap_grid/specs/spec-grid-keystone.md`).

This is the node anyone — human or agent — reads first when landing on this instance cold. Don't skip it to
save time; it's cheaper to seed now than to reconstruct later from chat history.

A landing graph uses TAP's standard graph chrome, `node_style` `icon-badge` (the
[`add-panel`](../../../tap_web/skills/add-panel/SKILL.md) graph-panel rules), unless the author
formally asks for something else.

## Step 5b — Decide where `/` goes

An instance has no landing page unless its boot record declares one. This is deliberate, not an
omission to fix with a default: the root URL redirects to the Page named by the boot record's `web`
section, and an instance that declares none renders the setup placeholder, never some other page
(`tap_web/specs/spec-web-page.md`, `req-web-page-landing`; the schema text is in
`tap_boot/schemas/boot.schema.json`, `web`). A project that stops after Step 5 therefore boots, logs in,
holds a Keystone, and opens onto a page nobody chose for it. This step closes that.

1. **Build the smallest page that answers the Step 1 item 4 answer, as data.** Use
   [`add-page`](../../../tap_web/skills/add-page/SKILL.md) and, if it needs one,
   [`add-panel`](../../../tap_web/skills/add-panel/SKILL.md): a Page, one or two panels, Searches over
   vocabulary that already exists, seeded from the anchor's GRIFT bundle. If the answer needs something that
   cannot be drawn or queried from data today, that is a capability gap in the plugin that owns it (Step 3's
   rule, AGENTS.md *No bespoke code in a project*): say so, and ship the smallest page that *can* be drawn so
   `/` is never the placeholder. "I don't know yet" gets a page that shows the Keystone's name and
   description; if even that cannot be drawn from existing panels, name the gap rather than invent a panel.
2. **Pin it in the boot record.** Add a `web` section to the Step 4 record, both keys together (the
   schema requires the pair):

   ```json
   "web": { "landing_entity_id": "<the Page's entity UUID>", "landing_slug": "/<its slug, leading slash>" }
   ```

   The UUID is the identity (mint it with `scripts/uuid7` and use the same value as the Page's `entity_id` in
   the bundle). The slug is not a second key: it is a check the boot verifies against the live page. A pair
   that is malformed, names no live page, or asserts the wrong slug aborts the boot after population, so
   the Page has to be seeded by a population step in the same record.
3. **Tell the author what happened.** "Opening the instance now takes you to `<slug>`. That page is the
   first version, built to answer: *<their one sentence>*. It is data, so changing it is a bundle edit,
   not a rebuild, and which page the root points at is one line in the boot record."

## Step 6 — Spawn and walk them in the door

```bash
scripts/spawn-session.sh <name> cli --boot-file <path-to-the-new-record>     # prompts
```

(`--boot-file` for a still-local, not-yet-tagged record — matches `--dev-plugins`' own "everyday fork/dev
tier" language. Switch to `--from git+<repo>@<tag>#<id>` once the anchor plugin has its first release.)

Confirm login works, then confirm the Keystone is actually there and queryable — a quick Gryphon read
(`MATCH (k:keystone) RETURN k`) is enough. Then confirm the root: `GET /` on the instance should answer
with a 302 to the landing slug from Step 5b (`req-web-page-landing-9`), not the setup placeholder; the
`web.landing` readiness probe reports the same thing and names the failing state when it is wrong
(`req-web-page-landing-13`). Open it in front of the author and ask whether it answers their sentence.
Then point forward, the same way `get-started` does:

- Something the running stack is missing that no existing plugin covers →
  [`build-domain-vocabulary`](../../../tap_grid/skills/build-domain-vocabulary/SKILL.md) decides what new
  vocabulary is actually needed before anything gets built.
- A genuinely new plugin beyond the anchor → `/new-plugin` again, this time through its full rigor (the
  Step 3 fast-path was specific to the anchor's first pass, not a standing exemption).
- Iterating on the anchor itself → `/add-page` and `/add-panel` as data; new vocabulary → `/add-model`, `/add-edge`
  in the vocabulary plugin that owns the concept, never in the anchor.
- Landing any of it → [`close-out-pr`](../../../tap/skills/close-out-pr/SKILL.md).

## AI affordances (before the PR)

Ask two questions about what you just built (owner ruling 2026-12-07; roster
[tap#1870](https://github.com/unified-systems-com/tap/issues/1870)):

- **Use and operate (priority a):** what would an agent need to read to help someone use this, or to run the
  product built on it?
- **Manage and diagnose (priority b):** what would an agent need to read to manage this on a running instance, or
  to tell why it failed?

Development on TAP from within TAP is a distant priority c: note it only when it is obvious. List each candidate
in the PR body: the question, the data it needs, the owning app or plugin, the capability, the priority. "None" is
a fine answer, and it goes in the PR body only. Then draft the same rows for the owner's roster and post them only
on the user's yes: tap#1870 for work on TAP and unified-systems-com plugins, or wherever another owner tracks such
things (ask; never post another organisation's design to ours). Do not build one unasked:
[`create-ai-affordance`](../../../tap_ai/skills/create-ai-affordance/SKILL.md) is the build path, and it starts
from written user questions.

## If it fails

Same escalation as `get-started`: drive [`diagnose-failed-session-spawn`](../diagnose-failed-session-spawn/SKILL.md)
for anything that goes wrong once `spawn-session.sh` is running. This skill doesn't re-implement that
diagnosis either.
