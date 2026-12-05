# Chore library and personal routines

Implemented 2026-11-22 in the authoritative Desktop checkout. This is an opt-in
backend and bundled-card capability, not a claim of release, installation,
activation, live balance capture, or MagicMirror integration.

## Protected activation

### Catalog setup and rewards extension (2026-12-04)

The inactive stock catalog and administrator-only bulk setup are documented in
[the import contract](../tools/CATALOG_IMPORT.md). Preview/apply use separate
private receipts/backups and never activate the workflow. Current family balances,
old occurrences, routine runs, ledger and purchases are preserved. New reward
adoption/repricing requires explicit preview resolution; installation does not
apply the stock price list or populate a family automatically.

Definitions optionally carry `rotation` (daily, weekly or occurrence; people,
anchor and first index), `manual`, `linked_return_id`, `image_key` and assistance.
Rotation is exclusive with independent assignees and uses one stable stream.
`activate_chore` requires admin, named parent, definition ID/current revision and
optional chosen child. It creates a manual job, and a blocked paired return when
configured. Submitting the outward job opens its return. Retry and outstanding-job
guards prevent duplicate outings; parent approval still controls chore points.

`request_reward` is a child action with `child_id`/`item_id`; `review_reward` is
admin/named-parent-only with request ID/current revision and approve/reject.
Pending/rejected requests spend nothing. Approval rechecks price/availability and
funds, writes one purchase and an immutable ledger entry, then optionally dispatches
configured HA actions using persisted at-most-once claims. A crash after a claim
can lose an external action but cannot duplicate it; approval is not rolled back
after a committed purchase. Private action payloads are excluded from snapshots.
The active legacy buy service also creates a request. Inactive legacy installations
retain their old buy behavior. Existing purchases are not reinterpreted.

Routine step points remain immediate; only the eligible completion bonus requires
review. The user explicitly selected preserving this behavior during setup.

Existing installations continue using the legacy workflow until explicitly
activated. People, IDs, balances, earned counters, rewards, purchases, categories,
settings and old tasks remain in the existing HA storage. The new `workflow`
extension has its own `schema_version: 2`; the existing HA Store container remains
version 1. Unknown extension versions refuse to load rather than overwrite data.

An authenticated HA administrator calls `chores4kids.prepare_workflow` with service
response enabled. The server writes the complete current store to a separate
private HA Store named `chores4kids_workflow_backup`, including a dated balance
snapshot for every person. It reads the copy back and returns only its `id`,
`checksum`, `protected_digest` and `created_at`. This is a migration recovery copy,
not a complete off-host Home Assistant/VM backup; see [recovery](context/recovery.md).

Before activation, independently retain the recovery copy and verify it can be
read with each child's exact balance, catalog, purchases, and task history intact.
Do not paste this private data into Git or public logs. Call `workflow_action`
with action `activate` and payload containing a unique `request_id`, `backup_id`
(the returned `id`) and returned `protected_digest`. The server verifies the
backup checksum and unchanged complete current storage. Changes since preparation
require preparing again. Callers cannot bypass verification with a boolean flag.
After activation preparation cannot overwrite the baseline backup.

Activation archives old chores logically; it does not delete or convert them.
Legacy task writes, resets, direct point adjustments, child deletion and purchase
history clearing are blocked. Existing reward interfaces remain. Read-only legacy
history is exposed through `archived_tasks` on the existing task sensor and Archive
in the bundled parent card. The task sensor's active `tasks` and child task arrays
are empty once archived; old consumers must upgrade before activation.

Do not downgrade activated storage to old code: an older save could discard the
extension. Recovery requires a matching tested storage backup or a compatible
forward fix. There is intentionally no destructive reset/automatic rollback API.

## Dashboard API

The new workflow sensor has unique ID `chores4kids_workflow_v2`. Discover its
actual entity ID; do not assume an HA-generated slug. Its attributes include
`schema_version`, `active`, `definitions`, `occurrences`, `routines`, `runs`,
`eligible`, and `archived_task_count`. Snapshots also expose `server_time` (current
HA-local offset-aware ISO timestamp) and `timezone` (HA timezone name, normally
IANA; fixed-offset clocks may expose an offset name). These are generated on read,
never persisted. Prefer this clock over a potentially stale display clock for
new-date defaults; advance from receipt using monotonic elapsed time and use the
named timezone where available, otherwise the timestamp's offset. Missing/invalid
clock fields permit a client-local fallback. Never replace an existing anchor
merely because it is in the past. Private activation snapshots, request
receipts and award ledger are excluded. Point and shop sensor IDs stay unchanged.
Snapshots now include `capabilities: {undo_chore_approval: true,
parent_attribution: true, multi_assignee_chores: true, delete_chore: true,
repeat_after_approval: true, affected_occurrences: true}`. Consumers must check these
flags (missing means unsupported) before showing Undo, sending named-parent review
payloads, or offering multi-person chore assignment.

Use `chores4kids.workflow_action` with `action` and `payload`. Every payload needs
a unique `request_id`; reuse it for a retry of the identical operation. Responses
are optional and contain `result`. Changed content with the same request ID is a
conflict. State and award-key checks also stop duplicate awards with new IDs.

When `capabilities.affected_occurrences` is true, `save_chore`, `review_chore`
and `undo_chore_approval`
return `{result: {...record, affected_occurrences: [occurrence, ...]}}`. `record`
is respectively the saved definition or reviewed/undone occurrence. The optional array
contains detached copies of **all current open/awaiting_approval occurrences of
that same definition**, across its assignment streams, after reconciliation.
Undo additionally includes the cancelled untouched successor so clients can hide
it immediately. Otherwise it excludes approved, cancelled, blocked and unrelated
jobs. It contains only
the ordinary public occurrence records already available in snapshots, never
ledgers, receipts, activation backups, balances or other private store data.
This permits clients to overlay newly opened jobs before the next sensor poll.
It is not a full sensor snapshot or a replacement for eventual polling, and a
retried request returns its original (possibly older) receipt, not refreshed jobs.
The array is never stored on definitions or occurrences. Normal private request
receipts retain the detached response for idempotent retry, including on restart.

| Action | Required payload beyond request_id |
| --- | --- |
| `save_chore` | `title`, `schedule`; optional `id` + current `revision` for edits, `description`, `points`, `assignees` (person ID array), legacy `assignee` (person ID or null), `categories` (ID list), `enabled` |
| `delete_chore` | `id` (definition), current integer `revision`, `parent_id`: `dad` or `mom` |
| `edit_occurrence` | `id`, current `revision`; optional `assignee`, offset-aware ISO `due` |
| `submit_chore` | `id` (occurrence), `child_id` (actual completer) |
| `review_chore` | `id`, `decision`: `approve` or `reject`; optional `parent_id`: `dad` or `mom` |
| `undo_chore_approval` | `id` (approved occurrence), current integer `revision`, `parent_id`: `dad` or `mom` |
| `save_routine` | `title`, `people` (IDs), `weekdays` (0=Monday), `start_time`, `finish_time`, ordered `steps`, `bonus`; optional `id` + `revision`, `enabled` |
| `check_step` | `run_id`, `step_id`; no uncheck operation |
| `review_routine` | `run_id`, `decision`: `approve` or `reject`; optional `parent_id`: `dad` or `mom` |
| `adjust_points` | `child_id`, signed integer `amount`, mandatory `reason` |
| `tick` | No extra fields; scheduler reconciliation |

All actions except `submit_chore` and `check_step` require an authenticated HA
administrator at the service boundary. Completing users select a household
person; this is not per-person authentication. MagicMirror must continue enforcing
its parent gate before issuing admin actions through its trusted HA connection.
No token or PIN enters the sensor payload.

Undo and Delete require named parent attribution. Chore/routine reviews retain compatibility
with native HA admin clients: omitting `parent_id` records a null parent ID and
`Unknown` name, never an inferred Dad/Mom. Explicit invalid values (including
null or empty values) reject the review. When supplied, the backend validates
`parent_id` and derives canonical `Dad`/`Mom` names; caller
name fields are ignored. Approval records and awards carry `approved_parent_id`
and `approved_parent_name`; chore rejections and routine reviews carry
`reviewed_parent_id`/`reviewed_parent_name` (including routine bonus ledger).
Undo records and reversal ledger carry `undone_parent_id`/`undone_parent_name`.
HA context supplies `actor_id`, overriding any caller value, independently of
named parent attribution. MagicMirror must authorize the named parent's session
server-side and require named identity itself; HA validates the caller's current
admin rights even on retries. Native HA admin card reviews continue working
without review-card changes.

### Delete means safe archival

Definition `categories` is an existing string array: clients can use starter and
custom category strings directly and filter locally. No new category CRUD API is
required. Saves, delete results and tombstones retain those strings unchanged.

`delete_chore` requires current HA admin authorization, including on identical
request retries. It returns the updated definition in `result`. The server sets
`deleted_at` (offset-aware ISO timestamp), `deleted_by` (HA actor),
`deleted_parent_id` and canonical `deleted_parent_name`, disables the definition,
and increments its revision. The definition remains a tombstone in snapshots and
storage so history stays referenced. Missing/invalid IDs, non-integer revisions,
stale revisions, and missing/invalid parents reject atomically. An identical
`request_id` and payload returns the original receipt, including after restart;
changed content conflicts. A new request against a tombstone rejects
`chore_deleted` (a stale revision instead returns `revision_conflict`).

Only `open` occurrences of that definition, across all assignment streams, change
to `cancelled` with revision incremented. Approved and `awaiting_approval`
occurrences remain unchanged, as do award ledgers, balances, earned counters,
rewards and purchases. Pending reviews stay visible to parents and can still be
approved normally. Rejection records its usual audit but ends in `cancelled`,
not `open`; undo of an earlier approval remains reviewable under the same rule.
Deletion does not reverse points. Failed persistence rolls back the complete
operation and receipt. No future jobs are generated for tombstones; `save_chore`,
`submit_chore` and `edit_occurrence` against deleted chores reject `chore_deleted`.

Consumers hide deleted definitions from Library and all their occurrences from
Today, including pending/approved ones, while retaining parent review/history.
The native HA admin editor offers Delete only with `capabilities.delete_chore`,
requires Dad/Mom selection and confirmation, and keeps failed-request retry IDs.
Deleted history remains in the parent Archive; pending reviews remain in Approvals.
The backend `eligible` array excludes deleted definitions defensively.

Deleting a chore does not alter routine definitions, copied steps or existing
runs. Routine steps are independent snapshots and remain usable, including future
runs. `save_routine` rejects new references to deleted chores (`chore_deleted`),
but permits an existing routine's step to retain its existing `id` + `chore_id`
reference when saving that routine. New routines and new/reassigned step IDs
cannot copy a tombstone. This does not add a restore or hard-delete action.

### Multiple assignees and recurrence streams

One library definition can serve any number of people, for any chore title.
`assignees: []` means one shared Anyone job, `[id]` means one personal job, and
multiple IDs mean a separate ordinary occurrence per selected person. IDs must be
nonempty, exact existing person IDs; invalid arrays, duplicate IDs and nonexistent
people reject atomically. Each occurrence still has one `assignee` and one
`original_assignee`; submissions, approvals, points and undo remain independent.
Overdue takeover and mandatory parent approval are unchanged.

Definitions retain legacy `assignee`: the ID for a singleton, otherwise `null`.
When both fields are supplied, `assignee` must exactly match that projection or
the backend returns `conflicting_assignees`. Legacy-only creation/singleton edits
still accept an ID or `null` (omission means Anyone). On an existing multi-person
definition, omitted/null legacy `assignee` preserves all selected people; a
legacy-only singleton write returns `multi_assignee_requires_assignees`. Changing
that selection requires an explicit `assignees` array. This prevents older clients
from silently converting a multi-person definition into a shared or singleton job.

Each occurrence has a stable `assignment_key`: `child:<original_assignee>` or
`anyone` for originally unassigned jobs. It does not change with occurrence-only
reassignment or overdue takeover. Keys are scoped to a definition, not global
occurrence identifiers. Definitions expose server-managed `assignment_cursors`,
mapping each assignment key to its next ISO due date or `null` when exhausted.
Removed members' cursor keys are retained. Legacy `next_due` is the earliest
non-null cursor among currently selected assignments, or `null`; clients must not
use that summary to generate occurrences. For example:

```json
{
  "assignees": ["kaia-id", "xander-id"],
  "assignee": null,
  "assignment_cursors": {
    "child:kaia-id": "2026-11-23",
    "child:xander-id": "2026-11-24"
  },
  "next_due": "2026-11-23"
}
```

An open/pending job blocks only its own assignment stream. Approval advances only
that key; undo/reapproval never rewind it or touch a sibling's cursor. Membership
edits preserve existing jobs, approvals, history, ledgers, balances and rewards.
Removed assignments stop generating jobs, but existing jobs remain reviewable.
Unchanged schedules retain existing cursors (including when a member is readded);
new keys begin on the first eligible date on/after today. Schedule changes rebase
all cursor keys to the first eligible date on/after today, preserving existing jobs.
Ordinary schedules skip already-approved due dates within each assignment stream;
editing a due time cannot duplicate today's approved job or revive an exhausted
one-time job on that same date. Outstanding jobs remain unchanged and block only
their own stream. The anchor is retained, including its month-end/weekday intent.
Old single-assignee definitions lazily acquire their cursor/array fields, and old
occurrences derive their keys from original ownership, not a reassigned owner.
Tick/restart reuse existing open/pending jobs without creating duplicates.

`save_chore` returns the full saved definition under `result`, including
`assignees`, legacy `assignee`, `assignment_cursors`, `next_due` and `revision`.
Cursors are authoritative server output, not caller-editable state. The sensor
normalizes legacy records on its copy without writing storage; successful writes
persist lazy upgrades inside the existing lock/save/rollback boundary.

Schedule example:

```json
{
  "anchor": "2026-12-01",
  "due_time": "18:00",
  "basis": "calendar",
  "unit": "months",
  "every": 3,
  "lead_days": 7,
  "weekdays": [],
  "once": false
}
```

`basis` is `calendar` or `completion`; `unit` is `days`, `weeks`, or `months`.
Selected weekdays require calendar/every-one-week. `once` disables repetition.
`lead_days` defaults to zero; jobs open at local midnight that many days before
the deadline. A disabled definition is library-only/paused; it does not create
standalone occurrences. Existing open occurrences remain when a schedule pauses.
All times use HA's timezone, with spring-gap times advanced and ambiguous autumn
times using the first occurrence. Month-end intervals preserve the anchor day,
clamped when necessary; quarterly is three calendar months.

### Repeat immediately after parent approval (2026-12-04)

Optional `schedule.repeat_after_approval` is a strict boolean, default `false`.
False is normalized to omission for compatibility with existing catalog schedules.
Require `capabilities.repeat_after_approval` before offering this option. Existing
`basis`, `unit` (`days`/`weeks`/`months`), positive `every`, weekday, date/time and
lead-day validation remains unchanged; no `hours` or intraday interval unit exists.
True combined with `once` rejects `repeat_after_approval_excludes_once`; true on
a manual-only chore rejects `repeat_after_approval_excludes_manual`, including
through catalog import validation.

The existing date/interval/weekday/opening settings schedule the first job. Each
first approval of an occurrence then sets that stream's cursor to the approval's
HA-local date and immediately reconciles a new job, due at the configured time
that day (possibly already overdue). Subsequent intervals/weekdays do not delay
the next job. Open, blocked and pending jobs block further generation in their
stream; submit/reject/tick alone cannot generate a successor. Paused, deleted,
removed-assignee and manual definitions retain their normal generation guards.
Anyone is one shared stream; independent assignees advance separately. Daily and
weekly rotations use the new job's due date; occurrence rotation advances exactly
once per successfully created job, not on submission, rejection or request retry.
Creation, approval award, cursor, rotation counter and receipt save atomically.

Approval-driven jobs retain `repeat_after_approval: true` as chain provenance,
including preexisting jobs first approved after opting in. The predecessor gets
a server-managed `repeat_successor_id` when the next job opens, including after
reenabling a paused definition. These audit fields are not caller-editable.
For this mode, undo atomically cancels a recorded **untouched open successor**
and restores the prior job to pending using the existing audited point reversal.
Untouched means no edits, submissions, rejections, approvals or user-progress
history; only this feature's own prior cancel/reopen cycles are exempt. Successor
`repeat_undo_cancellations` retains named-parent/actor/time/predecessor audit;
`cancelled_by_undo` marks the reversible cancellation. Its points and rotation
counter are untouched. Undo's response includes that cancelled successor plus
current open/pending jobs, without persisting response arrays on either record.
Reapproval (or reenable after a paused reapproval) reopens the **same successor
ID, snapshots and assignee**, removes the active cancellation marker and does not
advance rotation/cursor or create a replacement. Repeated undo/reapproval remains
one award/reversal per cycle and one outstanding job per stream.

Undo rejects `undo_newer_occurrence_outstanding` if the successor is pending,
approved, blocked, edited or previously attempted, or if any other outstanding
job exists in that stream. Refusal is atomic and remains enforced after opting
out: no point reversal, history/revision change, or loss of newer progress.
Ordinary calendar/completion undo behavior is unchanged; no routine, purchase or
unrelated stream is cancelled or reversed.

An overdue or awaiting-approval occurrence blocks further copies of its assignment
stream, not siblings sharing the same library definition. Approved calendar jobs
advance from the occurrence's due day, keeping
today if eligible and skipping only dates earlier than today. A
completion-based interval uses the submission date, not the approval date; if
approval misses several intervals, dates earlier than today are skipped while
preserving selected weekdays and month-end anchors. Approval reconciles openings
immediately through the existing tick guard; future opening windows still wait.
Editing
a definition changes future occurrences only. Occurrence edits preserve original
ownership and require the current revision; pending/approved jobs cannot be edited.
The existing startup/midnight/five-minute watchdog reconciles new openings and
routine starts. Sensors compute overdue eligibility from current server time.

Ordinary chores go `open -> awaiting_approval -> approved`, or rejection reopens
the same occurrence. An owner can submit an open job; another person must wait
until strictly past its deadline. Unassigned jobs are available from their opening
time. Original assignee and actual completer remain separate. Only approval awards
the snapshotted points to the completer. Pending jobs cannot be stolen.

### Audited approval undo

`undo_chore_approval` returns the same `result` occurrence shape as a review,
now `awaiting_approval` with an incremented revision. It retains the original
submission/completer, ownership, prior approvals/rejections and original ledger.
`approvals` and `undos` are append-only occurrence audit arrays. Approval advances
recurrence once; undo/reapproval never rewind that cursor or delete/duplicate
later occurrences, even if those have already been submitted or approved.
Approval-driven repetition cancels only its untouched open successor as specified
above, refusing across newer progress; it never creates parallel pending reviews.

The first approval retains ledger key `chore:<occurrenceID>`. Further cycles use
`chore:<occurrenceID>:approval:<cycle>`; the occurrence records `approval_cycle`
and `approval_ledger_key`. Each reversal uses `reversal:<originalAwardKey>` and
records `original_award_key`, exact negative awarded amount, before/after balance,
HA actor, timestamp and named parent. Reapproval awards once per new cycle.
Undo never reads mutable chore points to determine the reversal amount.
Earned counters reverse the award's recorded effects, touching monthly/weekly
counters only if they still represent that award's period.

Proof must include matching child, chore award kind, integer amount/balances,
exact balance arithmetic and matching HA actor if the occurrence records one.
Offset-aware timestamps must satisfy submission <= award <= approval <= now;
award and approval timestamps may differ because v0.1.14 called the clock twice.
Missing/inconsistent proof returns `undo_award_proof_required` without changes.
New-cycle awards additionally require matching occurrence/cycle and recorded
counter effects. Partially missing new proof cannot fall back to legacy handling.

Existing v0.1.14 approvals are supported using their original
`chore:<occurrenceID>` ledger key without requiring new occurrence/cycle/counter
fields. Their reversal explicitly records `counter_policy: legacy_balance_only`
and empty `earned_effects`: spendable balance reverses the exact stored award,
but lifetime/monthly/weekly earned totals are left unchanged, because historical
period effects cannot be proved. No counters are guessed or reset. The original
approval is retained in the occurrence audit before reapproval. Subsequent
reapprovals earn normally; their reversals use `counter_policy: recorded_effects`.
Thus legacy earned statistics can still include a reversed historical award;
this conservative counter policy is explicit in both ledger and undo history.

Stale revisions return `revision_conflict`; non-approved occurrences reject undo.
Retry an identical payload with the same `request_id` for its saved response,
even after reapproval; a new request ID cannot undo an already-undone cycle.
The receipt, ledger, occurrence, balances, counters and newly opened jobs share
one lock/save/rollback boundary with existing reward writes. Purchases, catalog
and unrelated balances are never removed or reset.

Provisional spending policy: undo may make the spendable balance negative when
points have been spent. This is isolated in `reversal_balance` pending the user's
final policy decision; it does not refund or cancel reward purchases.

## Routine rules

The full-routine bonus is a positive amount added to the combined step points.
Steps contain stable `id`, `title`, `points`, optional `duration_minutes` and optional
`chore_id` reference. The card can add a step from the library or create it directly,
then move it up/down. Library references copy content into the routine; they do
not mark a separate standalone household occurrence complete. Use disabled
definitions for library chores intended only as routine steps.

Each assigned person receives a separate scheduled run with a snapshot of ordered
steps, points and bonus. Checking a step immediately credits that person once.
The same routine definition's `people` array already supports multiple people;
checked steps, pending/approved bonuses and next-day runs are isolated per person.
The ledger retains previous/new balance, amount, award kind and timestamp. No
ordinary uncheck or automatic deduction exists. Parent corrections use
`adjust_points`, recording the reason and exact before/after balances.

All steps checked by the finish time make the extra bonus `awaiting_approval`.
Parent approval awards it once, even after a later run starts. Rejection retains
all step points. Late steps can earn their base points until reset, but cannot
qualify the run for its bonus. Partial/missed runs retain earned points and close
at the next scheduled run's start. Routine steps never become shared takeover jobs.
Routines finish on the same local day after their start; overnight routines are
not supported in this version. The next scheduled run starts fresh. Routine edits
affect future runs, leaving existing runs and pending bonus reviews intact.

## Compatibility and validation

Root and bundled card sources must remain identical. The native chore editor uses
capability-gated per-person checkboxes (no selections means Anyone), retaining
multi-person assignments even when an assigned person's sensor is unavailable.
Older backends retain the single-owner editor. The active-workflow branch
provides Today, library/schedule forms, ordered routine editors, approvals, rewards,
and a read-only archive. Existing card behavior remains when inactive. Existing
reward creation/editing and purchase services are retained; new workflow writes
and legacy store writes share a reentrant lock. Failed saves restore in-memory
awards/balances and reward purchase state rather than acknowledging unsaved work.

Run `python -m unittest discover -s tests -v`. Tests use HA boundary stubs, not an
installed integration. `node tests/browser_workflow.cjs` exercises the actual
bundled card in Chrome with synthetic state. It uses the sibling MagicMirror's
existing Playwright installation (or `PLAYWRIGHT_MODULE`) and the card's existing
Lit CDN import. Screenshots are temporary. No household service calls occur.

Multi-assignment local validation (2026-11-28): all 86 backend tests pass, including
per-person recurrence, isolated approval/rejection/undo, membership/schedule edits,
legacy lazy upgrades, retries/restart, failed-save rollback and shared routine
steps/bonuses/new-day isolation. Native-card synthetic Chrome checks pass at
1080x1500 and 390x844 for multi-person edit/retry, singleton/Anyone selection,
missing-person preservation and existing routine/reward flows, without page or
console errors. Browser plugin/skill unavailable; existing Playwright used.
Python/JS syntax, service YAML, identical card copies, Markdown and whitespace
checks pass. This does not establish installed HA or MagicMirror acceptance.

Release, HACS installation, backup capture and explicit activation are separate
operations. Before activation update the MagicMirror bridge/UI to consume the new
sensor/services, verify parent gating, and confirm the backup/balance report.
Then test controlled chores/routines, purchases, retries, restart, midnight,
approval attribution and unchanged historical records in installed HA.
