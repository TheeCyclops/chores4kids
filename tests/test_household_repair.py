"""Automatic repair is private, backed up, idempotent and never accounting."""
from copy import deepcopy
from datetime import datetime, timezone
import importlib
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_rollover import storage

repair = importlib.import_module('rollover_subject.household_repair')


class HouseholdRepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('a', 'Child A', points=31), storage.Child('b', 'Child B', points=22)]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.w.now = lambda: datetime(2026, 12, 9, 8, tzinfo=timezone.utc)
        self.backup = None
        self.private = SimpleNamespace(async_save=AsyncMock(side_effect=self.save_backup), async_load=AsyncMock(side_effect=lambda: deepcopy(self.backup)))

    async def save_backup(self, data):
        self.backup = deepcopy(data)

    def chore(self, index, mode='daily', rotation=True):
        payload = dict(title='Test chore', points=2, assignees=[] if rotation else ['a', 'b'],
                       schedule=dict(anchor='2026-12-09', due_time='18:00', unit='days', every=1))
        if rotation:
            payload['rotation'] = dict(mode=mode, people=['a', 'b'], first_index=0, anchor='2026-12-09')
        record = self.w.save_chore(payload)
        definition = self.w.data['definitions'][record['id']]
        definition['id'] = str(index)
        self.w.data['definitions'].pop(record['id'])
        self.w.data['definitions'][str(index)] = definition
        # Existing open job, plus history that must not be reassigned.
        self.w.data['occurrences'][str(index)] = dict(id=str(index), definition_id=str(index), status='open',
            original_assignee='a', assignee='a', due='2026-12-09T18:00:00+00:00', revision=1, title='Original')
        return definition

    async def run_repair(self):
        return await repair.repair_household(self.store, {'children': [{'points': 31}, {'points': 22}], 'workflow': deepcopy(self.w.data)}, lambda key: self.private)

    async def test_balances_each_rotation_group_once_and_preserves_accounting_and_pending(self):
        for index, mode in enumerate(['daily'] * 4 + ['weekly'] * 2 + ['occurrence'] * 2):
            self.chore(index, mode)
        personal = deepcopy(self.chore('personal', rotation=False))
        pending = dict(self.w.data['occurrences']['0'], id='pending', status='awaiting_approval', completed_by='b')
        self.w.data['occurrences']['pending'] = pending
        self.w.data['ledger']['earned'] = {'points': 9}
        ledger = deepcopy(self.w.data['ledger'])
        self.assertTrue(await self.run_repair())
        for mode in ('daily', 'weekly', 'occurrence'):
            records = [record for record in self.w.data['definitions'].values() if record.get('rotation', {}).get('mode') == mode]
            turns = [record['rotation']['first_index'] for record in records]
            self.assertEqual(turns.count(0), turns.count(1))
        self.assertEqual(self.w.data['definitions']['personal'], personal)
        self.assertEqual(self.w.data['occurrences']['pending'], pending)
        self.assertEqual(self.w.data['ledger'], ledger)
        self.assertEqual([child.points for child in self.store.children], [31, 22])
        saved = deepcopy(self.w.data)
        self.assertFalse(await self.run_repair())
        self.assertEqual(self.w.data, saved)
        self.assertEqual(self.private.async_save.await_count, 1)
        self.assertNotIn('repairs', self.backup['workflow'])

    async def test_names_follow_catalog_identity_even_when_cat_title_mentions_dog(self):
        for identifier, key in [('dog-am', 'chore.dog-feed'), ('dog-pm', 'chore.dog-feed'), ('cats', 'chore.cat-food')]:
            self.chore(identifier)
            self.w.data['definitions'][identifier]['title'] = "Fill Baxter's food bowl"
            self.w.data.setdefault('catalog_imports', {})[identifier] = dict(kind='definition', id=identifier, catalog_key=key)
        await self.run_repair()
        self.assertEqual(self.w.data['definitions']['dog-am']['title'], 'Feed Baxter')
        self.assertEqual(self.w.data['definitions']['cats']['title'], 'Feed Loki and Leo')
        self.assertEqual(self.w.data['occurrences']['cats']['image_key'], 'cat')
        self.assertNotEqual(self.w.data['definitions']['dog-am']['rotation']['first_index'], self.w.data['definitions']['dog-pm']['rotation']['first_index'])

    async def test_backup_failure_never_applies_repair(self):
        self.chore(0)
        before = deepcopy(self.w.data)
        self.private.async_load = AsyncMock(return_value={})
        with self.assertRaisesRegex(ValueError, 'backup_readback_failed'):
            await self.run_repair()
        self.assertEqual(before, self.w.data)
        self.store.async_save.assert_not_awaited()

    async def test_persist_failure_rolls_back_in_memory_and_leaves_backup(self):
        self.chore(0)
        before = deepcopy(self.w.data)
        self.store.async_save.side_effect = OSError('disk unavailable')
        with self.assertRaises(OSError):
            await self.run_repair()
        self.assertEqual(before, self.w.data)
        self.assertEqual(self.backup['workflow'], before)

    async def test_conflicting_import_identity_is_not_guessed_or_merged(self):
        self.chore(0)
        self.w.data['catalog_imports'] = {key: dict(id='0', kind='definition', catalog_key=key) for key in repair.PET_TITLES}
        await self.run_repair()
        self.assertEqual(self.w.data['definitions']['0']['title'], 'Test chore')
        self.assertEqual(self.w.data['repairs'][repair.REPAIR_ID]['provenance_conflicts'], ['0'])

    async def test_startup_performs_repair_and_restart_does_not_repeat_it(self):
        self.chore(0); self.chore(1)
        memory = storage.Store(None, 1, 'test')
        self.store._store = memory
        await storage.KidsChoresStore.async_save(self.store)
        loaded = storage.KidsChoresStore(None); loaded._store = memory
        with patch.object(repair, 'Store', return_value=self.private):
            await loaded.async_load()
            saved = deepcopy(loaded.workflow.data)
            self.assertIn(repair.REPAIR_ID, saved['repairs'])
            again = storage.KidsChoresStore(None); again._store = memory
            await again.async_load()
        self.assertEqual(again.workflow.data, saved)
        self.assertEqual([child.points for child in again.children], [31, 22])
        self.assertEqual(self.private.async_save.await_count, 1)

    async def test_renames_default_routine_without_rewriting_closed_history_or_awards(self):
        record = self.w.save_routine(dict(title='Morning launch', people=['a'], weekdays=[0, 1, 2, 3, 4, 5, 6], start_time='06:00', finish_time='08:30', bonus=5, steps=[dict(id='step', title='Dress', points=1)]))
        identifier = record['id']
        self.w.data['catalog_imports'] = {'morning': dict(id=identifier, kind='routine', catalog_key='routine.morning')}
        self.w.data['runs']['old'] = dict(id='old', routine_id=identifier, starts_at='2026-12-08T06:00:00+00:00', title='Morning launch', closed=True, bonus_status='approved', checked={'step': 'done'})
        old = deepcopy(self.w.data['runs']['old'])
        await self.run_repair()
        self.assertEqual(self.w.data['routines'][identifier]['title'], 'Wakeup routine')
        self.assertEqual(self.w.data['runs']['old'], old)

    async def test_personal_snapshot_is_preserved_after_definition_changes_to_rotation(self):
        self.chore(0)
        job = self.w.data['occurrences']['0']
        job.update(personal=True, assignment_key='child:b', assignee='b', original_assignee='b')
        before = deepcopy(job)
        await self.run_repair()
        self.assertEqual(self.w.data['occurrences']['0'], before)

    async def test_edited_deadline_does_not_change_the_scheduled_rotation_turn(self):
        self.chore(0)
        job = self.w.data['occurrences']['0']
        job.update(scheduled_due='2026-12-09T18:00:00+00:00', due='2026-12-10T18:00:00+00:00')
        await self.run_repair()
        self.assertEqual(self.w.data['occurrences']['0']['assignee'], 'a')
