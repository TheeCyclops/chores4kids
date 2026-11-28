"""Safe chore archival, using synthetic records and no live storage."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock

from test_rollover import storage


class DeleteChoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('x', 'Xander', points=70), storage.Child('k', 'Kaia', points=50)]
        self.store.items = [storage.ShopItem('r', 'Movie', 10)]
        self.store.purchases = [storage.Purchase('p', 'x', 'r', 'Movie', 10)]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
        self.w.now = lambda: self.now
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        return await self.w.execute(action, dict(request_id=str(self.serial), **payload))

    async def chore(self):
        return await self.act('save_chore', title='Read', points=3, assignees=['x', 'k'],
                              schedule=dict(anchor='2026-11-23', due_time='08:00'))

    async def delete(self, definition):
        return await self.act('delete_chore', id=definition['id'], revision=definition['revision'],
                              parent_id='mom', actor_id='ha-admin')

    async def test_multistream_cancel_tombstone_and_protected_records_unchanged(self):
        definition = await self.chore()
        jobs = deepcopy(self.w.data['occurrences'])
        protected = deepcopy((self.w.protected(), self.w.data['ledger'], self.store.tasks))
        result = await self.delete(definition)
        self.assertEqual(result['revision'], 2)
        self.assertFalse(result['enabled'])
        self.assertEqual(result['deleted_at'], self.now.isoformat())
        self.assertEqual((result['deleted_by'], result['deleted_parent_id'], result['deleted_parent_name']),
                         ('ha-admin', 'mom', 'Mom'))
        for oid, old in jobs.items():
            self.assertEqual(self.w.data['occurrences'][oid], dict(old, status='cancelled', revision=old['revision'] + 1))
        self.assertEqual((self.w.protected(), self.w.data['ledger'], self.store.tasks), protected)
        snapshot = self.w.snapshot()
        self.assertEqual(snapshot['definitions'][definition['id']], result)
        self.assertTrue(snapshot['capabilities']['delete_chore'])
        self.assertEqual(snapshot['eligible'], [])

    async def test_required_id_integer_revision_parent_and_stale_revision(self):
        definition = await self.chore()
        valid = dict(id=definition['id'], revision=1, parent_id='dad')
        invalid = [dict(valid, id=None), dict(valid, id='missing'), dict(valid, revision=None),
                   dict(valid, revision=True), dict(valid, revision='1'), dict(valid, revision=2)]
        invalid += [dict(valid, parent_id=p) for p in (None, '', 'Dad', 'child', [], 1)]
        invalid += [{k: v for k, v in valid.items() if k != missing} for missing in valid]
        before = deepcopy(self.w.data)
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    await self.act('delete_chore', **payload)
                self.assertEqual(self.w.data, before)
        await self.delete(definition)
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            await self.delete(definition)

    async def test_retry_receipt_and_conflict(self):
        definition = await self.chore()
        payload = dict(request_id='delete', id=definition['id'], revision=1, parent_id='dad')
        result = await self.w.execute('delete_chore', payload)
        before = deepcopy(self.w.data)
        self.assertEqual(await self.w.execute('delete_chore', payload), result)
        self.assertEqual(self.w.data, before)
        with self.assertRaisesRegex(ValueError, 'request_id_conflict'):
            await self.w.execute('delete_chore', dict(payload, parent_id='mom'))
        with self.assertRaisesRegex(ValueError, 'chore_deleted'):
            await self.act('delete_chore', id=definition['id'], revision=2, parent_id='dad')

    async def test_category_strings_round_trip_and_survive_archival(self):
        definition = await self.chore()
        categories = ['Kitchen', 'Custom family category']
        definition = await self.act('save_chore', **dict(definition, categories=categories))
        self.assertEqual(definition['categories'], categories)
        result = await self.delete(definition)
        self.assertEqual(result['categories'], categories)
        self.assertEqual(self.w.snapshot()['definitions'][definition['id']]['categories'], categories)

    async def test_failed_save_rolls_back_all_cancellations_and_receipt(self):
        definition = await self.chore()
        before = deepcopy((self.w.data, self.w.protected()))
        self.store.async_save.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            await self.delete(definition)
        self.assertEqual((self.w.data, self.w.protected()), before)
        self.store.async_save.side_effect = None
        await self.delete(definition)

    async def test_approved_and_pending_history_retained_then_review_allowed(self):
        definition = await self.chore()
        jobs = list(self.w.data['occurrences'].values())
        for job in jobs:
            await self.act('submit_chore', id=job['id'], child_id=job['assignee'])
        await self.act('review_chore', id=jobs[0]['id'], decision='approve', parent_id='dad')
        history = deepcopy(self.w.data['occurrences'])
        protected = deepcopy((self.w.protected(), self.w.data['ledger']))
        await self.delete(definition)
        self.assertEqual(self.w.data['occurrences'], history)
        self.assertEqual((self.w.protected(), self.w.data['ledger']), protected)
        self.assertEqual(self.w.snapshot()['occurrences'][jobs[1]['id']]['status'], 'awaiting_approval')
        await self.act('review_chore', id=jobs[1]['id'], decision='approve', parent_id='mom')
        self.assertEqual(self.store.children[1].points, 53)
        self.now += timedelta(days=100)
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)

    async def test_reject_deleted_pending_cancels_and_undo_remains_reviewable(self):
        definition = await self.chore()
        jobs = list(self.w.data['occurrences'].values())
        for job in jobs:
            await self.act('submit_chore', id=job['id'], child_id=job['assignee'])
        approved = await self.act('review_chore', id=jobs[0]['id'], decision='approve')
        await self.delete(definition)
        await self.act('undo_chore_approval', id=approved['id'], revision=approved['revision'], parent_id='dad')
        ledger = deepcopy(self.w.data['ledger'])
        for job in jobs:
            result = await self.act('review_chore', id=job['id'], decision='reject', parent_id='mom')
            self.assertEqual(result['status'], 'cancelled')
            self.assertEqual(result['rejections'][-1]['completed_by'], job['assignee'])
        self.assertEqual(self.w.data['ledger'], ledger)
        self.now += timedelta(days=100)
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)

    async def test_deleted_save_submit_edit_and_future_tick_rejected(self):
        definition = await self.chore()
        await self.delete(definition)
        deleted = deepcopy(self.w.data['definitions'][definition['id']])
        for action, payload in [('save_chore', deleted),
                                ('submit_chore', dict(id=next(iter(self.w.data['occurrences'])), child_id='x')),
                                ('edit_occurrence', dict(id=next(iter(self.w.data['occurrences'])), revision=2))]:
            with self.assertRaisesRegex(ValueError, 'chore_deleted'):
                await self.act(action, **payload)
        self.now += timedelta(days=100)
        await self.act('tick')
        self.assertEqual(len(self.w.data['occurrences']), 2)
        self.assertEqual(self.w.data['definitions'][definition['id']], deleted)

    async def test_routine_snapshots_survive_delete_and_existing_edits_but_new_references_reject(self):
        definition = await self.chore()
        payload = dict(title='Morning', people=['x'], weekdays=[0, 1], start_time='06:00',
                       finish_time='09:00', bonus=5,
                       steps=[dict(id='read', chore_id=definition['id'], title='Read copy', points=2)])
        routine = await self.act('save_routine', **payload)
        before = deepcopy((self.w.data['routines'], self.w.data['runs']))
        await self.delete(definition)
        self.assertEqual((self.w.data['routines'], self.w.data['runs']), before)
        await self.act('save_routine', **dict(routine, title='Renamed'))
        with self.assertRaisesRegex(ValueError, 'chore_deleted'):
            await self.act('save_routine', **payload)
        with self.assertRaisesRegex(ValueError, 'chore_deleted'):
            await self.act('save_routine', **dict(routine, revision=2,
                steps=payload['steps'] + [dict(payload['steps'][0], id='new')]))
        run = next(iter(self.w.data['runs'].values()))
        await self.act('check_step', run_id=run['id'], step_id='read')
        self.assertEqual(self.store.children[0].points, 72)
        self.now += timedelta(days=1)
        await self.act('tick')
        self.assertEqual(len(self.w.data['runs']), 2)
        self.assertTrue(all(r['steps'][0]['title'] == 'Read copy' for r in self.w.data['runs'].values()))
