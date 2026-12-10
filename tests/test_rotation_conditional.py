"""Rotation and parent-triggered outings, with synthetic records only."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import AsyncMock, patch

from test_rollover import storage
from rollover_subject.catalog import ASSET_KEYS, load_catalog


class RotationConditionalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store.children = [storage.Child('a', 'Person A', points=20),
                               storage.Child('b', 'Person B', points=30)]
        self.store.async_save = AsyncMock()
        self.w = self.store.workflow
        self.w.data['active'] = True
        self.now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
        self.w.now = lambda: self.now
        self.serial = 0

    async def act(self, action, **payload):
        self.serial += 1
        return await self.w.execute(action, dict(request_id='test:' + str(self.serial), **payload))

    def rotation(self, **values):
        return dict(dict(mode='daily', people=['a', 'b'], anchor='2026-11-23', first_index=0), **values)

    async def chore(self, **values):
        return await self.act('save_chore', **dict(dict(title='Synthetic chore', points=2, assignees=[],
            schedule=dict(anchor='2026-11-23', due_time='08:00')), **values))

    async def edit(self, definition, **values):
        return await self.act('save_chore', **dict(self.w.data['definitions'][definition['id']], **values))

    def jobs(self, definition=None):
        return [o for o in self.w.data['occurrences'].values()
                if definition is None or o['definition_id'] == definition['id']]

    async def activate(self, definition, **values):
        return await self.act('activate_chore', **dict(dict(id=definition['id'],
            revision=definition['revision'], parent_id='mom'), **values))

    async def submit(self, job, child=None):
        return await self.act('submit_chore', id=job['id'], child_id=child or job['assignee'] or 'a')

    async def review(self, job, decision='approve'):
        return await self.act('review_chore', id=job['id'], decision=decision, parent_id='dad')

    async def finish(self, job, child=None):
        await self.submit(job, child)
        return await self.review(job)

    async def pair(self, **values):
        returning = await self.chore(title='Return', manual=True,
            schedule=dict(anchor='2020-01-01', due_time='09:00'), image_key='pets-birds')
        outward = await self.chore(**dict(dict(title='Out', manual=True,
            assignees=['a'], linked_return_id=returning['id']), **values))
        job = await self.activate(outward)
        return outward, returning, job, self.w.data['occurrences'][job['linked_return_id']]

    async def test_daily_due_date_aligns_multiple_definitions_with_lead_time(self):
        definitions = []
        for due_time in ('08:00', '18:00'):
            definitions.append(await self.chore(rotation=self.rotation(),
                schedule=dict(anchor='2026-11-24', due_time=due_time, lead_days=1)))
        self.assertFalse(self.jobs())
        self.now = self.now.replace(day=24, hour=0)
        await self.act('tick')
        for definition in definitions:
            self.assertEqual((definition['assignees'], definition['assignee']), ([], None))
            job = self.jobs(definition)[0]
            self.assertEqual((job['assignee'], job['assignment_key']), ('b', 'rotation'))
            self.assertEqual(job['due'][:10], '2026-11-24')
        before = deepcopy(self.jobs())
        self.now = self.now.replace(month=12, day=1)
        await self.act('tick')
        self.assertEqual([o['status'] for o in self.jobs()[:2]], ['expired', 'expired'])
        self.assertEqual(len(self.jobs()), len(before) + 2)
        self.assertEqual({o['due'][:10] for o in self.jobs()[2:]}, {'2026-12-01'})
        self.assertEqual({o['assignee'] for o in self.jobs()[2:]}, {'a'})

    async def test_weekly_anchor_boundary_including_before_anchor(self):
        for day, expected in ((22, 'b'), (23, 'a'), (29, 'a'), (30, 'b')):
            with self.subTest(day=day):
                self.now = self.now.replace(day=day)
                definition = await self.chore(rotation=self.rotation(mode='weekly'), manual=True)
                job = await self.activate(definition)
                self.assertEqual(job['assignee'], expected)

    async def test_first_index_and_rotation_validation_are_atomic(self):
        definition = await self.chore(rotation=self.rotation(first_index=1))
        self.assertEqual(self.jobs(definition)[0]['assignee'], 'b')
        invalid = [[], {}, self.rotation(mode='weather'), self.rotation(people=[]),
                   self.rotation(people=['a', 'a']), self.rotation(people=['unknown']),
                   self.rotation(people=[' a']), self.rotation(people=[False]),
                   self.rotation(first_index=True), self.rotation(first_index=2),
                   self.rotation(anchor='20261123'), self.rotation(anchor='2026-02-30')]
        for raw in invalid:
            before = deepcopy(self.w.data)
            with self.subTest(rotation=raw), self.assertRaises((ValueError, KeyError, TypeError)):
                await self.chore(rotation=raw)
            self.assertEqual(self.w.data, before)
        with self.assertRaisesRegex(ValueError, 'rotation_excludes_assignees'):
            await self.chore(rotation=self.rotation(), assignees=['a'])

    async def test_occurrence_rotation_takeover_retry_restart_and_rejection(self):
        definition = await self.chore(rotation=self.rotation(mode='occurrence'))
        first = self.jobs(definition)[0]
        self.assertEqual(first['assignee'], 'a')
        self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 1)
        self.now = self.now.replace(hour=9)
        await self.submit(first, 'b')
        await self.review(first, 'reject')
        await self.submit(first, 'b')
        payload = dict(request_id='approve-retry', id=first['id'], decision='approve', parent_id='mom')
        await self.w.execute('review_chore', payload)
        await self.w.execute('review_chore', payload)
        self.assertEqual([c.points for c in self.store.children], [20, 32])
        self.assertEqual(first['original_assignee'], 'a')
        self.now += timedelta(days=5)
        await asyncio.gather(*(self.act('tick') for _ in range(3)))
        second = self.jobs(definition)[-1]
        self.assertEqual(second['assignee'], 'b')
        self.assertEqual(second['due'][:10], self.now.date().isoformat())
        self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 2)
        fresh = storage.KidsChoresStore(None).workflow
        fresh.data = deepcopy(self.w.data)
        fresh.now = lambda: self.now
        fresh.tick({})
        self.assertEqual(fresh.data, self.w.data)

    async def test_daily_takeover_does_not_change_calendar_turn(self):
        definition = await self.chore(rotation=self.rotation())
        self.now = self.now.replace(hour=9)
        await self.finish(self.jobs(definition)[0], 'b')
        self.now += timedelta(days=1)
        await self.act('tick')
        self.assertEqual(self.jobs(definition)[-1]['assignee'], 'b')
        self.assertEqual(len(self.jobs(definition)), 2)

    async def test_rotation_changes_do_not_rewrite_open_jobs_or_create_parallel_stream(self):
        definition = await self.chore(assignees=['a'])
        before = deepcopy(self.jobs(definition))
        definition = await self.edit(definition, rotation=self.rotation(), assignees=[], assignee=None)
        self.assertEqual(self.jobs(definition), before)
        await self.finish(self.jobs(definition)[0])
        self.assertEqual(len(self.jobs(definition)), 1)
        self.now += timedelta(days=1)
        await self.act('tick')
        self.assertEqual(self.jobs(definition)[-1]['assignment_key'], 'rotation')
        before = deepcopy(self.jobs(definition))
        await self.edit(definition, rotation=self.rotation(people=['b', 'a']), points=9)
        self.assertEqual(self.jobs(definition), before)

    async def test_rotations_skip_elapsed_backlog_but_keep_once(self):
        self.now += timedelta(days=40)
        definition = await self.chore(rotation=self.rotation())
        self.assertEqual(self.jobs(definition)[0]['due'][:10], self.now.date().isoformat())
        expired = await self.chore(rotation=self.rotation(),
            schedule=dict(anchor='2026-11-23', due_time='08:00', once=True))
        self.assertEqual(len(self.jobs(expired)), 1)
        self.assertEqual(self.jobs(expired)[0]['status'], 'open')

    async def test_rotation_creation_failed_save_restores_counter_and_receipt(self):
        definition = await self.chore(rotation=self.rotation(mode='occurrence'))
        await self.finish(self.jobs(definition)[0])
        self.now += timedelta(days=1)
        before = deepcopy((self.w.data, self.w.protected()))
        self.store.async_save.side_effect = OSError('disk')
        with self.assertRaises(OSError):
            await self.act('tick')
        self.assertEqual((self.w.data, self.w.protected()), before)
        self.store.async_save.side_effect = None
        await self.act('tick')
        self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 2)
        self.assertEqual(self.jobs(definition)[-1]['assignee'], 'b')

    async def test_manual_only_no_tick_weather_backdate_or_automatic_recurrence(self):
        definition = await self.chore(manual=True, assignees=['a'],
            schedule=dict(anchor='2020-01-01', due_time='06:00'))
        self.now += timedelta(days=30)
        await self.act('tick')
        self.assertEqual(self.jobs(), [])
        job = await self.activate(definition)
        self.assertEqual(job['opens_at'], self.now.isoformat())
        self.assertEqual(job['due'][:10], self.now.date().isoformat())
        self.assertEqual((job['activated_parent_id'], job['activated_parent_name']), ('mom', 'Mom'))
        await self.finish(job)
        self.now += timedelta(days=30)
        await self.act('tick')
        self.assertEqual(len(self.jobs()), 1)
        await self.activate(definition)
        self.assertEqual(len(self.jobs()), 2)

    async def test_manual_activation_validation_and_duplicate_atomicity(self):
        definition = await self.chore(manual=True)
        valid = dict(id=definition['id'], revision=1, parent_id='dad')
        invalid = [dict(valid, revision=v) for v in (None, True, '1', 2)]
        invalid += [dict(valid, parent_id=v) for v in (None, '', 'Dad', 'child')]
        invalid += [dict(valid, child_id=v) for v in (None, '', 'unknown')]
        invalid += [dict(valid, id='missing')]
        for payload in invalid:
            before = deepcopy(self.w.data)
            with self.subTest(payload=payload), self.assertRaises((ValueError, KeyError)):
                await self.act('activate_chore', **payload)
            self.assertEqual(self.w.data, before)
        job = await self.activate(definition, child_id='b', parent_name='Forged')
        self.assertEqual(job['assignee'], 'b')
        self.assertEqual(job['activated_parent_name'], 'Mom')
        for pending in (False, True):
            if pending:
                await self.submit(job)
            with self.assertRaisesRegex(ValueError, 'already_outstanding'):
                await self.activate(definition)
        normal = await self.chore()
        with self.assertRaisesRegex(ValueError, 'manual_chore_required'):
            await self.activate(normal)

    async def test_manual_rotation_only_advances_on_successful_new_activation(self):
        definition = await self.chore(manual=True, rotation=self.rotation(mode='occurrence'))
        payload = dict(request_id='activate-retry', id=definition['id'], revision=1, parent_id='dad')
        first = await self.w.execute('activate_chore', payload)
        self.assertEqual(await self.w.execute('activate_chore', payload), first)
        self.assertEqual(first['assignee'], 'a')
        await self.finish(first)
        second = await self.activate(definition)
        self.assertEqual(second['assignee'], 'b')
        self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 2)

    async def test_paired_outing_full_lifecycle_two_reviews_and_visible_return(self):
        outward, returning, out, ret = await self.pair()
        self.assertEqual((out['status'], ret['status']), ('open', 'blocked'))
        self.assertEqual(ret['assignee'], out['assignee'])
        self.assertEqual(ret['linked_outward_id'], out['id'])
        self.assertEqual(ret['blocked_by'], out['id'])
        self.assertEqual(ret['due'], self.now.replace(hour=9).isoformat())
        for action, payload in [('submit_chore', dict(id=ret['id'], child_id='a')),
                                ('edit_occurrence', dict(id=ret['id'], revision=1)),
                                ('review_chore', dict(id=ret['id'], decision='approve'))]:
            with self.assertRaises(ValueError):
                await self.act(action, **payload)
        await self.submit(out)
        ret = self.w.data['occurrences'][ret['id']]
        self.assertEqual(ret['status'], 'open')
        await self.review(out)
        snapshot = self.w.snapshot()
        self.assertIn(ret['id'], snapshot['occurrences'])
        self.assertEqual(snapshot['occurrences'][ret['id']]['status'], 'open')
        with self.assertRaisesRegex(ValueError, 'already_outstanding'):
            await self.activate(outward)
        await self.submit(ret)
        self.assertEqual([c.points for c in self.store.children], [22, 30])
        await self.review(ret)
        self.assertEqual([c.points for c in self.store.children], [24, 30])
        self.assertEqual(len(self.w.data['ledger']), 2)
        await self.activate(outward)
        self.assertEqual(len(self.jobs()), 4)

    async def test_paired_rejection_reblocks_unsubmitted_return_and_resubmits_same_pair(self):
        outward, returning, out, ret = await self.pair()
        await self.submit(out)
        await self.review(out, 'reject')
        ret = self.w.data['occurrences'][ret['id']]
        self.assertEqual(ret['status'], 'blocked')
        await self.submit(out)
        await self.submit(ret)
        await self.review(ret, 'reject')
        self.assertEqual(ret['status'], 'open')
        await self.review(out, 'reject')
        self.assertEqual(ret['status'], 'blocked')
        with self.assertRaisesRegex(ValueError, 'already_outstanding'):
            await self.activate(outward)
        self.assertEqual(len(self.jobs()), 2)

    async def test_paired_pending_return_survives_outward_rejection_and_delete(self):
        outward, returning, out, ret = await self.pair()
        await self.submit(out)
        await self.submit(ret)
        await self.review(out, 'reject')
        self.assertEqual(ret['status'], 'awaiting_approval')
        await self.act('delete_chore', id=outward['id'], revision=outward['revision'], parent_id='mom')
        self.assertEqual(ret['status'], 'awaiting_approval')
        await self.review(ret, 'reject')
        self.assertEqual(ret['status'], 'cancelled')
        self.assertEqual(self.store.children[0].points, 20)

    async def test_delete_either_definition_cancels_open_and_blocked_pair(self):
        for side in (0, 1):
            outward, returning, out, ret = await self.pair()
            definition = (outward, returning)[side]
            await self.act('delete_chore', id=definition['id'], revision=definition['revision'], parent_id='dad')
            self.assertEqual(self.w.data['occurrences'][out['id']]['status'], 'cancelled')
            self.assertEqual(ret['status'], 'cancelled')
            with self.assertRaisesRegex(ValueError, 'chore_deleted'):
                await self.activate(self.w.data['definitions'][outward['id']])
            await self.act('tick')
        self.assertEqual(len(self.jobs()), 4)

    async def test_pair_activation_and_submission_save_failures_restore_both_jobs(self):
        returning = await self.chore(manual=True)
        outward = await self.chore(manual=True, linked_return_id=returning['id'])
        before = deepcopy((self.w.data, self.w.protected()))
        payload = dict(request_id='pair-retry', id=outward['id'], revision=1, parent_id='dad')
        self.store.async_save.side_effect = OSError('disk')
        with self.assertRaises(OSError):
            await self.w.execute('activate_chore', payload)
        self.assertEqual((self.w.data, self.w.protected()), before)
        self.store.async_save.side_effect = None
        job = await self.w.execute('activate_chore', payload)
        self.assertEqual(await self.w.execute('activate_chore', payload), job)
        self.assertEqual(len(self.jobs()), 2)
        before = deepcopy(self.w.data)
        self.store.async_save.side_effect = OSError('disk')
        with self.assertRaises(OSError):
            await self.submit(job)
        self.assertEqual(self.w.data, before)

    async def test_changing_return_link_cannot_bypass_old_outstanding_return(self):
        outward, returning, out, ret = await self.pair()
        await self.finish(out)
        replacement = await self.chore(manual=True)
        outward = await self.edit(outward, linked_return_id=replacement['id'])
        with self.assertRaisesRegex(ValueError, 'already_outstanding'):
            await self.activate(outward)
        self.assertEqual(self.w.data['occurrences'][ret['id']]['status'], 'open')

    async def test_rotation_undo_reapproval_retains_next_job_counter_and_credit(self):
        definition = await self.chore(rotation=self.rotation(mode='occurrence'))
        first = self.jobs(definition)[0]
        approved = await self.finish(first)
        self.now += timedelta(days=1)
        await self.act('tick')
        second = deepcopy(self.jobs(definition)[-1])
        await self.act('undo_chore_approval', id=first['id'], revision=approved['revision'], parent_id='mom')
        await self.review(first, 'reject')
        self.assertEqual(first['status'], 'expired')
        with self.assertRaisesRegex(ValueError, 'not_open'):
            await self.finish(first)
        self.assertEqual(self.jobs(definition)[-1], second)
        self.assertEqual(self.w.data['definitions'][definition['id']]['rotation_counter'], 2)
        self.assertEqual([c.points for c in self.store.children], [20, 30])

    async def test_manual_pair_undo_does_not_duplicate_or_hide_return(self):
        outward, returning, out, ret = await self.pair()
        approved = await self.finish(out)
        await self.act('undo_chore_approval', id=out['id'], revision=approved['revision'], parent_id='mom')
        await self.review(out, 'reject')
        ret = self.w.data['occurrences'][ret['id']]
        self.assertEqual(ret['status'], 'blocked')
        await self.finish(out)
        self.assertEqual(ret['status'], 'open')
        self.assertEqual(len(self.jobs()), 2)

    async def test_invalid_manual_and_links_reject_without_partial_jobs(self):
        normal = await self.chore()
        for values in (dict(manual='true'), dict(manual=True, linked_return_id='missing'),
                       dict(manual=True, linked_return_id=normal['id'])):
            before = deepcopy(self.w.data)
            with self.assertRaises(ValueError):
                await self.chore(**values)
            self.assertEqual(self.w.data, before)

    async def test_automatic_picture_clears_definition_without_touching_existing_job(self):
        definition = await self.chore(image_key='dog')
        job = deepcopy(self.jobs(definition)[0])
        changed = await self.edit(definition, image_key='')
        self.assertNotIn('image_key', changed)
        self.assertEqual(self.jobs(definition)[0], job)
        self.assertEqual([child.points for child in self.store.children], [20, 30])
        changed = await self.edit(changed, image_key='dog')
        changed = await self.edit(changed, image_key=None)
        self.assertNotIn('image_key', changed)
        routine = await self.act('save_routine', title='Synthetic', people=['a'], weekdays=[0],
            start_time='06:00', finish_time='09:00', bonus=2, image_key='',
            steps=[dict(id='step', title='Step', points=1, image_key='')])
        self.assertNotIn('image_key', routine)
        self.assertNotIn('image_key', routine['steps'][0])

    async def test_image_allowlist_assistance_and_routine_run_snapshots(self):
        definition = await self.chore(image='/local/chores4kids-assets/pets-birds.svg', assistance='ask_parent')
        job = self.jobs(definition)[0]
        self.assertEqual((job['image_key'], job['assistance']), ('pets-birds', 'ask_parent'))
        routine = await self.act('save_routine', title='Synthetic routine', people=['a'], weekdays=[0, 1],
            start_time='06:00', finish_time='09:00', bonus=3, image_key='school',
            steps=[dict(id='step', title='Step', chore_id=definition['id'], points=1)])
        run = next(iter(self.w.data['runs'].values()))
        self.assertEqual((run['image_key'], run['steps'][0]['image_key'], run['steps'][0]['assistance']),
                         ('school', 'pets-birds', 'ask_parent'))
        before = deepcopy((job, run))
        await self.edit(definition, image_key='school', assistance='parent_only')
        await self.act('save_routine', **dict(routine, image_key='bedroom'))
        self.assertEqual((job, run), before)
        await self.act('check_step', run_id=run['id'], step_id='step')
        self.assertEqual(self.store.children[0].points, 21)
        for values in (dict(image='https://example.invalid/pets.svg'), dict(image='../pets.svg'),
                       dict(image_key='not-bundled'), dict(image_key='../school'),
                       dict(image=123), dict(assistance='automatic'),
                       dict(image='school.svg', image_key='bedroom')):
            before = deepcopy(self.w.data)
            with self.subTest(values=values), self.assertRaises(ValueError):
                await self.chore(**values)
            self.assertEqual(self.w.data, before)

    async def test_stock_definitions_round_trip_all_assistance_and_bundled_images(self):
        records = [record for record in load_catalog()['records'] if record['kind'] == 'definition']
        saved = {}
        for record in records:
            config = deepcopy(record['config'])
            config.pop('linked_return_id', None)
            saved[record['catalog_key']] = await self.act('save_chore', **config)
        provenance = {'synthetic': {'catalog_key': records[0]['catalog_key'], 'last_values': {'title': 'Original'}}}
        self.w.data['catalog_imports'] = deepcopy(provenance)
        for record in records:
            values = {}
            if record['config'].get('linked_return_id'):
                values['linked_return_id'] = saved[record['config']['linked_return_id']]['id']
            changed = await self.edit(saved[record['catalog_key']], title='Edited stock title', **values)
            self.assertEqual(changed['assistance'], record['config'].get('assistance', 'independent'))
            self.assertEqual(changed['image_key'], record['config']['image_key'])
        for assistance in ('independent', 'ask_parent', 'with_parent', 'parent_only'):
            changed = await self.chore(manual=True, assistance=assistance)
            self.assertEqual((await self.edit(changed))['assistance'], assistance)
        for key in ASSET_KEYS:
            self.assertEqual((await self.chore(manual=True, image=key + '.svg'))['image_key'], key)
        self.assertEqual(self.w.data['catalog_imports'], provenance)
        self.assertEqual(self.jobs(), [])

    async def test_snapshot_capabilities_and_reward_transaction_full_rollback(self):
        for name in ('reward_action_dispatches', 'catalog_imports', 'catalog_import_receipts'):
            self.w.data[name] = {'private': {'actions': ['never expose']}}
        capabilities = self.w.snapshot()['capabilities']
        for name in ('reward_action_dispatches', 'catalog_imports', 'catalog_import_receipts'):
            self.assertNotIn(name, self.w.snapshot())
            self.assertIn(name, self.w.data)
        for flag in ('rotation', 'manual_chore', 'images', 'reward_requests'):
            self.assertIs(capabilities[flag], True)
        before = deepcopy((self.w.data, self.store.children, self.store.items,
                           self.store.purchases, self.store.categories))
        def mutate(payload):
            self.w.data['reward_requests'] = {'temporary': {}}
            self.store.children.clear()
            self.store.items.append('temporary')
            self.store.purchases.append('temporary')
            self.store.categories.append('temporary')
            return {'ok': True}
        self.store.async_save.side_effect = OSError('disk')
        with patch.object(self.w, 'request_reward', side_effect=mutate):
            with self.assertRaises(OSError):
                await self.act('request_reward')
        self.assertEqual((self.w.data, self.store.children, self.store.items,
                          self.store.purchases, self.store.categories), before)


if __name__ == '__main__':
    unittest.main()
