"""Verify the private-backup gate and HA administrator boundary with HA stubs."""
from copy import deepcopy
from datetime import datetime, timezone
import importlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

from test_rollover import storage


class MemoryStore:
    def __init__(self):
        self.data = None

    async def async_save(self, data):
        self.data = deepcopy(data)

    async def async_load(self):
        return deepcopy(self.data)


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store._store = MemoryStore()
        self.store.children = [storage.Child('x', 'Xander', points=83)]
        self.store.items = [storage.ShopItem('r', 'Reward', 5)]
        self.store.purchases = [storage.Purchase('p', 'x', 'r', 'Reward', 5)]
        self.store._earned_backfill_done = True
        self.backup = MemoryStore()
        core = sys.modules['homeassistant.core']
        core.SupportsResponse = types.SimpleNamespace(ONLY='only', OPTIONAL='optional')
        exceptions = types.ModuleType('homeassistant.exceptions')
        exceptions.HomeAssistantError = RuntimeError
        dispatcher = types.ModuleType('homeassistant.helpers.dispatcher')
        dispatcher.async_dispatcher_send = lambda *args: None
        vol = types.ModuleType('voluptuous')
        vol.Schema = lambda value: value
        vol.Required = lambda value: value
        vol.In = lambda value: value
        modules = patch.dict(sys.modules, {'homeassistant.exceptions': exceptions,
            'homeassistant.helpers.dispatcher': dispatcher, 'voluptuous': vol})
        modules.start()
        self.addCleanup(modules.stop)
        sys.modules.pop('rollover_subject.workflow_services', None)
        self.services = importlib.import_module('rollover_subject.workflow_services')
        self.services.Store = lambda *args: self.backup
        self.handlers = {}
        def register(domain, name, handler, **kwargs):
            self.handlers[name] = handler
        self.hass = types.SimpleNamespace(auth=types.SimpleNamespace(async_get_user=AsyncMock(return_value=types.SimpleNamespace(is_admin=True))),
            services=types.SimpleNamespace(async_register=register))
        self.services.register_workflow_services(self.hass, self.store)

    def call(self, data=None, user='admin'):
        return types.SimpleNamespace(data=data or {}, context=types.SimpleNamespace(user_id=user))

    async def activate(self, receipt):
        return await self.handlers['workflow_action'](self.call(dict(action='activate', payload={
            'request_id': 'activation', 'backup_id': receipt['id'], 'protected_digest': receipt['protected_digest']})))

    async def test_complete_backup_readback_and_activation_preserve_records(self):
        before = self.store.workflow.protected()
        receipt = await self.handlers['prepare_workflow'](self.call())
        self.assertEqual(self.backup.data['balances']['x']['points'], 83)
        self.assertEqual(self.backup.data['data']['purchases'][0]['id'], 'p')
        self.assertNotIn('balances', receipt)
        await self.activate(receipt)
        self.assertEqual(self.store.workflow.protected(), before)
        await self.activate(receipt)

    async def test_changed_balance_invalidates_backup(self):
        receipt = await self.handlers['prepare_workflow'](self.call())
        self.store.children[0].points += 1
        with self.assertRaisesRegex(RuntimeError, 'changed'):
            await self.activate(receipt)
        self.assertFalse(self.store.workflow.data['active'])

    async def test_corrupt_backup_rejected(self):
        receipt = await self.handlers['prepare_workflow'](self.call())
        self.backup.data['data']['children'][0]['points'] = 0
        with self.assertRaisesRegex(RuntimeError, 'checksum'):
            await self.activate(receipt)

    async def test_non_admin_cannot_activate_or_review(self):
        self.hass.auth.async_get_user.return_value.is_admin = False
        with self.assertRaisesRegex(RuntimeError, 'admin_required'):
            await self.handlers['prepare_workflow'](self.call())
        with self.assertRaisesRegex(RuntimeError, 'admin_required'):
            await self.handlers['workflow_action'](self.call(dict(action='review_chore', payload={})))

    async def test_undo_service_admin_reauthorization_actor_and_parent(self):
        self.store.workflow.data['active'] = True
        action = self.handlers['workflow_action']
        serial = 0
        async def invoke(command, **payload):
            nonlocal serial
            serial += 1
            return (await action(self.call(dict(action=command, payload=dict(request_id=str(serial), **payload)))))['result']
        await invoke('save_chore', title='Test', points=3,
                     schedule=dict(anchor='2026-10-01', due_time='08:00', once=True))
        oid = next(iter(self.store.workflow.data['occurrences']))
        await invoke('submit_chore', id=oid, child_id='x')
        with self.assertRaisesRegex(RuntimeError, 'invalid_parent_id'):
            await invoke('review_chore', id=oid, decision='approve', parent_id=None)
        approved = await invoke('review_chore', id=oid, decision='approve', parent_id='mom',
                                actor_id='forged', approved_parent_name='Forged')
        self.assertEqual((approved['approved_by'], approved['approved_parent_name']), ('admin', 'Mom'))
        with self.assertRaisesRegex(RuntimeError, 'invalid_parent_id'):
            await invoke('undo_chore_approval', id=oid, revision=approved['revision'])
        data = dict(action='undo_chore_approval', payload=dict(request_id='undo-service', id=oid,
                    revision=approved['revision'], parent_id='dad', actor_id='forged', undone_parent_name='Forged'))
        result = await action(self.call(data))
        self.assertEqual((result['result']['undone_by'], result['result']['undone_parent_name']), ('admin', 'Dad'))
        self.assertIn('undo_chore_approval', self.services.PARENT_ACTIONS)
        self.hass.auth.async_get_user.return_value.is_admin = False
        # Retried receipts must not bypass current HA authorization.
        with self.assertRaisesRegex(RuntimeError, 'admin_required'):
            await action(self.call(data))
        with self.assertRaisesRegex(RuntimeError, 'admin_required'):
            await action(self.call(data, user=None))
        self.assertEqual(self.store.children[0].points, 83)

    async def test_delete_admin_boundary_attribution_and_retry_after_restart(self):
        await self.native_review_fixture()
        w = self.store.workflow
        definition = next(iter(w.data['definitions'].values()))
        data = dict(action='delete_chore', payload=dict(request_id='delete-service', id=definition['id'],
                    revision=definition['revision'], parent_id='dad', actor_id='forged', deleted_parent_name='Forged'))
        action = self.handlers['workflow_action']
        self.assertIn('delete_chore', self.services.PARENT_ACTIONS)
        for user in (None, 'child'):
            self.hass.auth.async_get_user.return_value.is_admin = False
            with self.assertRaisesRegex(RuntimeError, 'admin_required'):
                await action(self.call(data, user=user))
        self.hass.auth.async_get_user.return_value.is_admin = True
        with self.assertRaisesRegex(RuntimeError, 'invalid_parent_id'):
            await action(self.call(dict(action='delete_chore', payload=dict(data['payload'], parent_id=None))))
        before = deepcopy((w.protected(), w.data['ledger'], w.data['occurrences']))
        result = (await action(self.call(data)))['result']
        self.assertEqual((result['deleted_by'], result['deleted_parent_name']), ('admin', 'Dad'))
        self.assertEqual((w.protected(), w.data['ledger'], w.data['occurrences']), before)
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        await fresh.async_load()
        fresh.workflow.now = lambda: datetime(2026, 12, 23, 8, tzinfo=timezone.utc)
        self.services.register_workflow_services(self.hass, fresh)
        self.assertEqual((await self.handlers['workflow_action'](self.call(data)))['result'], result)
        await fresh.workflow.execute('tick', dict(request_id='restart-tick'))
        self.assertEqual(fresh.workflow.data['occurrences'], before[2])
        self.assertEqual(fresh.workflow.snapshot()['definitions'][definition['id']], result)
        self.assertEqual(fresh.workflow.protected(), before[0])
        self.hass.auth.async_get_user.return_value.is_admin = False
        for user in (None, 'admin'):
            with self.assertRaisesRegex(RuntimeError, 'admin_required'):
                await self.handlers['workflow_action'](self.call(data, user=user))

    async def test_delete_open_cancellations_persist_on_reload(self):
        self.store.workflow.data['active'] = True
        w = self.store.workflow
        definition = await w.execute('save_chore', dict(request_id='create-delete', title='Test',
            schedule=dict(anchor='2026-10-01', due_time='08:00'), assignees=['x']))
        payload = dict(request_id='delete-open', id=definition['id'], revision=1, parent_id='mom')
        result = await w.execute('delete_chore', payload)
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        await fresh.async_load()
        self.assertEqual(await fresh.workflow.execute('delete_chore', payload), result)
        fresh.workflow.now = lambda: datetime(2027, 1, 1, 8, tzinfo=timezone.utc)
        await fresh.workflow.execute('tick', dict(request_id='future'))
        self.assertEqual(fresh.workflow.data['occurrences'], w.data['occurrences'])
        self.assertTrue(all(o['status'] == 'cancelled' for o in fresh.workflow.data['occurrences'].values()))

    async def native_review_fixture(self, routine=False):
        w = self.store.workflow
        w.data['active'] = True
        w.now = lambda: datetime(2026, 11, 23, 8, tzinfo=timezone.utc)
        async def execute(command, **payload):
            return await w.execute(command, dict(request_id='fixture-' + str(len(w.data['requests'])), **payload))
        if routine:
            definition = await execute('save_routine', title='Native routine', people=['x'], weekdays=[0],
                start_time='06:00', finish_time='09:00', bonus=5, steps=[dict(id='a', title='Step', points=1)])
            run = next(r for r in w.data['runs'].values() if r['routine_id'] == definition['id'])
            await execute('check_step', run_id=run['id'], step_id='a')
            return 'review_routine', {'run_id': run['id']}
        definition = await execute('save_chore', title='Native chore', points=3,
                                  schedule=dict(anchor='2026-11-23', due_time='08:00', once=True))
        occurrence = next(o for o in w.data['occurrences'].values() if o['definition_id'] == definition['id'])
        await execute('submit_chore', id=occurrence['id'], child_id='x')
        return 'review_chore', {'id': occurrence['id']}

    async def test_native_legacy_chore_approve_and_reject_without_parent(self):
        for decision in ('approve', 'reject'):
            command, identifier = await self.native_review_fixture()
            before = self.store.children[0].points
            result = (await self.handlers['workflow_action'](self.call(dict(action=command, payload=dict(
                request_id=decision, decision=decision, actor_id='forged',
                approved_parent_name='Dad', reviewed_parent_name='Mom', **identifier)))))['result']
            prefix = 'approved' if decision == 'approve' else 'reviewed'
            self.assertIsNone(result[prefix + '_parent_id'])
            self.assertEqual(result[prefix + '_parent_name'], 'Unknown')
            self.assertEqual(self.store.children[0].points, before + (3 if decision == 'approve' else 0))
            if decision == 'approve':
                self.assertEqual(result['approved_by'], 'admin')
                self.assertIsNone(self.store.workflow.data['ledger'][result['approval_ledger_key']]['approved_parent_id'])
            else:
                self.assertEqual(result['rejections'][0]['reviewed_by'], 'admin')

    async def test_native_legacy_routine_approve_and_reject_without_parent(self):
        for decision in ('approve', 'reject'):
            command, identifier = await self.native_review_fixture(routine=True)
            before = self.store.children[0].points
            result = (await self.handlers['workflow_action'](self.call(dict(action=command, payload=dict(
                request_id=decision, decision=decision, reviewed_parent_name='Dad', **identifier)))))['result']
            self.assertEqual((result['reviewed_parent_id'], result['reviewed_parent_name'], result['reviewed_by']),
                             (None, 'Unknown', 'admin'))
            self.assertEqual(self.store.children[0].points, before + (5 if decision == 'approve' else 0))
            if decision == 'approve':
                self.assertIsNone(self.store.workflow.data['ledger']['bonus:' + result['id']]['reviewed_parent_id'])

    async def test_optional_review_attribution_rejects_explicit_invalid_parent_and_non_admin(self):
        for routine in (False, True):
            command, identifier = await self.native_review_fixture(routine=routine)
            before = deepcopy((self.store.workflow.data, self.store.children))
            for decision in ('approve', 'reject'):
                for parent in (None, '', 'Dad', 'child', [], 1):
                    with self.subTest(command=command, decision=decision, parent=parent):
                        with self.assertRaisesRegex(RuntimeError, 'invalid_parent_id'):
                            await self.handlers['workflow_action'](self.call(dict(action=command, payload=dict(
                                request_id='invalid', decision=decision, parent_id=parent, **identifier))))
                        self.assertEqual((self.store.workflow.data, self.store.children), before)
            self.hass.auth.async_get_user.return_value.is_admin = False
            with self.assertRaisesRegex(RuntimeError, 'admin_required'):
                await self.handlers['workflow_action'](self.call(dict(action=command, payload=dict(
                    request_id='not-admin', decision='approve', **identifier))))
            self.hass.auth.async_get_user.return_value.is_admin = True

    async def test_persisted_undo_cycle_and_retry_survive_reload(self):
        self.store.workflow.data['active'] = True
        w = self.store.workflow
        await w.execute('save_chore', dict(request_id='create', title='Test', points=3,
                        schedule=dict(anchor='2026-10-01', due_time='08:00', once=True)))
        oid = next(iter(w.data['occurrences']))
        await w.execute('submit_chore', dict(request_id='submit', id=oid, child_id='x'))
        approved = await w.execute('review_chore', dict(request_id='approve', id=oid, decision='approve', parent_id='dad'))
        undo = dict(request_id='undo', id=oid, revision=approved['revision'], parent_id='mom')
        result = await w.execute('undo_chore_approval', undo)
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        await fresh.async_load()
        self.assertEqual(await fresh.workflow.execute('undo_chore_approval', undo), result)
        await fresh.workflow.execute('review_chore', dict(request_id='reapprove', id=oid, decision='approve', parent_id='mom'))
        self.assertEqual(fresh.children[0].points, 86)
        self.assertEqual(len(fresh.workflow.data['ledger']), 3)

    async def test_multi_assignment_service_response_and_cursors_survive_reload(self):
        self.store.children.append(storage.Child('k', 'Kaia', points=50))
        self.store.workflow.data['active'] = True
        now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
        self.store.workflow.now = lambda: now
        action = self.handlers['workflow_action']
        payload = dict(request_id='multi-create', title='Read', points=3, assignees=['x', 'k'],
                       schedule=dict(anchor='2026-11-23', due_time='08:00'))
        response = await action(self.call(dict(action='save_chore', payload=payload)))
        definition = response['result']
        self.assertEqual(definition['assignment_cursors'], {'child:x': '2026-11-23', 'child:k': '2026-11-23'})
        self.assertEqual(definition['assignees'], ['x', 'k'])
        self.assertIsNone(definition['assignee'])
        jobs = list(self.store.workflow.data['occurrences'].values())
        for job in jobs:
            await action(self.call(dict(action='submit_chore', payload=dict(
                request_id='submit-' + job['id'], id=job['id'], child_id=job['assignee']))))
        await action(self.call(dict(action='review_chore', payload=dict(
            request_id='multi-approve', id=jobs[0]['id'], decision='approve'))))
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        await fresh.async_load()
        fresh.workflow.now = lambda: now.replace(day=24)
        await fresh.workflow.execute('tick', dict(request_id='reload-tick'))
        await fresh.workflow.execute('tick', dict(request_id='reload-repeat'))
        occurrences = list(fresh.workflow.data['occurrences'].values())
        self.assertEqual(len(occurrences), 3)
        self.assertEqual([c.points for c in fresh.children], [86, 50])
        self.assertEqual(fresh.workflow.data['definitions'][definition['id']]['assignment_cursors'],
                         {'child:x': '2026-11-24', 'child:k': '2026-11-23'})
        self.assertEqual(fresh.workflow.data['occurrences'][jobs[1]['id']]['status'], 'awaiting_approval')
        self.assertEqual(await fresh.workflow.execute('save_chore', dict(payload, actor_id='admin')), definition)
        self.assertEqual(len(fresh.workflow.data['definitions']), 1)
        self.assertEqual(len(fresh.workflow.data['occurrences']), 3)

    async def test_unverified_caller_flag_cannot_activate(self):
        with self.assertRaisesRegex(RuntimeError, 'backup_required'):
            await self.handlers['workflow_action'](self.call(dict(action='activate', payload={
                'request_id': 'bad', 'backup_verified': True, 'protected_digest': self.store.workflow.digest()})))

    async def test_persisted_reload_preserves_balances_and_awards(self):
        receipt = await self.handlers['prepare_workflow'](self.call())
        await self.activate(receipt)
        await self.store.workflow.execute('adjust_points', dict(request_id='correction', child_id='x', amount=2, reason='Test'))
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        await fresh.async_load()
        self.assertEqual(fresh.children[0].points, 85)
        self.assertIn('adjust:correction', fresh.workflow.data['ledger'])
        self.assertEqual(fresh.items, self.store.items)
        self.assertEqual(fresh.purchases, self.store.purchases)

    async def test_unknown_schema_refuses_load_without_saving(self):
        self.store._store.data = {'workflow': {'schema_version': 99}}
        fresh = storage.KidsChoresStore(None)
        fresh._store = self.store._store
        with self.assertRaisesRegex(ValueError, 'unsupported_workflow_schema'):
            await fresh.async_load()
        self.assertEqual(self.store._store.data, {'workflow': {'schema_version': 99}})

    async def test_changed_chore_invalidates_full_backup(self):
        receipt = await self.handlers['prepare_workflow'](self.call())
        self.store.tasks.append(storage.Task('later', 'New old chore', 1))
        with self.assertRaisesRegex(RuntimeError, 'storage_changed'):
            await self.activate(receipt)
