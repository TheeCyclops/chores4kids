"""Independent assignment streams using synthetic household records only."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import unittest
from unittest.mock import AsyncMock

from test_rollover import storage


class MultiAssignmentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('x', 'Xander', points=70),
                               storage.Child('k', 'Kaia', points=50), storage.Child('d', 'Dad', points=25)]
        self.store.items = [storage.ShopItem('reward', 'Movie', 10)]
        self.store.purchases = [storage.Purchase('purchase', 'x', 'reward', 'Movie', 10)]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
        self.w.now = lambda: self.now
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        return await self.w.execute(action, dict(request_id=str(self.serial), **payload))

    async def chore(self, **values):
        return await self.act('save_chore', **{**dict(title='Make bed', points=3, assignees=['x', 'k'],
            schedule=dict(anchor='2026-11-23', due_time='08:00')), **values})

    async def edit(self, definition, **values):
        current = self.w.data['definitions'][definition['id']]
        return await self.act('save_chore', **{**current, **values})

    def jobs(self, owner=None):
        return [o for o in self.w.data['occurrences'].values()
                if owner is None or o['original_assignee'] == owner]

    async def approve(self, job, child=None):
        await self.act('submit_chore', id=job['id'], child_id=child or job['assignee'])
        return await self.act('review_chore', id=job['id'], decision='approve', parent_id='dad')

    def balances(self):
        return [c.points for c in self.store.children]

    async def test_general_shared_definitions_create_independent_jobs(self):
        for title in ('Make bed', 'Read', 'Tidy room'):
            definition = await self.chore(title=title)
            self.assertEqual(definition['assignees'], ['x', 'k'])
            self.assertIsNone(definition['assignee'])
            self.assertEqual(definition['assignment_cursors'], {'child:x': '2026-11-23', 'child:k': '2026-11-23'})
            jobs = [o for o in self.jobs() if o['definition_id'] == definition['id']]
            self.assertEqual({o['assignment_key'] for o in jobs}, {'child:x', 'child:k'})
            self.assertEqual({o['assignee'] for o in jobs}, {'x', 'k'})
        self.assertEqual(len(self.w.data['definitions']), 3)
        self.assertEqual(len(self.jobs()), 6)
        self.assertEqual(self.balances(), [70, 50, 25])

    async def test_one_approval_advances_only_own_cursor_despite_sibling_pending(self):
        definition = await self.chore()
        x, k = self.jobs('x')[0], self.jobs('k')[0]
        await self.act('submit_chore', id=k['id'], child_id='k')
        sibling = deepcopy(k)
        await self.approve(x)
        current = self.w.data['definitions'][definition['id']]
        self.assertEqual(current['assignment_cursors'], {'child:x': '2026-11-24', 'child:k': '2026-11-23'})
        self.assertEqual(k, sibling)
        self.assertEqual(self.balances(), [73, 50, 25])
        self.now = self.now.replace(day=24)
        await self.act('tick')
        self.assertEqual(len(self.jobs('x')), 2)
        self.assertEqual(len(self.jobs('k')), 2)
        await self.approve(self.jobs('x')[-1])
        self.now = self.now.replace(day=25)
        await self.act('tick')
        self.assertEqual(len(self.jobs('x')), 3)
        self.assertEqual(k, sibling)

    async def test_completion_basis_is_independent_per_person(self):
        definition = await self.chore(schedule=dict(anchor='2026-11-23', due_time='08:00', basis='completion'))
        await self.approve(self.jobs('x')[0])
        self.now = self.now.replace(day=24)
        await self.approve(self.jobs('k')[0])
        self.assertEqual(self.w.data['definitions'][definition['id']]['assignment_cursors'],
                         {'child:x': '2026-11-24', 'child:k': '2026-11-25'})
        self.assertEqual(self.balances(), [73, 53, 25])

    async def test_rejection_undo_reapproval_isolation(self):
        definition = await self.chore()
        x, k = self.jobs('x')[0], self.jobs('k')[0]
        approved = await self.approve(x)
        x_before = deepcopy(x)
        await self.act('submit_chore', id=k['id'], child_id='k')
        await self.act('review_chore', id=k['id'], decision='reject', parent_id='mom')
        self.assertEqual(x, x_before)
        await self.approve(k)
        self.now = self.now.replace(day=24)
        await self.act('tick')
        unaffected = deepcopy([o for o in self.jobs() if o['id'] != x['id']])
        cursors = deepcopy(self.w.data['definitions'][definition['id']]['assignment_cursors'])
        await self.act('undo_chore_approval', id=x['id'], revision=approved['revision'], parent_id='mom')
        self.assertEqual(self.balances(), [70, 53, 25])
        await self.act('review_chore', id=x['id'], decision='approve', parent_id='dad')
        self.assertEqual(self.balances(), [73, 53, 25])
        self.assertEqual(self.w.data['definitions'][definition['id']]['assignment_cursors'], cursors)
        self.assertEqual([o for o in self.jobs() if o['id'] != x['id']], unaffected)

    async def test_overdue_personal_jobs_stay_reserved_to_each_owner(self):
        definition = await self.chore()
        x, k = self.jobs('x')[0], self.jobs('k')[0]
        with self.assertRaisesRegex(ValueError, 'reserved'):
            await self.act('submit_chore', id=x['id'], child_id='k')
        x, k = (self.w.data['occurrences'][job['id']] for job in (x, k))
        self.now = self.now.replace(hour=9)
        for job in (x, k):
            with self.assertRaisesRegex(ValueError, 'reserved'):
                await self.act('submit_chore', id=job['id'], child_id='d')
            await self.act('submit_chore', id=job['id'], child_id=job['assignee'])
        self.assertEqual(self.balances(), [70, 50, 25])
        await self.act('review_chore', id=x['id'], decision='approve')
        self.assertEqual(self.balances(), [73, 50, 25])
        self.assertEqual(x['original_assignee'], 'x')
        self.assertEqual(x['assignment_key'], 'child:x')
        self.assertEqual(self.w.data['occurrences'][k['id']]['status'], 'awaiting_approval')
        self.assertEqual(self.w.data['definitions'][definition['id']]['assignment_cursors']['child:k'], '2026-11-23')

    async def test_occurrence_reassignment_does_not_move_its_recurrence_stream(self):
        definition = await self.chore()
        x = self.jobs('x')[0]
        await self.act('edit_occurrence', id=x['id'], revision=x['revision'], assignee='d')
        await self.approve(x, 'd')
        self.assertEqual(self.balances(), [70, 50, 28])
        self.assertEqual(self.w.data['definitions'][definition['id']]['assignment_cursors'],
                         {'child:x': '2026-11-24', 'child:k': '2026-11-23'})

    async def test_repeated_concurrent_tick_and_restart_are_idempotent(self):
        await self.chore()
        await asyncio.gather(*(self.act('tick') for _ in range(4)))
        before = deepcopy(self.w.data)
        fresh = storage.KidsChoresStore(None).workflow
        fresh.data = deepcopy(before)
        fresh.now = lambda: self.now
        self.w = fresh
        await self.act('tick')
        await self.act('tick')
        self.assertEqual(self.w.data, before)
        self.assertEqual(len(self.jobs()), 2)

    async def test_membership_edit_preserves_pending_approved_and_retired_cursors(self):
        definition = await self.chore()
        await self.approve(self.jobs('x')[0])
        await self.act('submit_chore', id=self.jobs('k')[0]['id'], child_id='k')
        old_jobs = deepcopy(self.jobs())
        before = deepcopy((self.w.protected(), self.w.data['ledger']))
        changed = await self.edit(definition, assignees=['x', 'd'], title='Beds', points=9)
        self.assertEqual(self.jobs()[:2], old_jobs)
        self.assertEqual(changed['assignment_cursors']['child:k'], '2026-11-23')
        self.assertEqual(self.jobs('d')[0]['points'], 9)
        await self.act('review_chore', id=self.jobs('k')[0]['id'], decision='approve')
        self.assertEqual(self.balances(), [73, 53, 25])
        self.assertEqual(changed['assignment_cursors']['child:x'], '2026-11-24')
        self.now = self.now.replace(day=24)
        await self.act('tick')
        self.assertEqual(len(self.jobs('k')), 1)
        changed = await self.edit(changed, assignees=['x', 'k', 'd'], assignee=None)
        self.assertEqual(len(self.jobs('k')), 2)
        self.assertEqual(self.jobs('k')[-1]['due'][:10], '2026-11-24')
        self.assertEqual(self.store.items, [storage.ShopItem('reward', 'Movie', 10)])
        self.assertEqual(self.w.protected()['purchases'], before[0]['purchases'])
        self.assertEqual(self.w.data['ledger']['chore:' + old_jobs[0]['id']],
                         before[1]['chore:' + old_jobs[0]['id']])

    async def test_remove_and_readd_pending_member_does_not_duplicate(self):
        definition = await self.chore()
        await self.act('submit_chore', id=self.jobs('k')[0]['id'], child_id='k')
        changed = await self.edit(definition, assignees=['x'], assignee='x')
        await self.edit(changed, assignees=['k', 'x'], assignee=None)
        self.assertEqual(len(self.jobs()), 2)

    async def test_singleton_anyone_and_legacy_payloads(self):
        for payload, owner in (({'assignees': []}, None), ({'assignees': ['x']}, 'x'),
                               ({'assignee': 'x'}, 'x'), ({'assignee': None}, None), ({}, None)):
            with self.subTest(payload=payload):
                self.w.data['definitions'] = {}
                self.w.data['occurrences'] = {}
                definition = await self.act('save_chore', title='Ordinary', points=2,
                                            schedule=dict(anchor='2026-11-23', due_time='08:00'), **payload)
                self.assertEqual(definition['assignee'], owner)
                self.assertEqual(definition['assignees'], [] if owner is None else [owner])
                self.assertEqual(len(self.jobs()), 1)
                await self.approve(self.jobs()[0], owner or 'k')
                self.assertEqual(next(iter(self.w.data['definitions'].values()))['next_due'], '2026-11-24')

    async def test_invalid_duplicate_missing_and_conflicting_ids_are_atomic(self):
        definition = await self.chore()
        invalid = [{'assignees': v} for v in (None, 'x', {}, [None], [''], [' x'], [1], [False], [['x']], ['missing'], ['x', 'x'])]
        invalid += [dict(assignees=owners, assignee=legacy) for owners, legacy in
                    ((['x', 'k'], 'x'), (['x'], None), ([], 'x'), (['x'], 'k'))]
        invalid += [dict(assignee=value) for value in ('x', 'k', '', False, ['x'])]
        for values in invalid:
            with self.subTest(values=values):
                before = deepcopy((self.w.data, self.w.protected()))
                with self.assertRaises((ValueError, KeyError)):
                    await self.act('save_chore', id=definition['id'], revision=definition['revision'],
                        title='Invalid', schedule=definition['schedule'], **values)
                self.assertEqual((self.w.data, self.w.protected()), before)

    async def test_legacy_multi_edit_preserves_but_explicit_array_can_change_members(self):
        definition = await self.chore()
        for payload in ({}, {'assignee': None}):
            definition = await self.act('save_chore', id=definition['id'], revision=definition['revision'],
                                       title='Renamed', schedule=definition['schedule'], **payload)
            self.assertEqual(definition['assignees'], ['x', 'k'])
        changed = await self.edit(definition, assignees=[])
        self.assertEqual(changed['assignees'], [])
        self.assertEqual(len(self.jobs()), 3)

    async def test_once_readding_member_does_not_recreate_approved_job(self):
        definition = await self.chore(schedule=dict(anchor='2026-11-23', due_time='08:00', once=True))
        await self.approve(self.jobs('x')[0])
        changed = await self.edit(definition, assignees=['k'], assignee='k')
        await self.edit(changed, assignees=['x', 'k'], assignee=None)
        self.assertEqual(len(self.jobs()), 2)
        self.assertIsNone(self.w.data['definitions'][definition['id']]['assignment_cursors']['child:x'])

    async def test_schedule_edit_rebases_retired_stream_without_changing_existing_jobs(self):
        definition = await self.chore(schedule=dict(anchor='2026-11-23', due_time='08:00', once=True))
        await self.approve(self.jobs('x')[0])
        changed = await self.edit(definition, assignees=['k'], assignee='k')
        jobs_before = deepcopy(self.jobs())
        changed = await self.edit(changed, schedule=dict(anchor='2026-11-23', due_time='09:00'))
        self.assertEqual(changed['assignment_cursors']['child:x'], '2026-11-24')
        self.assertEqual(self.jobs(), jobs_before)
        changed = await self.edit(changed, assignees=['x', 'k'], assignee=None)
        self.assertEqual(len(self.jobs('x')), 1)
        self.now = self.now.replace(day=24)
        await self.act('tick')
        self.assertEqual(len(self.jobs('x')), 2)
        self.assertEqual(len(self.jobs('k')), 1)
        self.assertEqual(self.jobs('x')[-1]['due'][11:16], '09:00')

    def strip_extensions(self):
        for definition in self.w.data['definitions'].values():
            definition.pop('assignees')
            definition.pop('assignment_cursors')
        for job in self.jobs():
            job.pop('assignment_key')

    async def test_lazy_upgrade_legacy_open_pending_approved_and_edited_owner(self):
        for status in ('open', 'awaiting_approval', 'approved', 'edited'):
            with self.subTest(status=status):
                self.w.data['definitions'] = {}
                self.w.data['occurrences'] = {}
                definition = await self.chore(assignees=['x'])
                job = self.jobs()[0]
                if status == 'edited':
                    await self.act('edit_occurrence', id=job['id'], revision=job['revision'], assignee='d')
                elif status == 'awaiting_approval':
                    await self.act('submit_chore', id=job['id'], child_id='x')
                elif status == 'approved':
                    await self.approve(job)
                self.strip_extensions()
                before = deepcopy(self.w.data)
                snapshot = self.w.snapshot()
                self.assertEqual(self.w.data, before)
                self.assertEqual(snapshot['definitions'][definition['id']]['assignees'], ['x'])
                self.assertEqual(snapshot['occurrences'][job['id']]['assignment_key'], 'child:x')
                await self.act('tick')
                await self.act('tick')
                self.assertEqual(len(self.jobs()), 1)
                self.assertEqual(job['assignment_key'], 'child:x')
                changed = await self.edit(self.w.data['definitions'][definition['id']], assignees=['x', 'k'], assignee=None)
                self.assertEqual(len(self.jobs('x')), 1)
                self.assertEqual(len(self.jobs('k')), 1)
                self.assertEqual(changed['assignment_cursors']['child:x'],
                                 before['definitions'][definition['id']]['next_due'])

    async def test_failed_save_upgrade_and_approval_roll_back_everything(self):
        definition = await self.chore(assignees=['x'])
        self.strip_extensions()
        for action in ('save_chore', 'tick'):
            before = deepcopy((self.w.data, self.store.children, self.store.items, self.store.purchases))
            self.store.async_save.side_effect = OSError('disk full')
            with self.assertRaises(OSError):
                if action == 'save_chore':
                    await self.edit(definition, assignees=['x', 'k'], assignee=None)
                else:
                    await self.act('tick')
            self.assertEqual((self.w.data, self.store.children, self.store.items, self.store.purchases), before)
        self.store.async_save.side_effect = None
        definition = await self.edit(definition, assignees=['x', 'k'], assignee=None)
        await self.act('submit_chore', id=self.jobs('x')[0]['id'], child_id='x')
        self.now = self.now.replace(day=24)
        before = deepcopy((self.w.data, self.store.children))
        self.store.async_save.side_effect = OSError('disk full')
        payload = dict(request_id='approval-retry', id=self.jobs('x')[0]['id'], decision='approve')
        with self.assertRaises(OSError):
            await self.w.execute('review_chore', payload)
        self.assertEqual((self.w.data, self.store.children), before)
        self.store.async_save.side_effect = None
        await self.w.execute('review_chore', payload)
        await self.w.execute('review_chore', payload)
        self.assertEqual(self.balances(), [73, 50, 25])
        self.assertEqual(len(self.jobs('x')), 2)
        self.assertEqual(len(self.jobs('k')), 2)

    async def test_shared_routine_steps_bonus_and_next_day_are_independent(self):
        routine = await self.act('save_routine', title='Morning', people=['x', 'k'], weekdays=[0, 1, 2, 3, 4],
            start_time='06:00', finish_time='08:30', bonus=5,
            steps=[dict(id='a', title='Dress', points=1), dict(id='b', title='Bag', points=2)])
        runs = list(self.w.data['runs'].values())
        self.assertEqual(len(self.w.data['routines']), 1)
        self.assertEqual(len(runs), 2)
        x, k = runs
        self.assertEqual((x['child_id'], k['child_id']), ('x', 'k'))
        sibling = deepcopy(k)
        await self.act('check_step', run_id=x['id'], step_id='a')
        await self.act('check_step', run_id=x['id'], step_id='a')
        await self.act('check_step', run_id=x['id'], step_id='b')
        self.assertEqual(k, sibling)
        self.assertEqual(x['bonus_status'], 'awaiting_approval')
        self.assertEqual(self.balances(), [73, 50, 25])
        self.now = self.now.replace(day=24)
        await self.act('tick')
        fresh_runs = [r for r in self.w.data['runs'].values() if not r['closed']]
        self.assertEqual(len(fresh_runs), 2)
        self.assertTrue(x['closed'])
        self.assertTrue(k['closed'])
        self.assertEqual(k['outcome'], 'missed')
        self.assertEqual(x['bonus_status'], 'awaiting_approval')
        self.assertTrue(all(r['checked'] == {} and r['bonus_status'] == 'not_eligible' for r in fresh_runs))
        await self.act('review_routine', run_id=x['id'], decision='approve')
        self.assertEqual(self.balances(), [78, 50, 25])
        new_x, new_k = fresh_runs
        await self.act('check_step', run_id=new_k['id'], step_id='a')
        await self.act('check_step', run_id=new_k['id'], step_id='b')
        await self.act('review_routine', run_id=new_k['id'], decision='reject')
        self.assertEqual(new_x['checked'], {})
        self.assertEqual(new_x['bonus_status'], 'not_eligible')
        self.assertEqual(self.balances(), [78, 53, 25])
        await self.act('tick')
        self.assertEqual(len(self.w.data['runs']), 4)
        self.assertEqual(self.w.data['routines'][routine['id']]['people'], ['x', 'k'])
