# Chores4Kids issues and verification gaps

Updated 2026-12-13. User reports missing assignments recovered after an HA host reboot; exact cause is unconfirmed. Missing validation is not proof of failure.

| ID | Status / evidence | Verification and acceptance |
| --- | --- | --- |
| C4K-B01 | Pending live confirmation: missing assignments recovered after reboot on 2026-10-30; rollover had only midnight/startup triggers | Guarded five-minute retry, serialization, diagnostics and same-day duplicate protection implemented; five local regression tests pass. User confirms 0.1.13 installed and all chores showing on 2026-10-30; actual overnight rollover remains pending observation |
| C4K-B02 | Locally fixed 2026-12-04: schedule edits used exclusive `after=today`, skipping today's occurrence and exhausting a one-time schedule | Inclusive rebase preserves outstanding jobs and skips approved ordinary due dates; 190 backend tests and native-card synthetic browser checks pass. Existing first-due anchors are not stale defaults and remain unchanged; new dates prefer snapshot HA time. Installation/live clock and recurrence acceptance remain unverified; see [contract](WORKFLOW_V2.md) |
| C4K-V01 | User confirms the household installation is custom-fork `v0.1.13`; the published ZIP contained the bundled card, but active resource provenance is not independently inspected | Verify one active `/local/` card resource without exposing credentials if a live acceptance pass is needed |
| C4K-V02 | Timing/repeat/rollover coverage incomplete despite historical working controls; no current failure reported | Optional confidence pass: create/update defaults and overrides, generated assignments, scheduled-day rollover, timezone boundaries and restart persistence against the source contract |
| C4K-V03 | Completion/points/rewards working per user handoff; complete regression coverage absent; no current failure reported | Optional confidence pass: exercise configured approval/skip-approval, rejection, purchase, insufficient balance, duplicate requests and persisted accounting with authorized test records |
| C4K-V04 | Current Home Assistant backup and tested recovery unknown; no destination is available yet | Establish a destination first, then create a secure complete backup and restoration test before server upgrade or storage migration |
| C4K-V05 | v0.1.21 published 2026-12-09 with lifecycle timing, independent pending reviews, fresh routine runs and first-start backup/repair; local checks and package validation pass, but installed HA/NUC behavior remains unverified | After a separately authorized Marketplace update and HA/MagicMirror restart, verify the running lifecycle metadata, child/shared timing, fresh routine runs, and backup/repair preservation of balances/history; do not infer live acceptance from publication or local tests |

Historical duplicate/manual-copy and uncertain card-source problems were reportedly resolved through HACS adoption. Do not remove active components to replay the old cleanup. Reproduce any new instance first.

Hub flashing/date drift are MagicMirror issues, not established backend faults. Longer parent sessions and shared reward points are enhancements, recorded in [backlog](backlog.md).

For a new bug add expected/actual behavior, reproduction, environment/date, references, safe workaround, and acceptance. Label open, pending live confirmation, mitigated, or resolved based on evidence.
