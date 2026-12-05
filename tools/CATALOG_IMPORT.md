# Catalog Import Contract

No live writes, activation, or release is part of this tool's implementation.
The catalog contains 59 stock chores plus inactive custom chore/routine starting
points. Morning: 7 one-point steps + 5 bonus = 12; after-school: 5 + 5 = 10;
bedtime: 6 + 6 = 12. Rewards are inactive drafts with the requested prices.

## Home Assistant Services

`register_workflow_services(hass, store)` registers both services automatically.
Both reauthorize the current HA administrator on every call, including retries.
They work before or after workflow activation and never activate the workflow.
The workflow snapshot advertises `catalog_import`; service descriptions and
frontend copying of bundled SVG illustrations are included.

POST `/api/services/chores4kids/preview_catalog_import?return_response`
with `{"manifest": MANIFEST}`. The HA REST response's `service_response` is:

```json
{"version":1,"receipt_id":"UUID","digest":"SHA256","can_apply":true,
 "creates":1,"updates":0,"operations":[],"resolved_ids":{"draft/chore":"UUID"}}
```

Each operation has `import_key`, `catalog_key`, `kind`, `id`, `action`
(`create`, `update`, `unchanged`), `changed_fields`, `preserved_fields`,
`duplicate_candidates` (IDs only), and `needs_resolution`.
Preview never saves the family store. Only a private receipt is persisted.

POST `/api/services/chores4kids/apply_catalog_import?return_response`
with `{"receipt_id":"UUID","digest":"SHA256","confirm":true}`.
Response adds `applied: true` and an opaque `backup_id`; it never returns
backup contents, balances, member names, purchase history, or ledger records.
The receipt is bound to the administrator, manifest, plan, full serialized
in-memory store, and persisted full store. Any intervening change refuses apply;
generate a fresh preview. A successful receipt retry returns its saved result.
Preview returns UTC `created_at` and `expires_at`; receipts expire after 30 minutes.
Expiry is checked before backup or mutation. A successfully applied receipt retry
still returns the saved result after expiry without another write.

## Manifest Version 1

```json
{"version":1,"catalog_version":1,"records":[
 {"import_key":"draft/custom-job","catalog_key":"custom.chore",
  "kind":"definition","managed_fields":["title","description","points",
   "assignees","categories","schedule","enabled","manual","image_key","assistance"],
  "config":{"title":"Custom safe job","description":"Review with a parent",
   "points":1,"assignees":["EXISTING_MEMBER_ID"],"categories":[],
   "schedule":{"basis":"calendar","unit":"days","every":1,
    "anchor":"2026-12-01","due_time":"18:00","lead_days":0,
    "weekdays":[],"once":false},"enabled":false,"manual":true,
   "image_key":"household-help","assistance":"with_parent"}}
 ],"mappings":{},"confirm_create":[]}
```

Kinds: `category`, `definition`, `routine`, `reward`. Catalog keys come from
`stock-v1.json`, including `custom.chore` and `custom.routine`; unique import keys
allow arbitrarily named private household definitions without tracked private data.
Member references must be existing HA member IDs, not display names.
Stable import keys, metadata, and baseline values persist in workflow state.
An update touches only supplied `managed_fields`. Fields changed by the user
since the last import are preserved and reported, not silently overwritten.
An explicit mapping adopts an existing entry only after preview/review; it cannot
redirect an established import key or hijack a different imported entry.

No title matching performs an update. For a name collision supply
`mappings: {"IMPORT_KEY":"EXISTING_ID"}` or explicitly authorize a new entry
with `confirm_create: ["IMPORT_KEY"]`, then preview again. Duplicate candidates
include legacy chore IDs. Legacy chores cannot be mapped into definitions.
When any rewards already exist, every new reward also requires explicit mapping
or `confirm_create`, even when its title differs. This prevents installing a
second price list beside differently named household rewards. Preview operations
include managed-field before/after changes; balances and purchase data stay private.

Category `config`: `name`, `color`. Definition config is illustrated above, plus
optional `rotation` and `linked_return_id`. Rotation is exactly
`{"mode":"daily|weekly|occurrence","people":["MEMBER_ID"],"anchor":"YYYY-MM-DD","first_index":0}`;
it excludes explicit assignees. `manual` is boolean. Assistance values are
`independent`, `ask_parent`, `with_parent`, `parent_only`.
The canonical linked field is `linked_return_id`; `link_return_id` is accepted
only as a manifest alias and is normalized before storage.
Category references and linked-return references are import keys, or an
unambiguous catalog key. Routine config uses `title`, `people`, `steps`,
`weekdays`, `start_time`, `finish_time`, `bonus`, `enabled`, `image_key`.
Steps use `id`, `title`, `points`, optional `duration_minutes`, and optional
`chore_key` referring to an import key/unambiguous catalog key. All created IDs
are reserved and resolved before any writes; forward references are supported.
Reward config uses `name`, `cost`, `image`, `image_key`, `active` and translates
explicitly to ShopItem `title`, `price`; automation actions cannot be imported.
New rewards default inactive. Rewards never spend points during import.

Apply holds the shared workflow lock, verifies a private complete-store backup
and full balance snapshot by readback, snapshots all mutated collections, and
saves the family once. Failure restores all in-memory snapshots. HA Store's
atomic replacement is the persistence boundary; a failed save is not retried
with a second potentially destructive write. Backup contains both the serialized
current state and original persisted state. Receipts, backups, and reports use
separate `chores4kids_catalog_*` HA Store keys under `.storage`, outside `www`.
Old occurrences, routine runs, statuses, purchases, ledger, and points are never
rewritten or scheduled by import. Normal workflow ticks handle future openings.

## CLI

Run `python tools/catalog_import.py COMMAND --help`. All commands require an
explicit absolute `--output` and an existing absolute `--private-dir`; output must
be directly inside that directory, outside all Git trees and common web roots.
Existing files, symlinks, and junctions are refused. POSIX directory mode must be
0700 and output is 0600. Windows uses a 0600 creation request but POSIX modes do
not restrict NTFS ACLs: choose an already access-restricted private directory.
Additional web roots with unusual names must also be kept outside that directory.
Outputs are never printed. Errors redact private details.

`render --member NAME=EXISTING_HA_ID` (repeatable), optional `--dog-name`,
repeatable `--cat-name`, `--anchor`, `--namespace`, `--personal-mode routine|standalone`,
and `--rotation none|daily|weekly|occurrence|mixed` writes a private draft.
Dog feeding expands to separate stable `/am` and `/pm` import keys. Mixed rotation
uses the same daily owner for both, occurrence rotation for two-day cat food refills,
weekly shared cleaning, and no rotation for personal/bedroom chores. Litter-robot
checking, emptying, and top-up are separate disabled drafts; bird food remains
disabled with a weekly suggestion until details are confirmed.
Bare `--member NAME` is allowed for offline planning but leaves unresolved IDs
that must be replaced before HA preview. Nothing is enabled unless explicitly
requested with `--enable-selected`; rewards always remain inactive drafts.
Routine mode disables overlapping standalone chore definitions to avoid double
earning. Unconfirmed litter and bird-feed chores stay disabled even with that flag.
Table setting and bird outings/returns are parent-manual. Bedding is biweekly.

`review --manifest ABSOLUTE_PATH` writes an offline summary with full item records.
Add `--format markdown` for readable tables covering every item, instructions,
assignment, schedule, points, image, routine step, and draft warning. This is not an HA
preview and cannot authorize apply. `preview --manifest ABSOLUTE_PATH --url
https://EXPLICIT_HA_ORIGIN` writes the sanitized HA receipt. The admin token comes
only from `CHORES4KIDS_TOKEN`, or an explicitly named `--token-env` variable.
No URL or token is inferred. HTTP requires explicit `--allow-local-http`, and
every resolved address must be RFC1918 LAN, IPv6 unique-local, or loopback.
The verified address is pinned for the request and proxies/redirects are refused;
the token is still unencrypted on that explicitly approved local connection.
`apply --url https://EXPLICIT_HA_ORIGIN --preview-receipt
ABSOLUTE_PATH --apply --confirm APPLY_CATALOG_IMPORT` is the only write command.
It also requires a fresh output filename and explicit private directory.
Rendering/reviewing never contacts HA; preview does not mutate family data.

## Assets

Bundled original CC0 vector illustrations: `personal-care`, `school`, `bedroom`,
`pets-birds`, `living-spaces`, `kitchen-dining`, `bathroom`, `laundry`,
`household-help`, `rewards`. Each is a reusable category illustration served as
`/local/chores4kids-assets/KEY.svg`. SVGs contain only inline shapes and text,
with no scripts, external images, links, styles, or network resources.
