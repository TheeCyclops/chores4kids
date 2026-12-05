"""Reward requests use real workflow transactions, isolated from household data."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import types
import unittest
from unittest.mock import AsyncMock

from test_rollover import storage
from test_workflow_services import MemoryStore
import test_workflow_services as service_tests


class RewardRequestsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store._store = MemoryStore()
        self.store._earned_backfill_done = True
        self.store.children = [storage.Child('x', 'Xander', points=25, lifetime_earned=100)]
        self.store.items = [storage.ShopItem('r', 'Movie night', 20, image_key='movie')]
        self.store.purchases = [storage.Purchase('old', 'x', 'r', 'Old price', 7)]
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.w.now = lambda: datetime(2026, 12, 4, 8, tzinfo=timezone.utc)
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        return await self.w.execute(action, dict(request_id=str(self.serial), actor_id='ha-user', **payload))

    async def request(self, **payload):
        return await self.act('request_reward', child_id='x', item_id='r', **payload)

    async def review(self, request, decision='approve', parent_id='mom', **payload):
        return await self.act('review_reward', id=request['id'], revision=request['revision'],
                              decision=decision, parent_id=parent_id, **payload)

    async def restart(self):
        fresh = storage.KidsChoresStore(self.store.hass)
        fresh._store = self.store._store
        await fresh.async_load()
        self.store, self.w = fresh, fresh.workflow

    async def test_pending_rejected_and_history_preserved(self):
        before = deepcopy((self.store.children, self.store.items, self.store.purchases))
        request = await self.request()
        self.assertEqual(request['status'], 'awaiting_approval')
        self.assertEqual((request['revision'], request['image_key']), (1, 'movie'))
        for field in ('id', 'child_id', 'item_id', 'title', 'price', 'submitted_at',
                      'reviewed_at', 'reviewed_parent_id', 'reviewed_parent_name'):
            self.assertIn(field, request)
        rejected = await self.review(request, 'reject')
        self.assertEqual(rejected['status'], 'rejected')
        self.assertEqual(rejected['reviewed_parent_name'], 'Mom')
        self.assertEqual((self.store.children, self.store.items, self.store.purchases), before)
        self.assertEqual(self.w.data['ledger'], {})
        self.assertNotEqual((await self.request())['id'], request['id'])

    async def test_approval_exact_snapshot_ledger_and_earned_counters(self):
        request = await self.request()
        result = await self.review(request)
        self.assertEqual((result['status'], result['revision']), ('approved', 2))
        self.assertEqual((self.store.children[0].points, self.store.children[0].lifetime_earned), (5, 100))
        self.assertEqual(self.store.purchases[0].id, 'old')
        self.assertEqual((self.store.purchases[1].price, self.store.purchases[1].title), (20, 'Movie night'))
        ledger = self.w.data['ledger']['reward_request:' + request['id']]
        self.assertEqual((ledger['before'], ledger['after'], ledger['points']), (25, 5, -20))
        self.assertEqual((ledger['actor'], ledger['approved_parent_id'], ledger['request_revision']), ('ha-user', 'mom', 2))
        result['price'] = 1
        self.assertEqual(self.w.data['reward_requests'][request['id']]['price'], 20)

    async def test_transport_retry_and_restart_are_exactly_once(self):
        payload = dict(request_id='same-request', child_id='x', item_id='r')
        request = await self.w.execute('request_reward', payload)
        self.assertEqual(await self.w.execute('request_reward', payload), request)
        review = dict(request_id='same-review', id=request['id'], revision=1,
                      decision='approve', parent_id='dad', actor_id='ha-admin')
        result = await self.w.execute('review_reward', review)
        ledger = deepcopy(self.w.data['ledger'])
        await self.restart()
        self.assertEqual(await self.w.execute('review_reward', review), result)
        self.assertEqual((self.store.children[0].points, len(self.store.purchases)), (5, 2))
        self.assertEqual(self.w.data['ledger'], ledger)
        with self.assertRaisesRegex(ValueError, 'request_id_conflict'):
            await self.w.execute('review_reward', dict(review, parent_id='mom'))
        with self.assertRaisesRegex(ValueError, 'revision_conflict'):
            await self.review(request)

    async def test_duplicate_pending_blocked_but_intentional_later_request_allowed(self):
        request = await self.request()
        with self.assertRaisesRegex(ValueError, 'already_pending'):
            await self.request()
        await self.review(request, 'reject')
        self.assertNotEqual((await self.request())['id'], request['id'])

    async def test_request_validation_no_funds_inactive_or_invalid_price(self):
        for change, error in (({'price': 26}, 'insufficient_points'),
                              ({'active': False, 'price': 20}, 'reward_inactive'),
                              ({'active': True, 'price': -1}, 'invalid_integer'),
                              ({'price': True}, 'invalid_integer')):
            for name, value in change.items():
                setattr(self.store.items[0], name, value)
            with self.assertRaisesRegex(ValueError, error):
                await self.request()
        self.assertEqual(self.store.children[0].points, 25)
        self.assertFalse(self.w.data.get('reward_requests'))

    async def test_insufficient_approval_leaves_pending_and_can_retry(self):
        request = await self.request()
        self.store.children[0].points = 19
        with self.assertRaisesRegex(ValueError, 'insufficient_points'):
            await self.review(request)
        self.assertEqual(self.w.data['reward_requests'][request['id']], request)
        self.assertEqual(len(self.store.purchases), 1)
        self.store.children[0].points = 20
        await self.review(request)
        self.assertEqual(self.store.children[0].points, 0)

    async def test_changed_price_inactive_or_deleted_require_fresh_request(self):
        for change in ('price', 'active', 'deleted'):
            with self.subTest(change=change):
                self.store.items = [storage.ShopItem('r', 'Movie night', 20)]
                request = await self.request()
                if change == 'deleted':
                    self.store.items.clear()
                else:
                    setattr(self.store.items[0], change, 21 if change == 'price' else False)
                result = await self.review(request)
                self.assertEqual((result['status'], result['rejection_reason']),
                                 ('rejected', 'reward_changed_request_again'))
        self.assertEqual((self.store.children[0].points, len(self.store.purchases)), (25, 1))

    async def test_parent_and_revision_required_even_for_admin(self):
        request = await self.request()
        for parent in (None, '', 'Dad', 'child', True):
            with self.assertRaisesRegex(ValueError, 'invalid_parent_id'):
                await self.review(request, parent_id=parent)
        for revision in (None, True, 0, 2):
            with self.assertRaises(ValueError):
                await self.act('review_reward', id=request['id'], revision=revision, decision='approve', parent_id='dad')
        self.assertEqual(self.store.children[0].points, 25)

    async def test_failed_request_and_approval_save_restore_all_state(self):
        original = self.store.async_save
        self.store.async_save = AsyncMock(side_effect=RuntimeError('disk'))
        with self.assertRaisesRegex(RuntimeError, 'disk'):
            await self.request()
        self.assertFalse(self.w.data.get('reward_requests'))
        self.store.async_save = original
        request = await self.request()
        before = deepcopy((self.w.data, self.store.children, self.store.purchases))
        self.store.async_save = AsyncMock(side_effect=RuntimeError('disk'))
        with self.assertRaisesRegex(RuntimeError, 'disk'):
            await self.review(request)
        self.assertEqual((self.w.data, self.store.children, self.store.purchases), before)
        self.store.async_save = original
        await self.review(request)
        self.assertEqual(self.store.children[0].points, 5)

    async def test_concurrent_requests_and_approvals_cannot_overspend(self):
        self.store.items.append(storage.ShopItem('other', 'Treat', 20))
        first, second = await asyncio.gather(self.request(), self.act('request_reward', child_id='x', item_id='other'))
        outcomes = await asyncio.gather(self.review(first), self.review(second), return_exceptions=True)
        self.assertEqual(sum(isinstance(r, ValueError) for r in outcomes), 1)
        self.assertEqual((self.store.children[0].points, len(self.store.purchases)), (5, 2))
        self.assertEqual(sorted(r['status'] for r in self.w.data['reward_requests'].values()), ['approved', 'awaiting_approval'])

    async def test_active_legacy_buy_routes_to_request_inactive_unchanged(self):
        request = await self.store.buy_shop_item('x', 'r', request_id='legacy')
        self.assertEqual(request['status'], 'awaiting_approval')
        self.assertEqual(self.store.children[0].points, 25)
        self.assertEqual(await self.store.buy_shop_item('x', 'r', request_id='legacy'), request)
        self.w.data['active'] = False
        purchase = await self.store.buy_shop_item('x', 'r')
        self.assertIsInstance(purchase, storage.Purchase)
        self.assertEqual(self.store.children[0].points, 5)

    async def test_external_actions_only_after_commit_and_never_repeat(self):
        tasks = []
        def schedule(coroutine):
            persisted = self.store._store.data
            self.assertEqual(persisted['children'][0]['points'], 5)
            self.assertEqual(len(persisted['purchases']), 2)
            self.assertTrue(next(iter(persisted['workflow']['reward_action_dispatches'].values()))['claimed_at'])
            tasks.append(asyncio.create_task(coroutine))
        self.store.hass = types.SimpleNamespace(async_create_task=schedule)
        self.store._run_actions = AsyncMock()
        self.store.items[0].actions = [{'service': 'light.turn_on'}]
        request = await self.request()
        self.assertEqual(tasks, [])
        review = dict(request_id='approve-actions', id=request['id'], revision=1, decision='approve', parent_id='dad')
        original = self.store.async_save
        self.store.async_save = AsyncMock(side_effect=RuntimeError('disk'))
        with self.assertRaises(RuntimeError):
            await self.w.execute('review_reward', review)
        self.assertEqual(tasks, [])
        self.store.async_save = original
        await self.w.execute('review_reward', review)
        self.assertEqual(len(tasks), 1, 'Workflow.execute must dispatch after its successful save')
        await self.w.execute('review_reward', review)
        await self.store.async_dispatch_reward_actions()
        await asyncio.gather(*tasks)
        self.assertEqual(len(tasks), 1)
        self.store._run_actions.assert_awaited_once()
        await self.restart()
        await self.store.async_dispatch_reward_actions()
        self.assertEqual(len(tasks), 1)

    async def test_claim_failure_keeps_approval_committed_without_dispatch(self):
        self.store.items[0].actions = [{'service': 'light.turn_on'}]
        self.store.hass = types.SimpleNamespace(async_create_task=lambda coro: self.fail('Not committed'))
        request = await self.request()
        original = self.store.async_save
        count = 0
        async def save():
            nonlocal count
            count += 1
            if count > 1:
                raise RuntimeError('claim disk')
            await original()
        self.store.async_save = save
        with self.assertLogs(storage.__name__, level='ERROR'):
            result = await self.review(request)
        self.assertEqual(result['status'], 'approved')
        self.assertEqual((self.store.children[0].points, len(self.store.purchases)), (5, 2))
        dispatch = self.w.data['reward_action_dispatches'][request['id']]
        self.assertIsNone(dispatch['claimed_at'])

    async def test_dispatch_checkpoint_failure_retry_and_restart(self):
        request = await self.request()
        await self.review(request)
        dispatch = dict(actions=[{'service': 'light.turn_on'}], claimed_at=None)
        self.w.data['reward_action_dispatches'] = {request['id']: dispatch}
        tasks = []
        self.store._run_actions = AsyncMock()
        self.store.hass = types.SimpleNamespace(
            async_create_task=lambda coroutine: tasks.append(asyncio.create_task(coroutine)))
        save = self.store.async_save
        self.store.async_save = AsyncMock(side_effect=RuntimeError('claim disk'))
        with self.assertLogs(storage.__name__, level='ERROR'):
            await self.store.async_dispatch_reward_actions()
        self.store._run_actions.assert_not_called()
        self.assertIsNone(dispatch['claimed_at'])
        self.assertEqual(tasks, [])
        self.store.async_save = save
        await self.store.async_dispatch_reward_actions()
        await self.store.async_dispatch_reward_actions()
        await asyncio.gather(*tasks)
        self.assertEqual(len(tasks), 1)
        self.store._run_actions.assert_awaited_once_with(dispatch['actions'])
        await self.restart()
        await self.store.async_dispatch_reward_actions()
        self.assertEqual(len(tasks), 1)

    async def test_approval_receipt_retry_recovers_failed_action_claim(self):
        self.store.items[0].actions = [{'service': 'light.turn_on'}]
        tasks = []
        self.store.hass = types.SimpleNamespace(
            async_create_task=lambda coroutine: tasks.append(asyncio.create_task(coroutine)))
        self.store._run_actions = AsyncMock()
        request = await self.request()
        payload = dict(request_id='retry-claim', id=request['id'], revision=1,
                       decision='approve', parent_id='dad')
        save = self.store.async_save
        calls = 0
        async def fail_claim():
            nonlocal calls
            calls += 1
            if calls > 1:
                raise RuntimeError('claim disk')
            await save()
        self.store.async_save = fail_claim
        with self.assertLogs(storage.__name__, level='ERROR'):
            approved = await self.w.execute('review_reward', payload)
        self.assertEqual(tasks, [])
        self.store.async_save = save
        self.assertEqual(await self.w.execute('review_reward', payload), approved)
        await asyncio.gather(*tasks)
        self.assertEqual(len(tasks), 1, 'Receipt retries must recover unclaimed committed actions')
        self.assertEqual((self.store.children[0].points, len(self.store.purchases)), (5, 2))

    async def test_dispatcher_never_runs_unapproved_actions(self):
        request = await self.request()
        self.w.data['reward_action_dispatches'] = {
            request['id']: dict(actions=[{'service': 'light.turn_on'}], claimed_at=None)}
        self.store._run_actions = AsyncMock()
        await self.store.async_dispatch_reward_actions()
        await self.review(request, 'reject')
        await self.store.async_dispatch_reward_actions()
        self.store._run_actions.assert_not_called()

    async def test_snapshot_exposes_requests_not_internal_action_queue(self):
        request = await self.request()
        self.w.data['reward_action_dispatches'] = {'private': {'actions': []}}
        snapshot = self.w.snapshot()
        self.assertTrue(snapshot['capabilities']['reward_requests'])
        self.assertEqual(snapshot['reward_requests'][request['id']], request)
        self.assertNotIn('reward_action_dispatches', snapshot)


class RewardServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        service_tests.ServiceTests.setUp(self)
        self.store.workflow.data['active'] = True

    def call(self, data=None, user='admin'):
        return service_tests.ServiceTests.call(self, data, user)

    async def test_child_request_but_review_requires_admin_and_named_parent(self):
        handler = self.handlers['workflow_action']
        self.hass.auth.async_get_user.return_value.is_admin = False
        request = (await handler(self.call(dict(action='request_reward', payload=dict(
            request_id='child-request', child_id='x', item_id='r', actor_id='forged')), user='child')))['result']
        self.assertEqual(request['submitted_actor_id'], 'child')
        data = dict(action='review_reward', payload=dict(request_id='review', id=request['id'],
                    revision=1, decision='approve', parent_id='mom', actor_id='forged'))
        with self.assertRaisesRegex(RuntimeError, 'admin_required'):
            await handler(self.call(data, user='child'))
        self.hass.auth.async_get_user.return_value.is_admin = True
        result = (await handler(self.call(data)))['result']
        self.assertEqual((result['reviewed_actor_id'], result['reviewed_parent_name']), ('admin', 'Mom'))
        self.hass.auth.async_get_user.return_value.is_admin = False
        with self.assertRaisesRegex(RuntimeError, 'admin_required'):
            await handler(self.call(data, user='child'))


if __name__ == '__main__':
    unittest.main()
