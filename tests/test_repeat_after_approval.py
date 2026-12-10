"""Same-day rescheduling and approval-driven repetition; synthetic data only."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from test_rollover import storage


class RepeatAfterApprovalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('a', 'A', points=20), storage.Child('b', 'B', points=30)]
        self.store.items = [storage.ShopItem('reward', 'Reward', 5)]
        self.store.purchases = [storage.Purchase('purchase', 'a', 'reward', 'Reward', 5)]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.now = datetime(2026, 12, 4, 7, tzinfo=timezone.utc)
        self.w.now = lambda: self.now
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        return await self.w.execute(action, dict(request_id='test:' + str(self.serial), **payload))

    def schedule(self, **values):
        return dict(dict(anchor='2026-12-04', due_time='18:00', repeat_after_approval=True), **values)

    async def chore(self, **values):
        return await self.act('save_chore', **dict(dict(title='Synthetic', points=2, assignees=['a'],
            schedule=self.schedule()), **values))

    async def edit(self, definition, **values):
        return await self.act('save_chore', **dict(self.w.data['definitions'][definition['id']], **values))

    def jobs(self, definition):
        return [o for o in self.w.data['occurrences'].values() if o['definition_id'] == definition['id']]

    def job(self, definition, index=-1):
        return self.jobs(definition)[index]

    async def submit(self, job, child=None):
        return await self.act('submit_chore', id=job['id'], child_id=child or job['assignee'] or 'a')

    async def review(self, job, **values):
        return await self.act('review_chore', **dict(dict(id=job['id'], decision='approve',
            parent_id='mom', actor_id='ha-admin'), **values))

    async def finish(self, job, child=None):
        await self.submit(job, child)
        return await self.review(job)

    def state(self):
        return deepcopy((self.w.data, self.w.protected(), self.store.tasks, self.store.categories))

    async def test_snapshot_server_clock_is_local_aware_current_and_not_persisted(self):
        self.now = datetime(2026, 12, 4, 23, 59, tzinfo=ZoneInfo('America/Chicago'))
        before = self.state()
        snapshot = self.w.snapshot()
        self.assertEqual(snapshot['server_time'], '2026-12-04T23:59:00-06:00')
        self.assertEqual(snapshot['timezone'], 'America/Chicago')
        self.assertEqual(self.state(), before)
        self.assertNotIn('server_time', self.w.data)
        self.assertNotIn('timezone', self.w.data)
        self.now += timedelta(minutes=2)
        self.assertEqual(self.w.snapshot()['server_time'], '2026-12-05T00:01:00-06:00')

    async def test_reschedule_once_includes_today_even_after_due_time(self):
        definition = await self.chore(schedule=self.schedule(anchor='2026-12-05', once=True,
                                                            repeat_after_approval=False))
        self.assertEqual(self.jobs(definition), [])
        self.now = self.now.replace(hour=20)
        result = await self.edit(definition, schedule=self.schedule(once=True, repeat_after_approval=False))
        self.assertEqual(result['next_due'], '2026-12-04')
        self.assertEqual(len(self.jobs(definition)), 1)
        self.assertEqual(self.job(definition)['due'], '2026-12-04T18:00:00+00:00')
        self.assertEqual(result['affected_occurrences'], [self.w.occurrence_snapshot(o) for o in self.jobs(definition)])

    async def test_reschedule_repeating_includes_today_but_preserves_outstanding_jobs(self):
        for pending in (False, True):
            with self.subTest(pending=pending):
                definition = await self.chore(schedule=self.schedule(repeat_after_approval=False))
                if pending:
                    await self.submit(self.job(definition))
                before = deepcopy(self.jobs(definition))
                protected = self.w.protected()
                changed = await self.edit(definition, schedule=self.schedule(due_time='19:00',
                                                                             repeat_after_approval=False))
                self.assertEqual(changed['next_due'], '2026-12-04')
                self.assertEqual(self.jobs(definition), before)
                self.assertEqual(self.w.protected(), protected)

    async def test_reschedule_approved_today_never_duplicates_ordinary_once_or_repeat(self):
        for once in (False, True):
            with self.subTest(once=once):
                definition = await self.chore(schedule=self.schedule(once=once, repeat_after_approval=False))
                await self.finish(self.job(definition))
                before = self.state()
                result = await self.edit(definition, schedule=self.schedule(once=once, due_time='19:00',
                                                                          repeat_after_approval=False))
                self.assertEqual(result['next_due'], None if once else '2026-12-05')
                self.assertEqual(self.jobs(definition), [o for o in before[0]['occurrences'].values()
                    if o['definition_id'] == definition['id']])
                self.assertEqual(self.w.protected(), before[1])
                self.assertEqual(self.w.data['ledger'], before[0]['ledger'])
                await self.act('tick')
                self.assertEqual(len(self.jobs(definition)), 1)

    async def test_reschedule_weekdays_and_month_end_preserve_original_anchor(self):
        for values, today in ((dict(unit='weeks', weekdays=[4]), '2026-12-04'),
                              (dict(unit='months'), '2026-12-31')):
            with self.subTest(values=values):
                self.now = datetime.fromisoformat(today + 'T07:00:00+00:00')
                definition = await self.chore(enabled=False, schedule=self.schedule(anchor='2026-01-31',
                    repeat_after_approval=False, **values))
                result = await self.edit(definition, enabled=True, schedule=self.schedule(anchor='2026-01-31',
                    repeat_after_approval=False, due_time='19:00', **values))
                self.assertEqual(result['schedule']['anchor'], '2026-01-31')
                self.assertEqual(self.job(definition)['due'][:10], today)

    async def test_pending_reject_reopens_without_award_or_next_job(self):
        definition = await self.chore()
        first = self.job(definition)
        await self.submit(first)
        before = self.state()
        self.now += timedelta(days=3)
        await asyncio.gather(*(self.act('tick') for _ in range(3)))
        self.assertEqual(self.state(), before)
        result = await self.review(first, decision='reject')
        self.assertEqual(result['status'], 'open')
        self.assertEqual(result['affected_occurrences'], [self.w.occurrence_snapshot(o) for o in self.jobs(definition)])
        self.assertEqual(len(self.jobs(definition)), 1)
        self.assertEqual(self.w.data['ledger'], {})
        self.assertEqual([c.points for c in self.store.children], [20, 30])

    async def test_overdue_daily_completion_waits_until_next_day_and_rejection_reuses_job(self):
        definition = await self.chore(schedule=self.schedule(anchor='2026-12-01', repeat_after_approval=False))
        first = self.job(definition)
        await self.submit(first)
        await self.review(first, decision='reject')
        for _ in range(3):
            await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 1)
        self.assertEqual(self.job(definition)['id'], first['id'])
        await self.finish(self.job(definition))
        self.assertEqual(len(self.jobs(definition)), 1)
        self.assertEqual(self.w.data['definitions'][definition['id']]['next_due'], '2026-12-05')
        await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 1)
        self.now += timedelta(days=1)
        await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 2)
        self.assertEqual(self.job(definition)['due'][:10], '2026-12-05')

    async def test_early_availability_cannot_reopen_an_ordinary_daily_chore_on_completion_day(self):
        definition = await self.chore(schedule=self.schedule(repeat_after_approval=False, lead_days=2))
        await self.finish(self.job(definition))
        await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 1)
        self.now += timedelta(days=1)
        await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 2)

    async def test_named_approval_opens_next_same_day_and_awards_once_on_concurrent_retry(self):
        definition = await self.chore()
        first = self.job(definition)
        await self.submit(first)
        payload = dict(request_id='approve', id=first['id'], decision='approve', parent_id='mom', actor_id='ha-admin')
        results = await asyncio.gather(*(self.w.execute('review_chore', payload) for _ in range(3)))
        self.assertEqual(results, [results[0]] * 3)
        result = results[0]
        self.assertEqual((result['approved_parent_id'], result['approved_parent_name']), ('mom', 'Mom'))
        self.assertEqual(result['approved_by'], 'ha-admin')
        self.assertEqual(len(self.jobs(definition)), 2)
        second = self.job(definition)
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(result['repeat_successor_id'], second['id'])
        self.assertEqual((second['status'], second['due'][:10]), ('open', '2026-12-04'))
        self.assertEqual(result['affected_occurrences'], [self.w.occurrence_snapshot(second)])
        self.assertEqual([c.points for c in self.store.children], [22, 30])
        self.assertEqual(len(self.w.data['ledger']), 1)
        with self.assertRaisesRegex(ValueError, 'invalid_review'):
            await self.review(first)
        await self.finish(self.w.data['occurrences'][second['id']])
        self.assertEqual(len(self.jobs(definition)), 3)
        self.assertEqual([c.points for c in self.store.children], [24, 30])

    async def test_first_window_then_approval_ignores_intervals_and_weekdays(self):
        definition = await self.chore(schedule=self.schedule(anchor='2026-12-07', unit='weeks', weekdays=[0]))
        self.assertEqual(self.jobs(definition), [])
        self.now += timedelta(days=3)
        await self.act('tick')
        await self.submit(self.job(definition))
        self.now += timedelta(days=1)
        result = await self.review(self.job(definition))
        self.assertEqual(result['affected_occurrences'][0]['due'][:10], '2026-12-08')
        self.assertEqual(self.job(definition)['opens_at'][:10], '2026-12-08')

    async def test_independent_assignees_stay_personal_and_keep_stable_stream(self):
        definition = await self.chore(assignees=['a', 'b'])
        a, b = self.jobs(definition)
        await self.submit(b)
        sibling = deepcopy(b)
        self.now = self.now.replace(hour=20)
        with self.assertRaisesRegex(ValueError, 'reserved'):
            await self.finish(a, 'b')
        await self.finish(a, 'a')
        self.assertEqual(self.w.data['occurrences'][b['id']], sibling)
        second = self.job(definition)
        self.assertEqual((second['assignee'], second['assignment_key']), ('a', 'child:a'))
        self.assertEqual(len([o for o in self.jobs(definition) if o['assignment_key'] == 'child:b']), 1)
        self.assertEqual([c.points for c in self.store.children], [22, 30])
        await self.review(b)
        self.assertEqual(len(self.jobs(definition)), 4)

    async def test_anyone_stream_and_occurrence_rotation_advance_once_per_new_job(self):
        for rotation in (None, dict(mode='occurrence', people=['a', 'b'], anchor='2026-12-04', first_index=0)):
            with self.subTest(rotation=rotation):
                definition = await self.chore(assignees=[], rotation=rotation)
                for index in range(3):
                    job = self.job(definition)
                    self.assertEqual(job['assignee'], ('a', 'b', 'a')[index] if rotation else None)
                    await self.finish(job)
                    await asyncio.gather(*(self.act('tick') for _ in range(3)))
                    self.assertEqual(len(self.jobs(definition)), index + 2)
                if rotation:
                    self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 4)

    async def test_undo_with_pending_or_previously_attempted_successor_refuses_after_mode_edit(self):
        for attempted in ('pending', 'rejected', 'edited'):
            with self.subTest(attempted=attempted):
                definition = await self.chore()
                approved = await self.finish(self.job(definition))
                successor = self.job(definition)
                if attempted == 'edited':
                    await self.act('edit_occurrence', id=successor['id'], revision=successor['revision'], assignee='b')
                else:
                    await self.submit(successor)
                    if attempted == 'rejected':
                        await self.review(successor, decision='reject')
                await self.edit(definition, schedule=self.schedule(repeat_after_approval=False))
                before = self.state()
                with self.assertRaisesRegex(ValueError, 'undo_newer_occurrence_outstanding'):
                    await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'], parent_id='dad')
                self.assertEqual(self.state(), before)

    async def test_undo_cancels_untouched_rotation_successor_and_reapprove_reuses_turn(self):
        definition = await self.chore(assignees=[], rotation=dict(mode='occurrence', people=['a', 'b'],
                                                                anchor='2026-12-04', first_index=0))
        first = self.job(definition)
        approved = await self.finish(first)
        successor_id = self.job(definition)['id']
        for cycle in range(2):
            undone = await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'], parent_id='dad')
            self.assertEqual(undone['status'], 'awaiting_approval')
            self.assertEqual({o['status'] for o in undone['affected_occurrences']}, {'awaiting_approval', 'cancelled'})
            self.assertEqual(self.job(definition)['status'], 'cancelled')
            self.assertEqual([c.points for c in self.store.children], [20, 30])
            await self.act('tick')
            self.assertEqual(len(self.jobs(definition)), 2)
            approved = await self.review(self.w.data['occurrences'][first['id']])
            successor = self.job(definition)
            self.assertEqual((successor['id'], successor['assignee'], successor['status']), (successor_id, 'b', 'open'))
            self.assertEqual(len(successor['repeat_undo_cancellations']), cycle + 1)
            self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 2)
            self.assertEqual([c.points for c in self.store.children], [22, 30])

    async def test_opt_in_existing_job_retains_chain_undo_guard_after_opt_out(self):
        definition = await self.chore(schedule=self.schedule(repeat_after_approval=False))
        first = self.job(definition)
        await self.edit(definition, schedule=self.schedule())
        approved = await self.finish(first)
        self.assertTrue(approved['repeat_after_approval'])
        await self.edit(definition, schedule=self.schedule(repeat_after_approval=False))
        undone = await self.act('undo_chore_approval', id=first['id'], revision=approved['revision'], parent_id='dad')
        self.assertEqual(undone['status'], 'awaiting_approval')
        self.assertEqual(self.job(definition)['status'], 'cancelled')
        await self.review(self.w.data['occurrences'][first['id']])
        self.assertEqual(self.job(definition)['status'], 'open')
        self.assertEqual(len(self.jobs(definition)), 2)

    async def test_undo_cancellation_failed_save_retry_and_reapprove_failed_save_restore_state(self):
        definition = await self.chore(assignees=['a', 'b'])
        first, sibling = self.jobs(definition)
        approved = await self.finish(first)
        sibling_before = deepcopy(self.w.data['occurrences'][sibling['id']])
        before = self.state()
        self.store.async_save.side_effect = OSError('disk')
        payload = dict(request_id='undo-save', id=first['id'], revision=approved['revision'], parent_id='dad')
        with self.assertRaises(OSError):
            await self.w.execute('undo_chore_approval', payload)
        self.assertEqual(self.state(), before)
        self.store.async_save.side_effect = None
        undone = await self.w.execute('undo_chore_approval', payload)
        self.assertEqual(await self.w.execute('undo_chore_approval', payload), undone)
        self.assertEqual(self.w.data['occurrences'][sibling['id']], sibling_before)
        self.assertEqual(len(self.jobs(definition)), 3)
        self.assertEqual([c.points for c in self.store.children], [20, 30])
        before = self.state()
        self.store.async_save.side_effect = OSError('disk')
        with self.assertRaises(OSError):
            await self.review(self.w.data['occurrences'][first['id']])
        self.assertEqual(self.state(), before)
        for record in [*self.w.data['definitions'].values(), *self.w.data['occurrences'].values()]:
            self.assertNotIn('affected_occurrences', record)

    async def test_undo_with_approved_successor_and_no_open_jobs_refuses_without_reversing_points(self):
        definition = await self.chore()
        first = self.job(definition)
        approved = await self.finish(first)
        second = self.job(definition)
        await self.edit(definition, enabled=False)
        await self.finish(second)
        self.assertEqual([o['status'] for o in self.jobs(definition)], ['approved', 'approved'])
        before = self.state()
        with self.assertRaisesRegex(ValueError, 'undo_newer_occurrence_outstanding'):
            await self.act('undo_chore_approval', id=first['id'], revision=approved['revision'], parent_id='dad')
        self.assertEqual(self.state(), before)
        # The latest approval, with no successor of its own, can still be undone.
        latest = self.w.data['occurrences'][second['id']]
        await self.act('undo_chore_approval', id=latest['id'], revision=latest['revision'], parent_id='dad')
        self.assertEqual([c.points for c in self.store.children], [22, 30])
        self.assertEqual(len(self.jobs(definition)), 2)

    async def test_successor_link_is_retained_when_paused_approval_opens_on_reenable(self):
        definition = await self.chore()
        first = self.job(definition)
        await self.edit(definition, enabled=False)
        await self.finish(first)
        self.assertNotIn('repeat_successor_id', self.w.data['occurrences'][first['id']])
        await self.edit(definition, enabled=True)
        self.assertEqual(self.w.data['occurrences'][first['id']]['repeat_successor_id'], self.job(definition)['id'])

    async def test_undo_reapprove_without_successor_keeps_sibling_and_cursor_safe(self):
        definition = await self.chore(assignees=['a', 'b'])
        first, sibling = self.jobs(definition)
        await self.submit(first)
        await self.edit(definition, enabled=False)
        approved = await self.review(first)
        cursors = deepcopy(self.w.data['definitions'][definition['id']]['assignment_cursors'])
        await self.act('undo_chore_approval', id=first['id'], revision=approved['revision'], parent_id='dad')
        self.assertEqual([c.points for c in self.store.children], [20, 30])
        await self.review(self.w.data['occurrences'][first['id']])
        self.assertEqual([c.points for c in self.store.children], [22, 30])
        self.assertEqual(self.w.data['definitions'][definition['id']]['assignment_cursors'], cursors)
        self.assertEqual(len(self.jobs(definition)), 2)
        self.assertEqual(self.job(definition), sibling)
        await self.edit(definition, enabled=True)
        self.assertEqual(len(self.jobs(definition)), 3)
        self.assertEqual(len(self.w.data['ledger']), 3)

    async def test_failed_approval_save_rolls_back_next_job_rotation_points_and_receipt(self):
        definition = await self.chore(assignees=[], rotation=dict(mode='occurrence', people=['a', 'b'],
                                                                anchor='2026-12-04', first_index=0))
        first = self.job(definition)
        await self.submit(first)
        before = self.state()
        self.store.async_save.side_effect = OSError('disk')
        payload = dict(request_id='approval-save', id=first['id'], decision='approve', parent_id='dad')
        with self.assertRaises(OSError):
            await self.w.execute('review_chore', payload)
        self.assertEqual(self.state(), before)
        self.store.async_save.side_effect = None
        result = await self.w.execute('review_chore', payload)
        self.assertEqual(len(result['affected_occurrences']), 1)
        self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 2)
        self.assertEqual([c.points for c in self.store.children], [22, 30])

    async def test_schedule_boolean_and_existing_unit_rules_validate_atomically(self):
        for values in ({'repeat_after_approval': 1}, {'repeat_after_approval': 'true'},
                       {'repeat_after_approval': None}, {'once': True}, {'unit': 'hours'},
                       {'every': 0}, {'unit': 'days', 'weekdays': [4]}):
            with self.subTest(values=values):
                before = self.state()
                with self.assertRaises(ValueError):
                    await self.chore(schedule=self.schedule(**values))
                self.assertEqual(self.state(), before)
        with self.assertRaisesRegex(ValueError, 'repeat_after_approval_excludes_manual'):
            await self.chore(manual=True)
        definition = await self.chore(schedule=self.schedule(repeat_after_approval=False))
        self.assertNotIn('repeat_after_approval', definition['schedule'])
        await self.finish(self.job(definition))
        self.assertEqual(len(self.jobs(definition)), 1)

    async def test_responses_are_detached_scoped_and_not_persisted_on_records(self):
        unrelated = await self.chore(title='Unrelated')
        definition = await self.chore(assignees=['a', 'b'])
        first, second = self.jobs(definition)
        await self.submit(second)
        protected = self.w.protected()
        result = await self.edit(definition, affected_occurrences=[dict(id='forged', title='Forged')])
        self.assertEqual({o['id'] for o in result['affected_occurrences']}, {first['id'], second['id']})
        self.assertNotIn(self.job(unrelated)['id'], {o['id'] for o in result['affected_occurrences']})
        self.assertEqual(self.w.protected(), protected)
        self.assertEqual(result['affected_occurrences'], [self.w.occurrence_snapshot(o) for o in self.jobs(definition)])
        response = await self.finish(first)
        self.assertEqual({o['status'] for o in response['affected_occurrences']}, {'open', 'awaiting_approval'})
        for record in [*self.w.data['definitions'].values(), *self.w.data['occurrences'].values()]:
            self.assertNotIn('affected_occurrences', record)
        for private in ('ledger', 'requests', 'activation', 'purchases', 'children', 'catalog_imports'):
            self.assertNotIn('"' + private + '"', json.dumps(response))
        before = self.state()
        result['affected_occurrences'][0]['title'] = 'Mutated response'
        response['affected_occurrences'].clear()
        self.assertEqual(self.state(), before)

    async def test_daily_and_weekly_rotation_use_today_while_occurrence_counter_stays_untouched(self):
        for mode in ('daily', 'weekly'):
            with self.subTest(mode=mode):
                definition = await self.chore(assignees=[], rotation=dict(mode=mode, people=['a', 'b'],
                    anchor='2026-12-04', first_index=0))
                await self.finish(self.job(definition))
                self.assertEqual([o['assignee'] for o in self.jobs(definition)], ['a', 'a'])
                await self.submit(self.job(definition))
                self.now += timedelta(days=1 if mode == 'daily' else 7)
                await self.review(self.job(definition))
                self.assertEqual(self.job(definition)['assignee'], 'b')
                self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 0)
                self.now = datetime(2026, 12, 4, 7, tzinfo=timezone.utc)

    async def test_actual_save_reload_and_receipt_retry_do_not_duplicate_response_records(self):
        class MemoryStore:
            async def async_save(self, data):
                self.data = deepcopy(data)

            async def async_load(self):
                return deepcopy(self.data)

        self.store._store = MemoryStore()
        self.store.async_save = storage.KidsChoresStore.async_save.__get__(self.store)
        definition = await self.chore()
        first = self.job(definition)
        await self.submit(first)
        payload = dict(request_id='persist-approval', id=first['id'], decision='approve', parent_id='mom')
        result = await self.w.execute('review_chore', payload)
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        await fresh.async_load()
        fresh.workflow.now = lambda: self.now
        self.assertEqual(await fresh.workflow.execute('review_chore', payload), result)
        await fresh.workflow.execute('tick', dict(request_id='restart-tick'))
        self.assertEqual(len(fresh.workflow.data['occurrences']), 2)
        self.assertEqual([c.points for c in fresh.children], [22, 30])
        snapshot = fresh.workflow.snapshot()
        self.assertTrue(snapshot['capabilities']['repeat_after_approval'])
        self.assertTrue(snapshot['capabilities']['affected_occurrences'])
        self.assertNotIn('requests', snapshot)
        for record in [*snapshot['definitions'].values(), *snapshot['occurrences'].values()]:
            self.assertNotIn('affected_occurrences', record)
        undo_payload = dict(request_id='persist-undo', id=first['id'], revision=result['revision'], parent_id='dad')
        undone = await fresh.workflow.execute('undo_chore_approval', undo_payload)
        self.assertEqual({o['status'] for o in undone['affected_occurrences']}, {'awaiting_approval', 'cancelled'})
        reloaded = storage.KidsChoresStore(None)
        reloaded._store = fresh._store
        await reloaded.async_load()
        reloaded.workflow.now = lambda: self.now
        self.assertEqual(await reloaded.workflow.execute('undo_chore_approval', undo_payload), undone)
        reapproved = await reloaded.workflow.execute('review_chore', dict(request_id='persist-reapprove',
            id=first['id'], decision='approve', parent_id='mom'))
        self.assertEqual(reapproved['affected_occurrences'][0]['id'], result['repeat_successor_id'])
        self.assertEqual(reapproved['affected_occurrences'][0]['status'], 'open')
        self.assertEqual(len(reloaded.workflow.data['occurrences']), 2)
        self.assertEqual([c.points for c in reloaded.children], [22, 30])
        for record in [*reloaded.workflow.data['definitions'].values(), *reloaded.workflow.data['occurrences'].values()]:
            self.assertNotIn('affected_occurrences', record)

    async def test_failed_schedule_edit_save_restores_jobs_and_response_receipt(self):
        definition = await self.chore(enabled=False, schedule=self.schedule(anchor='2026-12-05',
            once=True, repeat_after_approval=False))
        before = self.state()
        self.store.async_save.side_effect = OSError('disk')
        with self.assertRaises(OSError):
            await self.edit(definition, enabled=True, schedule=self.schedule(once=True, repeat_after_approval=False))
        self.assertEqual(self.state(), before)

    async def test_deleted_or_paused_approval_does_not_create_successor(self):
        for deleted in (False, True):
            with self.subTest(deleted=deleted):
                definition = await self.chore()
                first = self.job(definition)
                await self.submit(first)
                if deleted:
                    await self.act('delete_chore', id=definition['id'], revision=definition['revision'], parent_id='dad')
                else:
                    await self.edit(definition, enabled=False)
                result = await self.review(first)
                self.assertEqual(result['affected_occurrences'], [])
                self.assertEqual(len(self.jobs(definition)), 1)
