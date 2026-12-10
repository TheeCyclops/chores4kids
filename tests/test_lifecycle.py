"""Calendar lifecycle boundaries, using only synthetic in-memory storage."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from test_rollover import storage, dt


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('a', 'A', points=20), storage.Child('b', 'B', points=30)]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
        self.w.now = lambda: self.now
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        return await self.w.execute(action, dict(request_id='life:' + str(self.serial), **payload))

    async def chore(self, **values):
        return await self.act('save_chore', **dict(dict(title='Synthetic', points=2, assignees=['a'],
            schedule=dict(anchor=self.now.date().isoformat(), due_time='08:00')), **values))

    def jobs(self, definition):
        return [o for o in self.w.data['occurrences'].values() if o['definition_id'] == definition['id']]

    def current(self, definition):
        return next(o for o in self.jobs(definition) if o['status'] == 'open')

    async def submit(self, job, child='a'):
        return await self.act('submit_chore', id=job['id'], child_id=child)

    async def review(self, job, decision='approve'):
        return await self.act('review_chore', id=job['id'], decision=decision, parent_id='dad')

    def snap(self, job):
        return self.w.snapshot()['occurrences'][job['id']]

    async def test_daily_midnight_expires_open_and_blocked_without_awards(self):
        definition = await self.chore(assignees=['a', 'b'])
        old = self.jobs(definition)
        old[1]['status'] = 'blocked'
        self.now = self.now.replace(hour=23, minute=59, second=59, microsecond=999999)
        await self.act('tick')
        self.assertEqual([j['status'] for j in old], ['open', 'blocked'])
        before = deepcopy(self.w.data)
        self.now += timedelta(microseconds=1)
        snapshot = self.w.snapshot()
        self.assertEqual(self.w.data, before)
        self.assertEqual({snapshot['occurrences'][j['id']]['status'] for j in old}, {'expired'})
        self.assertFalse(snapshot['eligible'])
        with self.assertRaisesRegex(ValueError, 'not_open'):
            await self.submit(old[0])
        with self.assertRaisesRegex(ValueError, 'not_open'):
            await self.act('edit_occurrence', id=old[0]['id'], revision=old[0]['revision'], assignee='b')
        await asyncio.gather(*(self.act('tick') for _ in range(3)))
        self.assertEqual(len(self.jobs(definition)), 4)
        self.assertEqual(len(self.w.snapshot()['eligible']), 2)
        self.assertEqual([self.w.data['occurrences'][j['id']]['status'] for j in old], ['expired', 'expired'])
        self.assertFalse(self.w.data['ledger'])

    async def test_calendar_intervals_expire_exactly_at_next_opening(self):
        schedules = [dict(unit='days', every=3, expected='2026-11-26'),
                     dict(unit='weeks', every=1, lead_days=2, expected='2026-11-28'),
                     dict(unit='weeks', every=1, weekdays=[0, 4], expected='2026-11-27'),
                     dict(unit='months', every=1, expected='2026-12-23'),
                     dict(unit='months', every=3, expected='2027-02-23')]
        for raw in schedules:
            self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
            expected = raw.pop('expected')
            definition = await self.chore(schedule=dict(anchor='2026-11-23', due_time='08:00', **raw))
            job = self.current(definition)
            end = datetime.fromisoformat(self.snap(job)['occurrence_window_end'])
            self.assertEqual(end.date().isoformat(), expected)
            self.now = end - timedelta(microseconds=1)
            await self.act('tick')
            self.assertEqual(job['status'], 'open')
            self.now = end
            await self.act('tick')
            self.assertEqual(job['status'], 'expired')
            self.assertEqual(len([o for o in self.jobs(definition) if o['status'] == 'open']), 1)

    async def test_local_midnight_and_dst_windows(self):
        zone = ZoneInfo('America/Chicago')
        with patch.object(dt, 'DEFAULT_TIME_ZONE', zone, create=True):
            for month, day, hours in ((3, 8, 23), (11, 1, 25)):
                self.now = datetime(2026, month, day, 0, tzinfo=zone)
                definition = await self.chore()
                job = self.current(definition)
                snap = self.snap(job)
                start = datetime.fromisoformat(snap['occurrence_window_start'])
                end = datetime.fromisoformat(snap['occurrence_window_end'])
                self.assertEqual((end - start).total_seconds(), hours * 3600)
                self.now = (end.astimezone(timezone.utc) - timedelta(microseconds=1)).astimezone(zone)
                self.assertFalse(self.snap(job)['expired'])
                self.now = end.astimezone(zone)
                await self.act('tick')
                self.assertEqual(job['status'], 'expired')
            self.now = datetime(2026, 3, 8, 0, tzinfo=zone)
            spring = await self.chore(schedule=dict(anchor='2026-03-08', due_time='02:30'))
            self.assertEqual(self.current(spring)['due'][11:16], '03:30')

    async def test_takeover_strict_grace_boundary_and_snapshot(self):
        definition = await self.chore(assignees=[], rotation=dict(mode='daily', people=['a', 'b'], anchor='2026-11-23'))
        job = self.current(definition)
        for hour, minute, second in ((8, 0, 0), (8, 14, 59), (8, 15, 0)):
            self.now = self.now.replace(hour=hour, minute=minute, second=second)
            self.assertFalse(self.snap(job)['available_to_anyone'])
            with self.assertRaisesRegex(ValueError, 'reserved'):
                await self.submit(job, 'b')
        self.now += timedelta(microseconds=1)
        self.assertTrue(self.snap(job)['takeover_available'])
        self.assertTrue(self.snap(job)['available_to_anyone'])
        self.assertFalse(self.snap(job)['personal_assignment'])
        await self.submit(job, 'b')
        self.assertTrue(self.snap(job)['is_takeover'])
        self.assertEqual(self.store.children[1].points, 30)
        await self.review(job)
        self.assertEqual(self.store.children[1].points, 32)

    async def test_personal_single_multi_and_legacy_never_takeover(self):
        definitions = [await self.chore(), await self.chore(assignees=['a', 'b'])]
        legacy = await self.chore()
        definition = self.w.data['definitions'][legacy['id']]
        definition.pop('assignees')
        definition.pop('assignment_cursors')
        job = self.current(legacy)
        job.pop('personal')
        job.pop('assignment_key')
        definitions.append(legacy)
        self.now = self.now.replace(hour=23)
        for definition in definitions:
            for job in self.jobs(definition):
                self.assertTrue(self.snap(job)['personal_assignment'])
                self.assertFalse(self.snap(job)['available_to_anyone'])
                with self.assertRaisesRegex(ValueError, 'reserved'):
                    await self.submit(job, 'b' if job['assignee'] == 'a' else 'a')

    async def test_unassigned_shared_is_available_before_due(self):
        definition = await self.chore(assignees=[])
        job = self.current(definition)
        self.assertTrue(self.snap(job)['available_to_anyone'])
        self.assertFalse(self.snap(job)['takeover_available'])
        await self.submit(job, 'b')

    async def test_pending_rollover_reject_retains_review_and_never_reopens(self):
        definition = await self.chore()
        old = self.current(definition)
        await self.submit(old)
        self.now = self.now.replace(day=24, hour=0)
        await self.act('tick')
        current = deepcopy(self.current(definition))
        result = await self.review(old, 'reject')
        self.assertEqual(old['status'], 'expired')
        self.assertEqual(old['rejections'][0]['completed_by'], 'a')
        self.assertIsNotNone(old['rejections'][0]['submitted_at'])
        self.assertEqual(self.current(definition), current)
        self.assertIn(old['id'], [o['id'] for o in result['affected_occurrences']])
        with self.assertRaisesRegex(ValueError, 'not_open'):
            await self.submit(old)

    async def test_old_pending_approve_undo_reapprove_retry_preserves_newer_jobs(self):
        for newer_status in ('open', 'awaiting_approval', 'approved'):
            self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
            definition = await self.chore()
            old = self.current(definition)
            await self.submit(old)
            self.now = self.now.replace(day=24, hour=0)
            await self.act('tick')
            newer = self.current(definition)
            if newer_status != 'open':
                await self.submit(newer)
            if newer_status == 'approved':
                await self.review(newer)
            before = deepcopy((newer, self.w.data['definitions'][definition['id']]))
            approval = dict(request_id='old-approve-' + old['id'], id=old['id'], decision='approve')
            approved = await self.w.execute('review_chore', approval)
            await self.w.execute('review_chore', approval)
            undo = dict(request_id='old-undo-' + old['id'], id=old['id'], revision=approved['revision'], parent_id='mom')
            await self.w.execute('undo_chore_approval', undo)
            await self.w.execute('undo_chore_approval', undo)
            await self.review(old)
            await self.w.execute('undo_chore_approval', undo)
            await self.act('tick')
            self.assertEqual((newer, self.w.data['definitions'][definition['id']]), before)
            self.assertEqual(len(self.jobs(definition)), 2)

    async def test_historical_undo_reject_cannot_reopen_beside_current(self):
        definition = await self.chore()
        old = self.current(definition)
        await self.submit(old)
        approved = await self.review(old)
        awards = deepcopy(self.w.data['ledger'])
        self.now = self.now.replace(day=24, hour=0)
        await self.act('tick')
        newer = deepcopy(self.current(definition))
        await self.act('undo_chore_approval', id=old['id'], revision=approved['revision'], parent_id='mom')
        await self.review(old, 'reject')
        self.assertEqual(old['status'], 'expired')
        self.assertEqual(self.current(definition), newer)
        for key, award in awards.items():
            self.assertEqual(self.w.data['ledger'][key], award)

    async def test_once_manual_and_repeat_jobs_do_not_expire(self):
        once = await self.chore(schedule=dict(anchor='2020-01-01', due_time='08:00', once=True))
        manual = await self.chore(manual=True)
        await self.act('activate_chore', id=manual['id'], revision=manual['revision'], parent_id='dad')
        repeat = await self.chore(schedule=dict(anchor='2026-11-23', due_time='08:00', repeat_after_approval=True))
        jobs = [self.current(d) for d in (once, manual, repeat)]
        self.now += timedelta(days=100)
        await self.act('tick')
        for job in jobs:
            self.assertEqual(job['status'], 'open')
            self.assertIsNone(self.snap(job)['occurrence_window_end'])

    async def test_manual_same_due_replacement_survives_historical_rejection(self):
        definition = await self.chore(manual=True)
        activation = dict(id=definition['id'], revision=definition['revision'], parent_id='dad')
        result = await self.act('activate_chore', **activation)
        old = self.w.data['occurrences'][result['id']]
        await self.submit(old)
        approved = await self.review(old)
        result = await self.act('activate_chore', **activation)
        newer = self.w.data['occurrences'][result['id']]
        before = deepcopy(newer)
        self.assertEqual(old['due'], newer['due'])
        await self.act('undo_chore_approval', id=old['id'], revision=approved['revision'], parent_id='mom')
        await self.review(old, 'reject')
        self.assertEqual(old['status'], 'expired')
        self.assertEqual(newer, before)
        self.assertEqual(len([o for o in self.jobs(definition) if o['status'] == 'open']), 1)

    async def test_legacy_pending_action_response_computes_timing_without_storage_mutation(self):
        definition = await self.chore()
        old = self.current(definition)
        await self.submit(old)
        for field in ('expires_at', 'personal', 'scheduled_due'):
            old.pop(field)
        before = deepcopy(self.w.data)
        response = self.w.with_affected_occurrences(old)
        self.assertEqual(response['expires_at'], '2026-11-24T00:00:00+00:00')
        self.assertEqual(response['occurrence_window_end'], response['expires_at'])
        self.assertEqual(response['due_window_start'], '2026-11-23T07:45:00+00:00')
        self.assertEqual(response['due_window_end'], '2026-11-23T08:15:00+00:00')
        self.assertTrue(response['personal_assignment'])
        self.assertEqual(response['affected_occurrences'][0]['expires_at'], response['expires_at'])
        self.assertEqual(self.w.data, before)

    async def test_daily_lead_pending_opens_only_at_each_due_day_midnight(self):
        definition = await self.chore(schedule=dict(anchor='2026-11-23', due_time='08:00', lead_days=10))
        old = self.current(definition)
        self.assertEqual(old['opens_at'], '2026-11-23T00:00:00+00:00')
        await self.submit(old)
        for _ in range(3):
            await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 1)
        self.now = self.now.replace(day=24, hour=0, minute=0)
        await self.act('tick')
        today = self.current(definition)
        self.assertEqual(today['opens_at'], '2026-11-24T00:00:00+00:00')
        await self.submit(today)
        self.now = self.now.replace(hour=23, minute=59, second=59, microsecond=999999)
        for _ in range(3):
            await self.act('tick')
        self.assertEqual(len(self.jobs(definition)), 2)
        self.assertFalse(self.w.snapshot()['eligible'])
        self.now += timedelta(microseconds=1)
        await self.act('tick')
        tomorrow = self.current(definition)
        self.assertEqual(tomorrow['opens_at'], '2026-11-25T00:00:00+00:00')
        before = deepcopy((tomorrow, self.w.data['definitions'][definition['id']]))
        await self.review(old)
        self.assertEqual((tomorrow, self.w.data['definitions'][definition['id']]), before)
        self.assertEqual(today['status'], 'awaiting_approval')

    async def test_daily_future_anchor_ignores_lead_until_midnight(self):
        definition = await self.chore(schedule=dict(anchor='2026-11-24', due_time='08:00', lead_days=2))
        self.assertFalse(self.jobs(definition))
        self.now = self.now.replace(hour=23, minute=59, second=59, microsecond=999999)
        await self.act('tick')
        self.assertFalse(self.jobs(definition))
        self.now += timedelta(microseconds=1)
        await self.act('tick')
        self.assertEqual(self.current(definition)['opens_at'], '2026-11-24T00:00:00+00:00')

    async def test_legacy_early_daily_job_is_not_eligible_or_submittable_before_due_day(self):
        definition = await self.chore(schedule=dict(anchor='2026-11-24', due_time='08:00', lead_days=2))
        source = self.w.data['definitions'][definition['id']]
        job = self.w.create_occurrence(source, 'a', 'child:a',
            self.now.replace(day=22, hour=0), self.now.replace(day=24, hour=8))
        before = deepcopy(self.w.data)
        response = self.w.with_affected_occurrences(job)
        self.assertEqual(response['occurrence_window_start'], '2026-11-24T00:00:00+00:00')
        self.assertEqual(response['affected_occurrences'][0]['opens_at'], response['occurrence_window_start'])
        self.assertFalse(self.w.snapshot()['eligible'])
        self.assertEqual(self.w.data, before)
        with self.assertRaisesRegex(ValueError, 'not_available'):
            await self.submit(job)

    async def test_due_windows_are_absolute_thirty_minutes_across_dst(self):
        zone = ZoneInfo('America/Chicago')
        with patch.object(dt, 'DEFAULT_TIME_ZONE', zone, create=True):
            self.now = datetime(2026, 3, 8, 0, tzinfo=zone)
            definition = await self.chore(schedule=dict(anchor='2026-03-08', due_time='03:00'))
            job = self.current(definition)
            snap = self.snap(job)
            due = datetime.fromisoformat(job['due']).astimezone(timezone.utc)
            self.assertEqual(datetime.fromisoformat(snap['due_window_start']), due - timedelta(minutes=15))
            self.assertEqual(datetime.fromisoformat(snap['due_window_end']), due + timedelta(minutes=15))
            self.assertNotEqual(snap['due_window_end'], snap['expires_at'])

    async def test_offline_catchup_bounded_and_old_pending_approval_preserves_cursor(self):
        cases = [(dict(unit='days', every=1, lead_days=3650), '2100-01-31'),
                 (dict(unit='weeks', every=1, lead_days=2), '2100-02-01'),
                 (dict(unit='weeks', every=1, weekdays=[0, 4]), '2100-01-29'),
                 (dict(unit='months', every=1), '2100-01-31'),
                 (dict(unit='months', every=3), '2100-01-31')]
        for raw, expected in cases:
            with self.subTest(schedule=raw):
                self.w.data['definitions'].clear()
                self.w.data['occurrences'].clear()
                self.now = datetime(2000, 1, 31, 7, tzinfo=timezone.utc)
                definition = await self.chore(schedule=dict(anchor='2000-01-31', due_time='08:00', **raw))
                old = self.current(definition)
                await self.submit(old)
                self.now = datetime(2100, 1, 31, 7, tzinfo=timezone.utc)
                with patch.object(self.w, 'next_day', wraps=self.w.next_day) as next_day:
                    await self.act('tick')
                    self.assertLess(next_day.call_count, 20)
                current = self.current(definition)
                self.assertEqual(current['due'][:10], expected)
                self.assertEqual(len(self.jobs(definition)), 2)
                before = deepcopy((current, self.w.data['definitions'][definition['id']]))
                payload = dict(request_id='offline-approve-' + old['id'], id=old['id'], decision='approve')
                await self.w.execute('review_chore', payload)
                await self.w.execute('review_chore', payload)
                self.assertEqual((current, self.w.data['definitions'][definition['id']]), before)
                self.assertEqual(len(self.jobs(definition)), 2)

    async def test_offline_approval_before_tick_opens_current_without_skipping(self):
        for unit, every, lead in (('days', 1, 10), ('months', 1, 0), ('months', 3, 0)):
            with self.subTest(unit=unit, every=every):
                self.w.data['definitions'].clear()
                self.w.data['occurrences'].clear()
                self.now = datetime(2000, 1, 31, 7, tzinfo=timezone.utc)
                definition = await self.chore(schedule=dict(anchor='2000-01-31', due_time='08:00',
                    unit=unit, every=every, lead_days=lead))
                old = self.current(definition)
                await self.submit(old)
                self.now = datetime(2100, 4, 30, 7, tzinfo=timezone.utc)
                payload = dict(request_id='offline-first-' + old['id'], id=old['id'], decision='approve')
                with patch.object(self.w, 'next_day', wraps=self.w.next_day) as next_day:
                    await self.w.execute('review_chore', payload)
                    self.assertLess(next_day.call_count, 20)
                current = self.current(definition)
                self.assertEqual(current['due'][:10], '2100-04-30')
                cursor = self.w.data['definitions'][definition['id']]['assignment_cursors']['child:a']
                self.assertEqual(cursor, '2100-04-30')
                await self.w.execute('review_chore', payload)
                await self.submit(current)
                await self.review(current)
                cursor = self.w.data['definitions'][definition['id']]['assignment_cursors']['child:a']
                self.assertEqual(cursor, '2100-05-01' if unit == 'days' else
                                 '2100-05-31' if every == 1 else '2100-07-31')
                await self.act('tick')
                self.assertEqual(len(self.jobs(definition)), 2)

    async def test_completion_catchup_is_bounded_after_offline_approval(self):
        self.now = datetime(2000, 1, 31, 7, tzinfo=timezone.utc)
        definition = await self.chore(schedule=dict(anchor='2000-01-31', due_time='08:00', basis='completion'))
        old = self.current(definition)
        await self.submit(old)
        self.now = datetime(2100, 1, 31, 7, tzinfo=timezone.utc)
        with patch.object(self.w, 'next_day', wraps=self.w.next_day) as next_day:
            await self.review(old)
            self.assertLess(next_day.call_count, 20)
        self.assertEqual(self.current(definition)['due'][:10], '2100-01-31')

    async def routine(self):
        return await self.act('save_routine', title='Morning', people=['a'], weekdays=[0],
            start_time='07:00', finish_time='08:00', bonus=5,
            steps=[dict(id='a', title='Step', points=1)])

    async def test_routine_upcoming_at_midnight_rejects_early_and_closes_on_off_day(self):
        self.now = self.now.replace(hour=0)
        await self.routine()
        run = next(iter(self.w.data['runs'].values()))
        snap = self.w.snapshot()['runs'][run['id']]
        self.assertEqual((snap['status'], snap['bonus_state']), ('upcoming', 'upcoming'))
        self.assertEqual(snap['occurrence_window_start'], run['starts_at'])
        self.assertEqual(snap['occurrence_window_end'], '2026-11-24T00:00:00+00:00')
        self.assertEqual(snap['due_window_start'], '2026-11-23T07:45:00+00:00')
        self.assertEqual(snap['due_window_end'], '2026-11-23T08:15:00+00:00')
        self.assertEqual(run['bonus_status'], 'not_eligible')
        with self.assertRaisesRegex(ValueError, 'routine_not_started'):
            await self.act('check_step', run_id=run['id'], step_id='a')
        self.now = self.now.replace(day=24)
        await self.act('tick')
        run = self.w.data['runs'][run['id']]
        self.assertTrue(run['closed'])
        self.assertEqual(run['outcome'], 'missed')
        self.assertEqual(len(self.w.data['runs']), 1)
        self.assertFalse(self.w.data['ledger'])

    async def test_routine_grace_inclusive_then_late_step_points_preserved(self):
        for minute, micros, expected in ((15, 0, 'awaiting_approval'), (15, 1, 'late')):
            self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
            routine = await self.routine()
            run = next(r for r in self.w.data['runs'].values() if r['routine_id'] == routine['id'])
            self.now = self.now.replace(hour=8, minute=minute, microsecond=micros)
            result = await self.act('check_step', run_id=run['id'], step_id='a')
            self.assertEqual(result['bonus_status'], expected)
            self.assertIn('step:' + run['id'] + ':a', self.w.data['ledger'])

    async def test_calendar_rollover_failed_save_restores_then_retry_is_idempotent(self):
        definition = await self.chore()
        self.now += timedelta(days=1)
        before = deepcopy(self.w.data)
        self.store.async_save.side_effect = OSError('disk')
        with self.assertRaises(OSError):
            await self.act('tick')
        self.assertEqual(self.w.data, before)
        self.store.async_save.side_effect = None
        await asyncio.gather(*(self.act('tick') for _ in range(3)))
        self.assertEqual(len(self.jobs(definition)), 2)
        fresh = storage.KidsChoresStore(None).workflow
        fresh.data = deepcopy(self.w.data)
        fresh.now = lambda: self.now
        fresh.tick({})
        self.assertEqual(fresh.data, self.w.data)
