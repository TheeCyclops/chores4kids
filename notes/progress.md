# Chores4Kids progress

2026-12-09 v0.1.21 published at `af18a1d`: calendar replacement/expiry, independent pending
reviews, personal ownership, 15-minute shared takeover and routine grace, and
fresh upcoming routine runs. Startup makes/readbacks a private backup before a
one-time count-balanced rotation and provenance-based imported name repair.
No existing points, rewards, purchases or historical awards are reset. Public
snapshots omit repair backup metadata and expose lifecycle timing for the mirror.
Stock/CLI names and independent AM/PM turns align with the child-friendly UI.
See [release notes](releases/v0.1.21.md) for compatibility and update instructions.
All 227 backend tests and bundled-card desktop/mobile checks pass. Companion
MagicMirror checks cover compact routines, due/grace transitions and completion
scroll anchors, plus actual backend import preview/apply/retry using test data.
The published ZIP's 55 integration files match tested source (manifest semantic
comparison, text newline normalization); packaging, hassfest, repository
validation and release automation passed. Companion MagicMirror `e913b7b1` is
pushed with 392 scoped tests and both existing/new browser flows passing.
No live HA access, data writes, installation or restart performed.

2026-12-05 v0.1.20 published at `1c01091`: empty image keys now clear the selected picture
(Automatic), just like explicit null, without changing existing job snapshots or
balances. Unknown nonempty keys remain rejected. All 194 backend tests and native
card desktop/narrow checks pass. Read-only live metadata showed v0.1.19 installed
but older workflow capabilities running; installing updates must be followed by
an HA restart. No live writes/restarts performed. The public release ZIP's 48
checked manifest/source/card/catalog/picture files match tested source after
manifest-formatting/newline normalization. Packaging, hassfest and issue-release
automation and repository validators all passed.
Companion MagicMirror `306b0eed` passes 315 scoped tests and browser checks and
includes the same-session acceptance checklist. See [release notes](releases/v0.1.20.md).

2026-12-05 published release: `v0.1.19` at `9900b62` packages the same-day assignment fix,
ordinary recurrence guard, explicit multiple-daily jobs, HA clock/confirmed-job
metadata and 28 specific pictures. All 193 backend tests and bundled-card
desktop/narrow Chrome checks pass; both card copies match. Companion MagicMirror
`2dcf5905` is already pushed. The public release ZIP's 48 checked manifest,
source, card, catalog and picture files match tested source (manifest compared
semantically after workflow formatting; other text after newline normalization).
Packaging, repository validation, hassfest and issue-release automation all passed.
No HA installation, restart or household-state mutation performed.
See [release notes](releases/v0.1.19.md).

2026-12-05 ordinary recurrence correction (source only): completing an overdue
calendar job counts for its submission day; next ordinary recurrence advances
beyond that day. Early-availability windows cannot create another ordinary job on
the same completion day. Explicit repeat-after-approval keeps same-day behavior.
Delayed approval of a previous day's submission still permits today's scheduled
job. Rejection reopens the original ID without creating a new job. All 193 tests
pass, including overdue rejection/retry and early-availability regressions. No
existing jobs, balances, rewards or history were rewritten; no release/deployment
or installed HA acceptance is claimed.

Updated 2026-12-05. Source-only chore-picture catalog update: added 28 object
asset keys while retaining all ten generic keys, mapped matching stock chores to
specific pictures, and exposed the sorted supported keys in workflow snapshots
for client capability gating. Import identity/catalog version and defaults are
unchanged; legacy generic-picture rendering remains supported. Catalog and
workflow regression coverage includes asset validation, stock mappings, JSON
round-trip, and non-persisted snapshot keys. Fixed the offline setup tool's old
picture-based assignment heuristic to use stable category identity instead;
changing artwork cannot turn personal chores into rotating shared jobs.
All 191 backend tests pass, including a full-picture-swap regression preserving
assignments, schedules, enabled flags and points. Companion MagicMirror
`54cf01bf` passes 312 scoped tests and portrait/mobile picture/chooser checks.
No live writes, release, version bump, or deployment performed.

Updated 2026-12-04. Published release is `v0.1.18` at `48cf686`, adding the stock catalog, private bulk importer, rotations, conditional jobs, pictures and parent-reviewed reward requests. Installation and live acceptance are not claimed. Marketplace is the household update path.

## Current state

- 2026-12-04 scheduling follow-up (source update; not released): schedule edits
  now include today without duplicating outstanding/approved ordinary jobs.
  Added opt-in `schedule.repeat_after_approval` and capability, independent stream
  and rotation safety, and undo that cancels only an untouched open successor;
  reapproval reopens the same job without skipping a rotation turn. Newer progress
  refuses undo atomically. Save/review/undo responses include detached
  `affected_occurrences` (undo includes its cancelled successor); snapshots expose
  HA-local `server_time`/`timezone`. Native Add prefers that clock, while Edit
  preserves its original anchor; no hard-coded 11/28 default was found. All 190
  backend tests and synthetic Chrome desktop/narrow checks pass, including stale
  browser clock, midnight, retry/restart and rollback. See [contract](WORKFLOW_V2.md).
  Companion MagicMirror `0e5d354c` adds optional Manage filters, larger pictures,
  distinct review status colors, HA-clock defaults and confirmed-job overlays;
  its 295 scoped tests and portrait/mobile browser checks pass. No version bump,
  release, installation, live household write or live acceptance is claimed.

- 2026-12-04 catalog/bulk setup implementation: 59 inactive stock chores, three
  routine templates, 11 draft rewards, nine categories, custom templates and ten
  original reusable illustrations. The private importer previews field changes,
  flags duplicates/reward adoption, binds 30-minute receipts to the full store,
  backs up/read-verifies before atomic apply, and preserves all existing accounting.
  Added daily/weekly/per-job rotation, manual paired outings and parent-reviewed
  reward requests. Legacy active purchases also request approval. Step points
  remain immediate; bonuses remain parent-reviewed as selected. All 165 backend
  tests and native-card browser checks pass; MagicMirror `7432fca3` passed 288 tests
  and portrait/narrow Chrome flows. A private all-inactive household manifest and
  review were generated outside Git without contacting HA. Member IDs and final
  item selections remain for user review; no import, repricing, installation,
  restart or live balance change occurred. See [release notes](releases/v0.1.18.md)
  and [import contract](../tools/CATALOG_IMPORT.md).
  Published `v0.1.18` at `48cf686`; downloaded ZIP manifest, catalog/import modules,
  request/workflow/storage/frontend modules, services, card and ten illustrations
  match tested source after newline normalization. Packaging, hassfest, the
  existing HACS-named repository validator and issue-release automation passed.

- 2026-11-28 deletion release: `delete_chore` safely archives a
  definition, cancels open jobs and stops future repeats while preserving pending
  reviews, earned points, ledger, rewards and history. Native card adds confirmed
  deletion; existing routine snapshots/references remain editable. All 97 backend
  tests, native-card Chrome checks, syntax/YAML/card parity and documentation
  checks pass. Companion MagicMirror `aa2c9f4f` passed 282 tests and portrait/narrow
  browser flows, adding delete confirmation and all-category heading sections
  without a filter. Published [v0.1.17](releases/v0.1.17.md) at `9e9d3ab`;
  downloaded ZIP manifest/backend/services/card match tested source after newline
  normalization. ZIP packaging, hassfest, the existing HACS-named validator and
  issue-release automation all passed. HA update/restart and live acceptance
  remain separate.

- 2026-11-28 multi-person assignment release: one definition accepts
  `assignees`, with independent per-person recurrence cursors and stable job
  assignment keys. Existing Anyone/single-person jobs and all balances/history
  are preserved. Shared routines retain independent per-person progress and
  bonus review. Native card assignment controls support multiple people.
  All 86 backend tests, actual-card desktop/narrow Chrome checks, syntax, service
  YAML, card-copy parity, Markdown and whitespace checks pass. Companion
  MagicMirror `6fc1cfbd` passed 279 tests and portrait/mobile browser checks,
  including the rejected-chore stale-history correction. User authorized
  publication of [v0.1.16](releases/v0.1.16.md) after testing. Published at
  `6db2336` with `chores4kids.zip`; the downloaded package's version, workflow
  modules, storage, services and bundled card match tested source after newline
  normalization. ZIP packaging, hassfest, the existing HACS-named validator and
  issue-release automation all succeeded. The user will update HA through
  Marketplace; no live data, installation or restart was performed.

- 2026-11-28 release task: published [v0.1.15](https://github.com/TheeCyclops/chores4kids/releases/tag/v0.1.15)
  at `970a8b6`, from the audited undo/named-parent backend at `8cb19fd`.
  See [release notes](releases/v0.1.15.md). All 68 backend tests pass; downloaded
  `chores4kids.zip` was inspected in memory and its manifest, workflow modules,
  storage, services and bundled card match tested source after newline
  normalization. ZIP packaging, hassfest, the existing HACS-named repository
  validator and issue-release automation all succeeded. The user will
  update Home Assistant and states HACS is no longer the household update path;
  do not assume it for future deployment guidance. No HA installation or restart
  is included in publication.

- 2026-11-28 backend implementation: audited `undo_chore_approval`,
  per-cycle reapproval awards, exact reversal/counter proof, optional named parent
  review attribution (required for undo) and snapshot capability flags. Native HA
  admin reviews retain compatibility with Unknown attribution when omitted;
  explicitly invalid parent IDs reject. Calendar/completion recurrence
  keeps eligible due-today jobs after midnight, skips older backlog, and promptly
  reconciles openings without rewinding later occurrences on undo. Negative
  balances remain provisional; trusted v0.1.14 awards support audited balance-only
  reversal without guessing earned counters. Missing/inconsistent ledgers refuse undo.
  See [API contract](WORKFLOW_V2.md). The sibling MagicMirror implementation adds
  named login and protected undo. Normal source delivery is separate from release,
  installation, activation or live HA access; none of those occurred here.
  Local checks recorded below.

- 2026-11-22 release published: [v0.1.14](https://github.com/TheeCyclops/chores4kids/releases/tag/v0.1.14) at `cd9aa2d`, with `chores4kids.zip` attached. Downloaded ZIP inspected in memory: manifest 0.1.14, workflow modules and bundled card match tested source after JSON-format/newline normalization. HACS Validation, hassfest, ZIP packaging and release automation all passed. See [release notes](releases/v0.1.14.md). No installation, live balance capture, activation or restart performed.

- 2026-11-22 implementation: opt-in chore library/occurrences, calendar and completion recurrence, overdue takeover with parent approval, ordered personal routines with immediate step points and parent-approved on-time bonus. Protected activation creates/read-verifies a private complete-store backup and balance snapshot; legacy chores become read-only without deleting records. Root/bundled card provide editors and retain rewards. See [workflow API and activation](WORKFLOW_V2.md). No live balance capture, activation, release, deployment or restart performed. Local tests and delivery results are recorded in the task completion; installed HA and MagicMirror-v2 acceptance remain pending.

- Standalone editable/release source and `/local/` bundled-card guidance are reconciled. The pre-existing staged README correction was retained in this documentation work.
- Backend implements native timing, repeat/rollover, statuses, points, shop/rewards and storage; inspect the [architecture](context/architecture.md) for source routing.
- Historical user reports confirm HACS fork updates, data survival, and time controls. The user confirms the household installation is custom-fork `v0.1.13` and that all chores returned after the update; the active runtime card resource was not independently inspected. Newer MagicMirror handoff reports working completion, approval/points, reward purchase and parent actions. Dates of those latter observations were not retained.
- Full regression coverage, repeat/rollover acceptance, card-resource inspection, and backup/restore readiness remain open [verification gaps](known-bugs.md).
- Shared reward points and longer parent unlock are planned for the next Chores page pass; no accounting or authorization changes made.

## Documentation checkpoint

Backend undo/scheduling local validation (2026-11-28): 68 in-memory backend tests
pass, including exact reversal, repeated approval cycles, HA reauthorization,
named-parent assertions, retries/restart, missing/corrupt ledger refusal,
save rollback, concurrent undo/purchase, spent points, retained future occurrences,
midnight due-today and selected-weekday/weekend recurrence, native unattributed
chore/routine approval/rejection, explicit invalid parent rejection, and realistic
v0.1.14 ledger timestamps/mutable points/rollback/retry. Python AST, service
YAML/action selector, changed Markdown lint and whitespace checks pass. These checks do not
establish installed HA or MagicMirror acceptance. Negative balance policy still
needs user confirmation; legacy balance-only undo deliberately preserves earned
statistics and records that policy in its audit. No native card changes needed.

Workflow-v2 local validation (2026-11-22): 46 in-memory backend tests pass,
including backup integrity, admin boundary, restart, failed-save rollback,
concurrent awards/purchases, overdue takeover and routine bonus accounting.
Actual bundled-card Chrome checks at 1080x1500 and 390x844 pass for quarterly
save/retry, routine ordering/save, step transport without fabricated balance
updates, rewards, archive and parent-only controls, with no page/console errors.
Browser plugin unavailable; existing Playwright/Chrome used. Python/JS syntax,
YAML, identical root/bundled card copies, changed Markdown and whitespace pass.
These are synthetic local checks; no installed HA/NUC acceptance is claimed.

Agent context, roadmap, issues, recovery, and release boundaries are documented. The 2026-10-30 rollover fix was released as `v0.1.13`, and the user reported that version installed with chores restored. Workflow-v2 source changes are recorded above; no newer HA installation or activation is claimed. Documentation commits are source checkpoints only; find them with `git log --oneline -- AGENTS.md notes README.md RELEASING.md`.

Next Chores page work should connect MagicMirror to the workflow-v2 sensor/services and parent authorization before any installed activation. Shared reward points remain a separate undecided feature. Update this file with checks, delivery and live acceptance; a complete off-host backup destination remains unresolved.

## 2026-10-30 rollover recovery

User reports missing assigned chores returned after an HA host reboot. Exact live cause remains unknown. Backend now retries missed/failed daily rollover every five minutes, serializes overlapping runs, marks a day complete only after saving, and logs start/failure/finish plus debug cleanup/skip reasons. Startup uses the same callback and refreshes sensors. Timers and startup work are cancelled on unload. Same-day template/child instances (including approved tasks) prevent retry duplicates; pending approvals, carry rules and points are preserved. No mirror layout or storage format changes.

Validation: five in-memory rollover regression tests and Python AST parsing; these isolate the HA storage/clock boundary and do not replace an installed HA integration test. Implementation committed as `c7e0539` on main and pushed to `TheeCyclops/chores4kids` after explicit user approval on 2026-10-30. No version bump, release, installation or restart. Live acceptance remains: deploy through a separately authorized release, observe midnight recovery and sensor refresh, verify no duplicate assignments or point changes, and inspect debug logs if recurrence continues.

## 2026-10-30 release v0.1.13

Prepared household release `v0.1.13` for rollover recovery. Manifest/tag sequence checked against actual fork releases; `v0.1.12` was latest. Root and bundled card hashes match and card code is unchanged. No storage schema migration. Five rollover regressions, Python syntax, and documentation checks passed; GitHub HACS Validation and hassfest passed for `ebf240b`. Published [v0.1.13](https://github.com/TheeCyclops/chores4kids/releases/tag/v0.1.13) at release commit `6f83f32`. HACS Validation, hassfest, ZIP packaging and release automation succeeded. Downloaded ZIP inspected in memory: manifest is 0.1.13, storage has the rollover guard, integration has the five-minute watchdog, and the bundled card is present. Home Assistant installation was later confirmed by the user; restart completion and midnight acceptance remain pending independent verification.

## 2026-10-30 user-reported installation acceptance

User confirms the installed version displays 0.1.13 and all chores are showing after the update. This is user-reported live recovery; points, restart completion, and an overnight rollover were not independently verified. User will observe the next rollover and return to this chat if changes are needed.
