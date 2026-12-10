"""Backend regression tests; isolated from live household storage."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import importlib
import unittest
from unittest.mock import AsyncMock

from test_rollover import storage

catalog = importlib.import_module('rollover_subject.catalog')


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('x', 'Xander', points=70), storage.Child('d', 'Dad', points=25)]
        self.store.items = [storage.ShopItem('reward', 'Movie', 10)]
        self.store.purchases = [storage.Purchase('purchase', 'x', 'reward', 'Movie', 10)]
        self.store.tasks = [storage.Task('legacy', 'Old chore', 5, assigned_to='x')]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.now = datetime(2026, 11, 23, 8, tzinfo=timezone.utc)
        self.w.now = lambda: self.now
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        if action in ('review_chore', 'review_routine', 'undo_chore_approval', 'review_reward'):
            payload.setdefault('parent_id', 'dad')
        return await self.w.execute(action, dict(request_id=str(self.serial), **payload))

    async def activate(self):
        await self.act('activate', protected_digest=self.w.digest(), backup_verified=True, backup_id='private-backup')

    def schedule(self, **values):
        return dict(anchor='2026-11-23', due_time='07:30', unit='days', every=1, **values)

    async def chore(self, **values):
        return await self.act('save_chore', title='Feed dogs', points=3, assignee=values.pop('assignee', 'x'),
                              schedule=values.pop('schedule', self.schedule()), **values)

    async def routine(self, **values):
        return await self.act('save_routine', title='Morning', people=['x'], weekdays=[0, 1, 2, 3, 4],
                              start_time='06:00', finish_time='08:30', bonus=5,
                              steps=[dict(id='a', title='Dress', points=1), dict(id='b', title='Bag', points=1)], **values)

    def occurrence(self):
        return next(iter(self.w.data['occurrences'].values()))

    def routine_run(self):
        return next(iter(self.w.data['runs'].values()))

    async def test_activation_preserves_all_protected_records_and_legacy(self):
        before = self.w.protected()
        tasks = deepcopy(self.store.tasks)
        await self.activate()
        self.assertEqual(before, self.w.protected())
        self.assertEqual(tasks, self.store.tasks)
        self.assertEqual(self.w.data['activation']['protected'], before)
        await self.store.daily_rollover()
        self.assertEqual(tasks, self.store.tasks)

    async def test_activation_requires_matching_snapshot(self):
        with self.assertRaises(ValueError):
            await self.act('activate', protected_digest='wrong', backup_verified=True, backup_id='backup')
        self.assertFalse(self.w.data['active'])

    async def test_inactive_workflow_rejects_writes(self):
        with self.assertRaisesRegex(ValueError, 'not_active'):
            await self.chore()

    async def test_overdue_takeover_awards_only_after_approval(self):
        await self.activate()
        await self.chore(assignee=None, rotation=dict(mode='daily', people=['x', 'd'],
                                                     anchor='2026-11-23'))
        o = self.occurrence()
        await self.act('submit_chore', id=o['id'], child_id='d')
        self.assertEqual(self.store.children[1].points, 25)
        self.assertEqual(o['original_assignee'], 'x')
        await self.act('review_chore', id=o['id'], decision='approve')
        self.assertEqual([c.points for c in self.store.children], [70, 28])

    async def test_reserved_before_due(self):
        await self.activate()
        self.now = self.now.replace(hour=7)
        await self.chore()
        with self.assertRaisesRegex(ValueError, 'reserved'):
            await self.act('submit_chore', id=self.occurrence()['id'], child_id='d')

    async def test_pending_cannot_be_taken_and_rejection_reopens(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        with self.assertRaisesRegex(ValueError, 'not_open'):
            await self.act('submit_chore', id=oid, child_id='x')
        await self.act('review_chore', id=oid, decision='reject')
        o = self.w.data['occurrences'][oid]
        self.assertEqual(o['assignee'], 'x')
        self.assertIsNone(o['completed_by'])
        self.assertEqual([c.points for c in self.store.children], [70, 25])

    async def test_one_outstanding_across_many_missed_dates(self):
        await self.activate()
        await self.chore()
        self.now = self.now.replace(month=12, day=23)
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)
        self.assertEqual(self.occurrence()['status'], 'expired')
        self.assertEqual(len(self.w.snapshot()['eligible']), 1)

    async def test_concurrent_submissions_only_one_wins(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        results = await asyncio.gather(self.act('submit_chore', id=oid, child_id='d'),
                                       self.act('submit_chore', id=oid, child_id='x'), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)

    async def test_approval_retry_and_restart_do_not_double_award(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        payload = dict(request_id='approval', id=oid, decision='approve', parent_id='dad')
        await asyncio.gather(self.w.execute('review_chore', payload), self.w.execute('review_chore', payload))
        saved = deepcopy(self.w.data)
        self.w.data = saved
        await self.w.execute('review_chore', payload)
        self.assertEqual(self.store.children[0].points, 73)

    async def test_failed_save_rolls_back_points_and_ledger(self):
        await self.activate()
        await self.routine()
        before = deepcopy(self.w.data)
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.act('check_step', run_id=self.routine_run()['id'], step_id='a')
        self.assertEqual(self.w.data, before)
        self.assertEqual(self.store.children[0].points, 70)

    async def test_step_immediate_bonus_only_parent_approved(self):
        await self.activate()
        await self.routine()
        rid = self.routine_run()['id']
        await self.act('check_step', run_id=rid, step_id='a')
        await self.act('check_step', run_id=rid, step_id='a')
        self.assertEqual(self.store.children[0].points, 71)
        await self.act('check_step', run_id=rid, step_id='b')
        self.assertEqual(self.store.children[0].points, 72)
        await self.act('review_routine', run_id=rid, decision='approve')
        self.assertEqual(self.store.children[0].points, 77)

    async def test_late_steps_keep_partial_points_without_bonus(self):
        await self.activate()
        await self.routine()
        rid = self.routine_run()['id']
        await self.act('check_step', run_id=rid, step_id='a')
        self.now = self.now.replace(hour=9)
        await self.act('check_step', run_id=rid, step_id='b')
        self.assertEqual(self.routine_run()['bonus_status'], 'late')
        self.assertEqual(self.store.children[0].points, 72)
        with self.assertRaises(ValueError):
            await self.act('review_routine', run_id=rid, decision='approve')

    async def test_reset_closes_partial_without_deducting_points(self):
        await self.activate()
        await self.routine()
        rid = self.routine_run()['id']
        await self.act('check_step', run_id=rid, step_id='a')
        self.now = self.now.replace(day=24)
        await self.act('tick')
        self.assertTrue(self.w.data['runs'][rid]['closed'])
        self.assertEqual(self.store.children[0].points, 71)
        self.assertEqual(len(self.w.data['runs']), 2)
        with self.assertRaises(ValueError):
            await self.act('check_step', run_id=rid, step_id='b')

    async def test_bonus_can_be_approved_after_next_run(self):
        await self.activate()
        await self.routine()
        rid = self.routine_run()['id']
        for step in ('a', 'b'):
            await self.act('check_step', run_id=rid, step_id=step)
        self.now = self.now.replace(day=24)
        await self.act('tick')
        await self.act('review_routine', run_id=rid, decision='approve')
        self.assertEqual(self.store.children[0].points, 77)

    async def test_rejected_bonus_does_not_remove_step_points(self):
        await self.activate()
        await self.routine()
        rid = self.routine_run()['id']
        for step in ('a', 'b'):
            await self.act('check_step', run_id=rid, step_id=step)
        await self.act('review_routine', run_id=rid, decision='reject')
        self.assertEqual(self.store.children[0].points, 72)

    async def test_edit_definition_does_not_change_current_occurrence(self):
        await self.activate()
        definition = await self.chore()
        original = deepcopy(self.occurrence())
        await self.act('save_chore', **{**definition, 'title': 'Updated', 'points': 10})
        self.assertEqual(self.occurrence(), original)

    async def test_completion_interval_uses_submission_not_approval(self):
        await self.activate()
        await self.chore(schedule={**self.schedule(), 'basis': 'completion', 'unit': 'months'})
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(day=30)
        await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual(next(iter(self.w.data['definitions'].values()))['next_due'], '2026-12-23')

    async def test_month_end_and_quarterly(self):
        schedule = self.w.schedule({**self.schedule(), 'anchor': '2026-01-31', 'unit': 'months', 'every': 3})
        from datetime import date
        self.assertEqual(self.w.next_day(schedule, date(2026, 2, 1)).isoformat(), '2026-04-30')
        self.assertEqual(self.w.next_day(schedule, date(2026, 5, 1)).isoformat(), '2026-07-31')

    async def test_opening_window_and_no_premature_occurrence(self):
        await self.activate()
        await self.chore(schedule={**self.schedule(), 'unit': 'weeks', 'anchor': '2026-12-01', 'lead_days': 2})
        self.assertFalse(self.w.snapshot()['eligible'])
        self.now = self.now.replace(day=29)
        await self.act('tick')
        self.assertEqual(len(self.w.snapshot()['eligible']), 1)

    async def test_legacy_mutations_rejected_rewards_retained(self):
        await self.activate()
        for action in (self.store.reset_points(), self.store.approve_task('legacy'), self.store.assign_task('legacy', 'd')):
            with self.assertRaisesRegex(ValueError, 'legacy'):
                await action
        request = await self.store.buy_shop_item('x', 'reward')
        self.assertEqual(self.store.children[0].points, 70)
        self.assertEqual(len(self.store.purchases), 1)
        await self.act('review_reward', id=request['id'], revision=request['revision'], decision='approve')
        self.assertEqual(self.store.children[0].points, 60)
        self.assertEqual(len(self.store.purchases), 2)

    async def test_audited_parent_correction_records_previous_balance(self):
        await self.activate()
        await self.act('adjust_points', child_id='x', amount=-1, reason='Duplicate real-world check')
        entry = next(iter(self.w.data['ledger'].values()))
        self.assertEqual((entry['before'], entry['after']), (70, 69))

    async def test_snapshot_excludes_balance_backup_and_receipts(self):
        await self.activate()
        self.w.data['repairs'] = {'synthetic_repair': {
            'backup_key': 'synthetic_private_backup', 'provenance_conflicts': ['synthetic_conflict']}}
        before = deepcopy(self.w.data)
        snapshot = self.w.snapshot()
        self.assertNotIn('activation', snapshot)
        self.assertNotIn('ledger', snapshot)
        self.assertNotIn('requests', snapshot)
        self.assertNotIn('repairs', snapshot)
        self.assertEqual(self.w.data, before)
        self.assertEqual(snapshot['image_keys'], sorted(catalog.ASSET_KEYS))
        self.assertNotIn('image_keys', self.w.data)
        self.assertEqual(snapshot['capabilities'], {'undo_chore_approval': True, 'parent_attribution': True,
                                                'multi_assignee_chores': True, 'delete_chore': True,
                                                'rotation': True, 'manual_chore': True, 'images': True, 'reward_requests': True,
                                                'catalog_import': True, 'repeat_after_approval': True,
                                            'affected_occurrences': True, 'child_friendly_today': True})

    async def test_stale_edit_rejected(self):
        await self.activate()
        definition = await self.chore()
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            await self.act('save_chore', **{**definition, 'revision': 0})

    async def test_request_id_cannot_be_reused_for_other_action(self):
        await self.activate()
        await self.w.execute('adjust_points', dict(request_id='unique', child_id='x', amount=1, reason='Test'))
        with self.assertRaisesRegex(ValueError, 'request_id_conflict'):
            await self.w.execute('adjust_points', dict(request_id='unique', child_id='x', amount=100, reason='Test'))

    async def test_edit_after_approval_does_not_recreate_old_occurrence(self):
        await self.activate()
        definition = await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        await self.act('review_chore', id=oid, decision='approve')
        definition = self.w.data['definitions'][definition['id']]
        await self.act('save_chore', **{**definition, 'title': 'Renamed'})
        self.assertEqual(len(self.w.data['occurrences']), 1)

    async def test_approval_delay_does_not_generate_backlog(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(month=12, day=23)
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)
        await self.act('review_chore', id=oid, decision='approve')
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)
        self.assertEqual([o['due'][:10] for o in self.w.data['occurrences'].values()],
                         ['2026-11-23', '2026-12-23'])

    async def test_routine_step_order_and_run_snapshot_survive_edits(self):
        await self.activate()
        routine = await self.routine()
        await self.act('save_routine', **{**routine, 'steps': list(reversed(routine['steps']))})
        self.assertEqual([s['id'] for s in self.routine_run()['steps']], ['a', 'b'])
        self.assertEqual([s['id'] for s in self.w.data['routines'][routine['id']]['steps']], ['b', 'a'])

    async def test_two_people_have_independent_routine_awards(self):
        await self.activate()
        routine = await self.routine()
        await self.act('save_routine', **{**routine, 'people': ['x', 'd']})
        runs = list(self.w.data['runs'].values())
        self.assertEqual(len(runs), 2)
        for run in runs:
            await self.act('check_step', run_id=run['id'], step_id='a')
        self.assertEqual([c.points for c in self.store.children], [71, 26])

    async def test_failed_reward_save_restores_balance_and_purchases(self):
        await self.activate()
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.store.buy_shop_item('x', 'reward')
        self.assertEqual(self.store.children[0].points, 70)
        self.assertEqual(len(self.store.purchases), 1)

    async def test_timezone_deadlines_follow_wall_clock(self):
        from datetime import date
        from zoneinfo import ZoneInfo
        from test_rollover import dt
        old = getattr(dt, 'DEFAULT_TIME_ZONE', None)
        dt.DEFAULT_TIME_ZONE = ZoneInfo('America/Chicago')
        try:
            self.assertEqual(self.w.local(date(2026, 3, 8), '02:30').hour, 3)
            self.assertEqual(self.w.local(date(2026, 11, 1), '01:30').fold, 0)
            self.assertNotEqual(self.w.local(date(2026, 3, 7), '07:30').utcoffset(), self.w.local(date(2026, 3, 8), '07:30').utcoffset())
        finally:
            if old is None:
                del dt.DEFAULT_TIME_ZONE
            else:
                dt.DEFAULT_TIME_ZONE = old

    async def test_routine_award_and_reward_purchase_share_write_lock(self):
        await self.activate()
        await self.routine()
        async def delayed_save():
            await asyncio.sleep(0.001)
        self.store.async_save.side_effect = delayed_save
        request = await self.store.buy_shop_item('x', 'reward')
        await asyncio.gather(self.act('check_step', run_id=self.routine_run()['id'], step_id='a'),
                             self.act('review_reward', id=request['id'], revision=request['revision'], decision='approve'))
        self.assertEqual(self.store.children[0].points, 61)
        self.assertEqual(len(self.store.purchases), 2)

    async def test_bad_step_is_rejected_without_award(self):
        await self.activate()
        await self.routine()
        with self.assertRaisesRegex(ValueError, 'step_not_found'):
            await self.act('check_step', run_id=self.routine_run()['id'], step_id='missing')
        self.assertEqual(self.store.children[0].points, 70)

    async def approved_chore(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        return await self.act('review_chore', id=oid, decision='approve', actor_id='ha-admin')

    async def test_undo_exact_award_and_reapproval_cycles(self):
        approved = await self.approved_chore()
        oid = approved['id']
        original = deepcopy(self.w.data['ledger']['chore:' + oid])
        self.w.data['occurrences'][oid]['points'] = 19
        result = await self.act('undo_chore_approval', id=oid, revision=approved['revision'], parent_id='mom')
        self.assertEqual(self.store.children[0].points, 70)
        self.assertEqual(result['status'], 'awaiting_approval')
        self.assertEqual((result['completed_by'], result['submitted_at']), ('x', approved['submitted_at']))
        self.assertEqual(self.w.data['ledger']['chore:' + oid], original)
        self.assertEqual(result['undos'][0]['original_award_key'], 'chore:' + oid)
        self.assertEqual((result['undos'][0]['before'], result['undos'][0]['after']), (73, 70))
        self.assertEqual(result['undone_parent_name'], 'Mom')
        for cycle in (2, 3):
            approved = await self.act('review_chore', id=oid, decision='approve', parent_id='mom')
            self.assertEqual(approved['approval_ledger_key'], f'chore:{oid}:approval:{cycle}')
            self.assertEqual(self.store.children[0].points, 89)
            await self.act('undo_chore_approval', id=oid, revision=approved['revision'])
            self.assertEqual(self.store.children[0].points, 70)
        self.assertEqual(len(self.w.data['occurrences']), 1)
        self.assertEqual(len(self.w.data['occurrences'][oid]['approvals']), 3)
        self.assertEqual(self.store.children[0].lifetime_earned, 0)

    async def test_undo_spent_award_allows_negative_preserves_rewards(self):
        approved = await self.approved_chore()
        await self.act('adjust_points', child_id='x', amount=-63, reason='Test balance')
        request = await self.store.buy_shop_item('x', 'reward')
        await self.act('review_reward', id=request['id'], revision=request['revision'], decision='approve')
        rewards = deepcopy((self.store.items, self.store.purchases))
        await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'])
        self.assertEqual([c.points for c in self.store.children], [-3, 25])
        self.assertEqual((self.store.items, self.store.purchases), rewards)

    async def legacy_approved_chore(self):
        approved = await self.approved_chore()
        oid = approved['id']
        occurrence = self.w.data['occurrences'][oid]
        key = 'chore:' + oid
        # v0.1.14 wrote these fields only, with separate now() calls for the timestamps.
        self.w.data['ledger'][key] = dict(child_id='x', points=3, kind='chore', before=70, after=73,
            actor='ha-admin', at='2026-11-23T08:00:00.123450+00:00')
        for name in ('approval_cycle', 'approval_ledger_key', 'approvals', 'recurrence_advanced',
                     'approved_parent_id', 'approved_parent_name'):
            occurrence.pop(name, None)
        occurrence.update(approved_at='2026-11-23T08:00:00.123980+00:00', points=99)
        self.now = self.now.replace(day=24)
        return deepcopy(occurrence)

    async def test_v0114_last_night_undo_exact_ledger_amount_and_reapprove(self):
        approved = await self.legacy_approved_chore()
        oid = approved['id']
        original = deepcopy(self.w.data['ledger']['chore:' + oid])
        child = self.store.children[0]
        counters = (child.lifetime_earned, child.monthly_earned, child.weekly_earned)
        rewards = deepcopy((self.store.items, self.store.purchases))
        payload = dict(request_id='legacy-undo', id=oid, revision=approved['revision'], parent_id='mom')
        result = await self.w.execute('undo_chore_approval', payload)
        self.assertEqual(child.points, 70)
        self.assertEqual((child.lifetime_earned, child.monthly_earned, child.weekly_earned), counters)
        self.assertEqual((result['completed_by'], result['submitted_at']), ('x', approved['submitted_at']))
        self.assertEqual(result['undos'][0]['counter_policy'], 'legacy_balance_only')
        self.assertEqual(result['undos'][0]['earned_effects'], {})
        self.assertEqual((result['undos'][0]['points'], result['undos'][0]['before'], result['undos'][0]['after']), (-3, 73, 70))
        self.assertEqual(result['approvals'][0]['approved_at'], approved['approved_at'])
        self.assertEqual(result['approvals'][0]['approved_by'], 'ha-admin')
        self.assertEqual(self.w.data['ledger']['chore:' + oid], original)
        self.w.data = deepcopy(self.w.data)
        self.assertEqual(await self.w.execute('undo_chore_approval', payload), result)
        with self.assertRaises(ValueError):
            await self.act('undo_chore_approval', id=oid, revision=result['revision'])
        reapproved = await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual(reapproved['approval_ledger_key'], f'chore:{oid}:approval:2')
        self.assertEqual(self.store.children[0].points, 169)
        await self.act('undo_chore_approval', id=oid, revision=reapproved['revision'])
        self.assertEqual(self.store.children[0].points, 70)
        self.assertEqual(self.store.children[0].lifetime_earned, counters[0])
        self.assertEqual((self.store.items, self.store.purchases), rewards)

    async def test_v0114_bad_ledger_or_timestamps_refused_without_changes(self):
        approved = await self.legacy_approved_chore()
        key = 'chore:' + approved['id']
        original = deepcopy(self.w.data['ledger'][key])
        for change in (None, {'kind': 'routine_bonus'}, {'child_id': 'd'}, {'points': True},
                       {'points': 99}, {'before': '70'}, {'after': 80}, {'actor': 'other'},
                       {'at': '2026-11-23T07:59:00+00:00'}, {'at': '2026-11-23T08:01:00+00:00'},
                       {'at': '2026-11-23T08:00:00'}, {'at': 'bad'}, {'earned_effects': {}}):
            with self.subTest(change=change):
                if change is None:
                    self.w.data['ledger'].pop(key, None)
                else:
                    self.w.data['ledger'][key] = {**original, **change}
                before = deepcopy((self.w.data, self.store.children))
                with self.assertRaisesRegex(ValueError, 'proof_required'):
                    await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'])
                self.assertEqual((self.w.data, self.store.children), before)

    async def test_v0114_undo_save_failure_and_concurrent_retry(self):
        approved = await self.legacy_approved_chore()
        payload = dict(request_id='legacy-undo', id=approved['id'], revision=approved['revision'], parent_id='dad')
        before = deepcopy((self.w.data, self.store.children))
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.w.execute('undo_chore_approval', payload)
        self.assertEqual((self.w.data, self.store.children), before)
        async def slow_save():
            await asyncio.sleep(0.001)
        self.store.async_save.side_effect = slow_save
        result = await asyncio.gather(*(self.w.execute('undo_chore_approval', payload) for _ in range(2)))
        self.assertEqual(result[0], result[1])
        self.assertEqual(self.store.children[0].points, 70)

    async def test_undo_retries_concurrency_and_duplicate_guard(self):
        approved = await self.approved_chore()
        payload = dict(request_id='undo', id=approved['id'], revision=approved['revision'], parent_id='dad')
        async def slow_save():
            await asyncio.sleep(0.001)
        self.store.async_save.side_effect = slow_save
        results = await asyncio.gather(*(self.w.execute('undo_chore_approval', payload) for _ in range(2)))
        self.assertEqual(results[0], results[1])
        self.w.data = deepcopy(self.w.data)
        self.assertEqual(await self.w.execute('undo_chore_approval', payload), results[0])
        for revision in (approved['revision'], results[0]['revision']):
            with self.assertRaises(ValueError):
                await self.act('undo_chore_approval', id=approved['id'], revision=revision)
        self.assertEqual(self.store.children[0].points, 70)
        results = await asyncio.gather(*(self.act('review_chore', id=approved['id'], decision='approve')
                                         for _ in range(2)), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)
        self.assertEqual(self.store.children[0].points, 73)
        # A retry of the old undo cannot reverse the new approval cycle.
        await self.w.execute('undo_chore_approval', payload)
        self.assertEqual(self.store.children[0].points, 73)

    async def test_distinct_concurrent_undos_only_one_wins(self):
        approved = await self.approved_chore()
        results = await asyncio.gather(*(self.act('undo_chore_approval', id=approved['id'],
            revision=approved['revision']) for _ in range(2)), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1)
        self.assertEqual(self.store.children[0].points, 70)

    async def test_undo_missing_or_untrustworthy_ledger_refused_atomically(self):
        approved = await self.approved_chore()
        key = approved['approval_ledger_key']
        original = deepcopy(self.w.data['ledger'][key])
        for change in (None, {'points': 99}, {'child_id': 'd'}, {'kind': 'parent_adjustment'},
                       {'at': 'old'}, {'actor': 'other'}, {'earned_effects': {}},
                       {'occurrence_id': 'other'}, {'approval_cycle': 99}):
            with self.subTest(change=change):
                if change is None:
                    self.w.data['ledger'].pop(key, None)
                else:
                    self.w.data['ledger'][key] = {**original, **change}
                before = deepcopy(self.w.data)
                with self.assertRaisesRegex(ValueError, 'proof_required'):
                    await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'])
                self.assertEqual(self.w.data, before)
                self.assertEqual(self.store.children[0].points, 73)

    async def test_failed_undo_and_reapproval_save_roll_back_all_state(self):
        approved = await self.approved_chore()
        payload = dict(request_id='undo-save', id=approved['id'], revision=approved['revision'], parent_id='dad')
        before = deepcopy((self.w.data, self.store.children))
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.w.execute('undo_chore_approval', payload)
        self.assertEqual((self.w.data, self.store.children), before)
        self.store.async_save.side_effect = None
        await self.w.execute('undo_chore_approval', payload)
        before = deepcopy((self.w.data, self.store.children))
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.act('review_chore', id=approved['id'], decision='approve')
        self.assertEqual((self.w.data, self.store.children), before)

    async def test_undo_does_not_reset_new_period_counters(self):
        approved = await self.approved_chore()
        child = self.store.children[0]
        child.last_earned_month, child.last_earned_week = '2099-01', '2099-W01'
        child.monthly_earned, child.weekly_earned = 40, 20
        await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'])
        self.assertEqual((child.lifetime_earned, child.monthly_earned, child.weekly_earned), (0, 40, 20))

    async def test_undo_concurrent_purchase_preserves_both_transactions(self):
        approved = await self.approved_chore()
        async def slow_save():
            await asyncio.sleep(0.001)
        self.store.async_save.side_effect = slow_save
        request = await self.store.buy_shop_item('x', 'reward')
        await asyncio.gather(self.act('undo_chore_approval', id=approved['id'], revision=approved['revision']),
                             self.act('review_reward', id=request['id'], revision=request['revision'], decision='approve'))
        self.assertEqual(self.store.children[0].points, 60)
        self.assertEqual(len(self.store.purchases), 2)

    async def test_failed_midnight_approval_restores_new_occurrence_and_cursor(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(day=24, hour=0)
        before = deepcopy((self.w.data, self.store.children))
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual((self.w.data, self.store.children), before)
        self.store.async_save.side_effect = None
        await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual(len(self.w.data['occurrences']), 2)

    async def test_friday_approval_on_saturday_waits_for_monday(self):
        await self.activate()
        self.now = self.now.replace(day=27)
        await self.chore(schedule={**self.schedule(), 'unit': 'weeks', 'weekdays': [0, 4]})
        oid = self.occurrence()['id']
        self.now = self.now.replace(day=27)
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(day=28, hour=0)
        await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual(next(iter(self.w.data['definitions'].values()))['next_due'], '2026-11-30')
        self.assertEqual(len(self.w.data['occurrences']), 1)
        self.now = self.now.replace(day=30)
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)

    async def test_midnight_approval_preserves_today_and_later_occurrence(self):
        await self.activate()
        await self.chore()
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(day=24, hour=0, minute=1)
        approved = await self.act('review_chore', id=oid, decision='approve')
        later = next(o for o in self.w.data['occurrences'].values() if o['id'] != oid)
        self.assertEqual(later['due'][:10], '2026-11-24')
        await self.act('submit_chore', id=later['id'], child_id='x')
        await self.act('review_chore', id=later['id'], decision='approve')
        definition_before = deepcopy(self.w.data['definitions'])
        later_before = deepcopy(self.w.data['occurrences'][later['id']])
        await self.act('undo_chore_approval', id=oid, revision=approved['revision'])
        await self.act('review_chore', id=oid, decision='approve')
        await self.act('tick')
        self.assertEqual(self.w.data['definitions'], definition_before)
        self.assertEqual(self.w.data['occurrences'][later['id']], later_before)
        self.assertEqual(len(self.w.data['occurrences']), 2)

    async def test_weekend_backlog_advances_to_selected_today(self):
        await self.activate()
        await self.chore(schedule={**self.schedule(), 'unit': 'weeks', 'weekdays': [0, 4]})
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(day=30, hour=0)
        await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual([o['due'][:10] for o in self.w.data['occurrences'].values()],
                         ['2026-11-23', '2026-11-30'])

    async def test_completion_midnight_uses_submitted_day(self):
        await self.activate()
        await self.chore(schedule={**self.schedule(), 'basis': 'completion'})
        oid = self.occurrence()['id']
        self.now = self.now.replace(day=24)
        await self.act('submit_chore', id=oid, child_id='x')
        self.now = self.now.replace(day=25, hour=0)
        await self.act('review_chore', id=oid, decision='approve')
        self.assertEqual([o['due'][:10] for o in self.w.data['occurrences'].values()],
                         ['2026-11-23', '2026-11-25'])

    async def test_parent_metadata_is_canonical_and_required(self):
        approved = await self.approved_chore()
        self.assertEqual((approved['approved_parent_id'], approved['approved_parent_name']), ('dad', 'Dad'))
        for parent in (None, 'Dad', 'child', []):
            with self.assertRaisesRegex(ValueError, 'invalid_parent_id'):
                await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'], parent_id=parent)
        await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'])
        rejected = await self.act('review_chore', id=approved['id'], decision='reject', parent_id='mom', reviewed_parent_name='Fake')
        self.assertEqual(rejected['rejections'][0]['reviewed_parent_name'], 'Mom')
        await self.routine()
        run = self.routine_run()
        for step in ('a', 'b'):
            await self.act('check_step', run_id=run['id'], step_id=step)
        reviewed = await self.act('review_routine', run_id=run['id'], decision='approve', parent_id='mom')
        self.assertEqual(reviewed['reviewed_parent_name'], 'Mom')
        self.assertEqual(self.w.data['ledger']['bonus:' + run['id']]['reviewed_parent_id'], 'mom')

    async def test_weekday_selection_and_once_completion(self):
        from datetime import date
        schedule = self.w.schedule({**self.schedule(), 'unit': 'weeks', 'weekdays': [1, 3]})
        self.assertEqual(self.w.next_day(schedule), date(2026, 11, 24))
        self.assertEqual(self.w.next_day(schedule, date(2026, 11, 24)), date(2026, 11, 26))
        await self.activate()
        await self.chore(schedule={**self.schedule(), 'once': True})
        oid = self.occurrence()['id']
        await self.act('submit_chore', id=oid, child_id='x')
        await self.act('review_chore', id=oid, decision='approve')
        self.assertIsNone(next(iter(self.w.data['definitions'].values()))['next_due'])


if __name__ == '__main__':
    unittest.main()
