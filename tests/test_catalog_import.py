"""Catalog/import boundaries using the real store/workflow and private HA stubs."""
import argparse
import asyncio
from copy import deepcopy
from datetime import timedelta
import importlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch
import xml.etree.ElementTree as ET

from test_rollover import ROOT, storage

catalog = importlib.import_module('rollover_subject.catalog')
subject = importlib.import_module('rollover_subject.catalog_import')
spec = importlib.util.spec_from_file_location('catalog_cli', ROOT / 'tools/catalog_import.py')
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


class MemoryStore:
    def __init__(self):
        self.data, self.saves, self.fail, self.corrupt = None, 0, False, False

    async def async_save(self, value):
        self.saves += 1
        if self.fail:
            raise OSError('save_failed')
        self.data = deepcopy(value)

    async def async_load(self):
        return {'corrupt': True} if self.corrupt else deepcopy(self.data)


def stock_manifest():
    args = argparse.Namespace(member=['Example=kid'], namespace='test-v1', dog_name=None,
        cat_name=[], anchor='2026-12-01', personal_mode='routine', rotation='none', enable_selected=False)
    return cli.render(args)


class ImportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = storage.KidsChoresStore(None)
        self.store._store = MemoryStore()
        self.store.children = [storage.Child('kid', 'Example', points=41, lifetime_earned=99)]
        self.store.items = [storage.ShopItem('existing-reward', 'Existing reward', 20)]
        self.store.purchases = [storage.Purchase('purchase', 'kid', 'existing-reward', 'Existing reward', 20)]
        self.store.tasks = [storage.Task('legacy', 'Existing legacy task', 4, assigned_to='kid', status='awaiting_approval')]
        self.store.workflow.data['ledger']['old'] = {'points': 41}
        self.store.workflow.data['occurrences']['old'] = {'status': 'awaiting_approval'}
        self.store.workflow.data['runs']['old'] = {'steps': ['completed']}
        self.private = {}
        def private(key):
            return self.private.setdefault(key, MemoryStore())
        self.importer = subject.CatalogImporter(self.store, private)
        self.manifest = stock_manifest()
        self.manifest['confirm_create'] = [r['import_key'] for r in self.manifest['records'] if r['kind'] == 'reward']
        await self.store.async_save()

    async def preview(self, manifest=None):
        return await self.importer.preview(manifest or self.manifest, 'admin')

    async def apply(self, receipt):
        return await self.importer.apply(receipt['receipt_id'], receipt['digest'], True, 'admin')

    def record(self, key, manifest=None):
        return next(r for r in (manifest or self.manifest)['records'] if r['catalog_key'] == key)

    async def test_preview_readonly_and_private_report(self):
        before = await subject.full_state(self.store)
        saves = self.store._store.saves
        receipt = await self.preview()
        self.assertTrue(receipt['can_apply'])
        self.assertEqual(await subject.full_state(self.store), before)
        self.assertEqual(self.store._store.saves, saves)
        self.assertEqual(len(self.private), 1)
        encoded = json.dumps(receipt)
        for private in ('Existing reward', 'Example', 'balances', 'purchases', 'ledger', 'manifest', 'checksum'):
            self.assertNotIn(private, encoded)

    async def test_same_named_am_pm_pet_feeds_are_independent_but_other_duplicates_still_block(self):
        dog = deepcopy(self.record('chore.dog-feed'))
        self.manifest['records'] = [entry for entry in self.manifest['records'] if entry['catalog_key'] != 'chore.dog-feed']
        for period, due in [('am', '07:00'), ('pm', '18:00')]:
            entry = deepcopy(dog)
            entry['import_key'] = 'test-v1/chore.dog-feed/' + period
            entry['config']['title'] = 'Feed the dog'
            entry['config']['schedule']['due_time'] = due
            self.manifest['records'].append(entry)
        receipt = await self.preview()
        self.assertTrue(receipt['can_apply'])
        self.assertEqual(len({operation['id'] for operation in receipt['operations'] if operation['catalog_key'] == 'chore.dog-feed'}), 2)
        self.store.tasks.append(storage.Task('unrelated', 'Feed the dog', 4))
        blocked = await self.preview()
        self.assertFalse(blocked['can_apply'])
        feeds = [operation for operation in blocked['operations'] if operation['catalog_key'] == 'chore.dog-feed']
        self.assertTrue(all('unrelated' in operation['duplicate_candidates'] for operation in feeds))
        self.store.tasks.pop()
        self.manifest['records'][-1]['config']['schedule']['due_time'] = '07:00'
        self.assertFalse((await self.preview())['can_apply'])

    async def test_new_reward_requires_explicit_adoption_or_new_entry_confirmation(self):
        self.manifest['confirm_create'] = []
        receipt = await self.preview()
        self.assertFalse(receipt['can_apply'])
        rewards = [operation for operation in receipt['operations'] if operation['kind'] == 'reward']
        self.assertTrue(all(operation['needs_resolution'] for operation in rewards))
        self.assertTrue(all('existing-reward' in operation['duplicate_candidates'] for operation in rewards))
        self.assertTrue(all('cost' in operation['changes'] for operation in rewards))

    async def test_feed_sibling_exception_compares_preserved_effective_times(self):
        feeds = [entry for entry in self.manifest['records'] if entry['catalog_key'] == 'chore.dog-feed']
        for entry in feeds:
            entry['config']['title'] = 'Feed the dog'
        am = next(entry for entry in feeds if entry['import_key'].endswith('/am'))
        pm = next(entry for entry in feeds if entry['import_key'].endswith('/pm'))
        original = deepcopy(self.manifest)
        self.manifest['records'].remove(am)
        receipt = await self.preview()
        await self.apply(receipt)
        pm_id = receipt['resolved_ids'][pm['import_key']]
        live = self.store.workflow.data['definitions'][pm_id]
        live['schedule']['due_time'] = '07:00'  # Preserved user edit, not requested 18:00.
        self.manifest = deepcopy(original)
        blocked = await self.preview()
        self.assertFalse(blocked['can_apply'])
        self.assertTrue(next(op for op in blocked['operations'] if op['import_key'] == am['import_key'])['needs_resolution'])
        live['schedule']['due_time'] = '18:00'
        next(entry for entry in self.manifest['records'] if entry['import_key'] == pm['import_key'])['config']['schedule']['due_time'] = '07:00'
        self.assertFalse((await self.preview())['can_apply'])

    async def test_apply_one_save_backup_full_state_readback_and_accounting_untouched(self):
        before = await subject.full_state(self.store)
        saves = self.store._store.saves
        receipt = await self.preview()
        result = await self.apply(receipt)
        self.assertTrue(result['applied'])
        self.assertEqual(self.store._store.saves, saves + 1)
        after = await subject.full_state(self.store)
        for field in ('children', 'tasks', 'purchases'):
            self.assertEqual(after[field], before[field])
        for field in ('occurrences', 'runs', 'ledger', 'active'):
            self.assertEqual(after['workflow'][field], before['workflow'][field])
        backup = self.private['chores4kids_catalog_backup_' + result['backup_id']].data
        self.assertEqual(backup['data'], before)
        self.assertEqual(backup['persisted'], before)
        self.assertEqual(backup['balances']['kid']['points'], 41)
        self.assertTrue(all(not d['enabled'] for d in self.store.workflow.data['definitions'].values()))
        self.assertTrue(all(not i.active for i in self.store.items if i.id != 'existing-reward'))
        rewards = {i.title: i.price for i in self.store.items}
        self.assertEqual(rewards['Choose music'], 10)
        self.assertEqual(rewards['Tablet: 30 minutes'], 250)

    async def test_linked_return_and_step_forward_references(self):
        self.manifest['records'].reverse()
        receipt = await self.preview()
        await self.apply(receipt)
        ids = receipt['resolved_ids']
        outward = self.store.workflow.data['definitions'][ids['test-v1/chore.bird-outing']]
        self.assertEqual(outward['linked_return_id'], ids['test-v1/chore.bird-return'])
        morning = self.store.workflow.data['routines'][ids['test-v1/routine.morning']]
        self.assertEqual(morning['steps'][0]['chore_id'], ids['test-v1/chore.make-bed'])

    async def test_repeat_receipt_and_repeat_manifest_idempotent(self):
        receipt = await self.preview()
        first = await self.apply(receipt)
        before = await subject.full_state(self.store)
        saves = self.store._store.saves
        self.assertEqual(await self.apply(receipt), first)
        self.assertEqual(self.store._store.saves, saves)
        next_receipt = await self.preview()
        self.assertEqual((next_receipt['creates'], next_receipt['updates']), (0, 0))
        await self.apply(next_receipt)
        after = await subject.full_state(self.store)
        for field in ('definitions', 'routines', 'occurrences', 'runs', 'ledger'):
            self.assertEqual(after['workflow'][field], before['workflow'][field])
        self.assertEqual(after['items'], before['items'])

    async def test_active_workflow_supported_without_activation_backup(self):
        self.store.workflow.data['active'] = True
        receipt = await self.preview()
        await self.apply(receipt)
        self.assertTrue(self.store.workflow.data['active'])
        self.assertFalse(any('workflow_backup' in k for k in self.private))

    async def test_any_memory_or_disk_change_refuses_stale_receipt(self):
        for change in ('child', 'task', 'reward', 'category', 'purchase', 'ledger', 'run', 'request', 'settings', 'disk'):
            with self.subTest(change=change):
                before = deepcopy((self.store.children, self.store.tasks, self.store.items, self.store.categories,
                                   self.store.purchases, self.store.workflow.data, self.store.ui_colors, self.store._store.data))
                receipt = await self.preview()
                if change == 'child': self.store.children[0].points += 1
                elif change == 'task': self.store.tasks[0].status = 'approved'
                elif change == 'reward': self.store.items[0].price += 1
                elif change == 'category': self.store.categories.append(storage.Category('other', 'Other'))
                elif change == 'purchase': self.store.purchases[0].title = 'Changed'
                elif change == 'ledger': self.store.workflow.data['ledger']['new'] = {}
                elif change == 'run': self.store.workflow.data['runs']['old']['steps'].append('new')
                elif change == 'request': self.store.workflow.data['requests']['new'] = {}
                elif change == 'settings': self.store.ui_colors['test'] = '#123456'
                else: self.store._store.data['unknown_future_field'] = 1
                with self.assertRaisesRegex(ValueError, 'storage_changed'):
                    await self.apply(receipt)
                (self.store.children, self.store.tasks, self.store.items, self.store.categories,
                 self.store.purchases, self.store.workflow.data, self.store.ui_colors, self.store._store.data) = before

    async def test_manifest_receipt_tampering_and_actor_binding(self):
        receipt = await self.preview()
        with self.assertRaisesRegex(ValueError, 'invalid_preview_receipt'):
            await self.importer.apply(receipt['receipt_id'], receipt['digest'], True, 'other-admin')
        with self.assertRaisesRegex(ValueError, 'confirmation'):
            await self.importer.apply(receipt['receipt_id'], receipt['digest'], 1, 'admin')
        private = self.private['chores4kids_catalog_receipt_' + receipt['receipt_id']]
        private.data['manifest']['records'][0]['config']['name'] = 'Changed'
        with self.assertRaisesRegex(ValueError, 'integrity'):
            await self.apply(receipt)

    async def test_save_failure_rolls_back_every_mutated_collection(self):
        receipt = await self.preview()
        before = await subject.full_state(self.store)
        self.store._store.fail = True
        with self.assertRaises(OSError):
            await self.apply(receipt)
        self.assertEqual(await subject.full_state(self.store), before)
        self.assertEqual(self.store._store.data, before)
        self.store._store.fail = False
        await self.apply(receipt)

    async def test_mid_write_failure_and_cancel_restore_all_snapshots(self):
        receipt = await self.preview()
        before = await subject.full_state(self.store)
        original = self.importer._write
        def fail(entry):
            original(entry)
            self.store.children[0].points = 0
            self.store.purchases.clear()
            raise asyncio.CancelledError()
        with patch.object(self.importer, '_write', side_effect=fail):
            with self.assertRaises(asyncio.CancelledError):
                await self.apply(receipt)
        self.assertEqual(await subject.full_state(self.store), before)

    async def test_backup_readback_precedes_any_family_mutation(self):
        receipt = await self.preview()
        before = await subject.full_state(self.store)
        def corrupt(key):
            private = self.private.setdefault(key, MemoryStore())
            private.corrupt = key.startswith('chores4kids_catalog_backup_')
            return private
        self.importer.private_store = corrupt
        with self.assertRaisesRegex(ValueError, 'backup_readback'):
            await self.apply(receipt)
        self.assertEqual(await subject.full_state(self.store), before)

    async def test_collision_requires_mapping_or_confirm_create(self):
        self.record('chore.make-bed')['config']['title'] = 'Existing legacy task'
        receipt = await self.preview()
        self.assertFalse(receipt['can_apply'])
        with self.assertRaisesRegex(ValueError, 'unresolved_duplicates'):
            await self.apply(receipt)
        self.manifest['confirm_create'].append('test-v1/chore.make-bed')
        receipt = await self.preview()
        self.assertTrue(receipt['can_apply'])
        await self.apply(receipt)
        self.assertEqual(self.store.tasks[0].status, 'awaiting_approval')

    async def test_explicit_mapping_adopts_only_named_definition(self):
        record = self.record('chore.make-bed')
        old = deepcopy(record['config'])
        old.update(id='mapped', categories=[], assignee=None, revision=3, assignment_cursors={'anyone': None}, next_due=None)
        self.store.workflow.data['definitions']['mapped'] = old
        self.manifest['mappings'] = {record['import_key']: 'mapped'}
        receipt = await self.preview()
        self.assertEqual(receipt['resolved_ids'][record['import_key']], 'mapped')
        await self.apply(receipt)
        self.assertEqual(self.store.workflow.data['catalog_imports'][record['import_key']]['id'], 'mapped')

    async def test_managed_updates_preserve_user_edits_and_unsupplied_fields(self):
        first = await self.preview()
        await self.apply(first)
        identifier = first['resolved_ids']['test-v1/chore.make-bed']
        target = self.store.workflow.data['definitions'][identifier]
        target['title'] = 'My edited title'
        target['description'] = 'My edited instructions'
        record = self.record('chore.make-bed')
        record['config']['title'] = 'New stock title'
        record['config']['points'] = 9
        record['managed_fields'].remove('description')
        receipt = await self.preview()
        operation = next(o for o in receipt['operations'] if o['id'] == identifier)
        self.assertIn('title', operation['preserved_fields'])
        await self.apply(receipt)
        target = self.store.workflow.data['definitions'][identifier]
        self.assertEqual((target['title'], target['description'], target['points']), ('My edited title', 'My edited instructions', 9))

    async def test_concurrent_apply_creates_once(self):
        receipt = await self.preview()
        before = self.store._store.saves
        results = await asyncio.gather(self.apply(receipt), self.apply(receipt))
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.store._store.saves, before + 1)

    async def test_preview_expires_before_backup_but_successful_retry_survives_expiry(self):
        now = self.store.workflow.now()
        receipt = await self.preview()
        before = await subject.full_state(self.store)
        with patch.object(self.store.workflow, 'now', return_value=now + timedelta(minutes=30)):
            with self.assertRaisesRegex(ValueError, 'preview_expired'):
                await self.apply(receipt)
        self.assertEqual(await subject.full_state(self.store), before)
        self.assertFalse(any(k.startswith('chores4kids_catalog_backup_') for k in self.private))
        successful = await self.preview()
        result = await self.apply(successful)
        saves = self.store._store.saves
        with patch.object(self.store.workflow, 'now', return_value=now + timedelta(days=60)):
            self.assertEqual(await self.apply(successful), result)
        self.assertEqual(self.store._store.saves, saves)

    async def test_custom_templates_and_ambiguous_refs(self):
        base = next(r for r in catalog.load_catalog()['records'] if r['catalog_key'] == 'custom.chore')
        record = dict(kind='definition', import_key='private/custom', catalog_key='custom.chore',
                      config=deepcopy(base['config']), managed_fields=sorted(base['config']))
        record['config']['title'] = 'Private custom job'
        custom = dict(version=1, catalog_version=1, records=[record])
        receipt = await self.preview(custom)
        await self.apply(receipt)
        self.assertEqual(self.store.workflow.data['definitions'][receipt['resolved_ids']['private/custom']]['title'], 'Private custom job')
        second = deepcopy(record)
        second.update(import_key='private/custom2')
        second['config']['title'] = 'Second private custom job'
        second['config']['linked_return_id'] = 'custom.chore'
        second['managed_fields'].append('linked_return_id')
        custom['records'].append(second)
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            await self.preview(custom)

    async def test_invalid_members_rotation_manual_images_and_identity_rejected(self):
        for field, value in [('assignees', ['missing']), ('manual', 'yes'), ('enabled', 1),
                             ('points', True), ('image_key', '../escape'), ('rotation', {'mode': 'hourly'})]:
            with self.subTest(field=field):
                manifest = deepcopy(self.manifest)
                record = self.record('chore.make-bed', manifest)
                record['config'][field] = value
                if field not in record['managed_fields']: record['managed_fields'].append(field)
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    await self.preview(manifest)
        manifest = deepcopy(self.manifest)
        self.record('chore.make-bed', manifest)['config']['id'] = 'forged'
        with self.assertRaisesRegex(ValueError, 'invalid_managed'):
            await self.preview(manifest)

    async def test_manual_repeat_after_approval_conflict_rejects_preview(self):
        manifest = deepcopy(self.manifest)
        record = self.record('chore.make-bed', manifest)
        record['config']['manual'] = True
        record['config']['schedule']['repeat_after_approval'] = True
        if 'manual' not in record['managed_fields']:
            record['managed_fields'].append('manual')
        before = await subject.full_state(self.store)
        with self.assertRaisesRegex(ValueError, 'repeat_after_approval_excludes_manual'):
            await self.preview(manifest)
        self.assertEqual(await subject.full_state(self.store), before)

    async def test_real_stock_through_workflow_save_chore_and_routine(self):
        # This catches contract drift with workflow A, not only importer validation.
        clean = storage.KidsChoresStore(None)
        clean.children = deepcopy(self.store.children)
        definitions = [r for r in catalog.load_catalog()['records'] if r['kind'] == 'definition']
        created = {}
        for template in sorted(definitions, key=lambda r: bool(r['config'].get('linked_return_id'))):
            config = deepcopy(template['config'])
            config['categories'] = []
            if config.get('linked_return_id'):
                config['linked_return_id'] = created[config['linked_return_id']]
            result = clean.workflow.save_chore(config)
            created[template['catalog_key']] = result['id']
            self.assertEqual(result.get('assistance'), config['assistance'])
        for template in catalog.load_catalog()['records']:
            if template['kind'] != 'routine': continue
            config = deepcopy(template['config'])
            config['people'] = ['kid']
            for step in config['steps']:
                step['chore_id'] = created[step.pop('chore_key')] if step.get('chore_key') else None
            clean.workflow.save_routine(config)
        self.assertFalse(clean.workflow.data['occurrences'])


class CatalogAndCliTests(unittest.TestCase):
    def test_stock_contents_prices_totals_and_assets(self):
        new_keys = {'dog', 'cat', 'chicken', 'bird', 'litter-box', 'bed', 'toothbrush', 'soap',
                    'hairbrush', 'backpack', 'book', 'dishes', 'trash-bag', 'broom', 'vacuum',
                    'laundry-basket', 'socks', 'towel', 'toilet-paper', 'recycling', 'plant',
                    'water-bowl', 'table', 'clothes', 'toy-box', 'shoes', 'lunchbox', 'sponge'}
        legacy_keys = {'personal-care', 'school', 'bedroom', 'pets-birds', 'living-spaces',
                       'kitchen-dining', 'bathroom', 'laundry', 'household-help', 'rewards'}
        self.assertEqual(catalog.ASSET_KEYS, new_keys | legacy_keys)
        self.assertEqual(catalog.asset_url('pets-birds'), '/local/chores4kids-assets/pets-birds.svg')
        stock = catalog.load_catalog()
        self.assertEqual(json.loads(json.dumps(stock)), stock)
        by_key = {record['catalog_key']: record for record in stock['records']}
        for key, image in {'chore.dog-feed': 'dog', 'chore.cat-food': 'cat',
                           'chore.litter': 'litter-box', 'chore.make-bed': 'bed',
                           'chore.brush-teeth': 'toothbrush', 'chore.pack-backpack': 'backpack',
                           'chore.vacuum': 'vacuum', 'chore.match-socks': 'socks',
                           'chore.set-table': 'table', 'chore.recycling': 'recycling'}.items():
            self.assertEqual(by_key[key]['image_key'], image)
            self.assertEqual(by_key[key]['config']['image_key'], image)
        for record in stock['records']:
            if record.get('image_key'):
                self.assertIn(record['image_key'], catalog.ASSET_KEYS)
                if 'image_key' in record.get('config', {}):
                    self.assertEqual(record['config']['image_key'], record['image_key'])
        self.assertEqual(by_key['routine.morning']['image_key'], 'personal-care')
        records = catalog.load_catalog()['records']
        self.assertTrue(all(r['enabled'] is False for r in records))
        self.assertEqual(len([r for r in records if r['kind'] == 'definition' and not r['catalog_key'].startswith('custom.')]), 59)
        self.assertEqual({r['catalog_key']: sum(s['points'] for s in r['config']['steps']) + r['config']['bonus']
                          for r in records if r['catalog_key'].startswith('routine.')},
                         {'routine.morning': 12, 'routine.afterschool': 10, 'routine.bedtime': 12})
        self.assertEqual([r['config']['cost'] for r in records if r['kind'] == 'reward'], [10,15,25,25,50,100,150,200,250,500,500])
        allowed = {'svg', 'title', 'rect', 'circle', 'ellipse', 'path', 'g'}
        for key in catalog.ASSET_KEYS:
            path = ROOT / 'custom_components/chores4kids/www/chores4kids-assets' / (key + '.svg')
            tree = ET.parse(path)
            for node in tree.iter():
                self.assertIn(node.tag.rsplit('}', 1)[-1], allowed)
                self.assertFalse(any('href' in k or k.startswith('on') for k in node.attrib))
                self.assertFalse(any('url(' in v or 'javascript:' in v for v in node.attrib.values()))

    def test_profile_defaults_and_enable_mode_do_not_double_earn(self):
        defaults = stock_manifest()
        self.assertFalse(any(r['config'].get('enabled') or r['config'].get('active') for r in defaults['records']))
        args = argparse.Namespace(member=['Example=kid'], namespace='profile', dog_name='Example Dog',
            cat_name=['Example Cat'], anchor='2026-12-01', personal_mode='routine', rotation='none', enable_selected=True)
        manifest = cli.render(args)
        bykey = {r['catalog_key']: r for r in manifest['records']}
        self.assertFalse(bykey['chore.make-bed']['config']['enabled'])
        self.assertTrue(bykey['routine.morning']['config']['enabled'])
        for key in ('chore.litter', 'chore.bird-feed'):
            self.assertFalse(bykey[key]['config']['enabled'])
        self.assertTrue(bykey['chore.set-table']['config']['manual'])
        self.assertEqual(bykey['chore.bedding']['config']['schedule']['every'], 2)

    def test_private_outputs_refuse_git_webroots_symlinks_and_overwrites(self):
        with tempfile.TemporaryDirectory() as temp:
            private = Path(temp).resolve()
            os.chmod(private, 0o700)
            output = private / 'draft.json'
            cli.write_private(str(output), str(private), {'version': 1})
            self.assertEqual(json.loads(output.read_text())['version'], 1)
            if os.name == 'posix': self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            with self.assertRaisesRegex(ValueError, 'exists'):
                cli.write_private(str(output), str(private), {})
            for folder in ('www', 'public', 'static'):
                child = private / folder
                child.mkdir()
                os.chmod(child, 0o700)
                with self.assertRaisesRegex(ValueError, 'webroot'):
                    cli.safe_output(str(child / 'x.json'), str(child))
            (private / '.git').mkdir()
            with self.assertRaisesRegex(ValueError, 'git'):
                cli.safe_output(str(private / 'other.json'), str(private))
        with self.assertRaises(ValueError): cli.safe_output('relative.json', '.')

    def test_apply_requires_explicit_flags_and_receipt(self):
        with patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                cli.parser().parse_args(['apply', '--output', 'x', '--private-dir', 'y', '--url', 'https://example.invalid'])

    def test_picture_changes_never_change_personal_or_shared_assignment(self):
        args = argparse.Namespace(member=['First=kid', 'Second=kid2'], namespace='profile', dog_name=None,
            cat_name=[], anchor='2026-12-05', personal_mode='standalone', rotation='daily', enable_selected=False)
        original = cli.render(args)
        stock = catalog.load_catalog()
        for record in stock['records']:
            if record['kind'] == 'definition':
                record['image_key'] = record['config']['image_key'] = 'dog'
        with patch.object(catalog, 'load_catalog', return_value=stock):
            changed = cli.render(args)
        for before, after in zip(original['records'], changed['records']):
            self.assertEqual(before['import_key'], after['import_key'])
            for field in ('assignees', 'rotation', 'schedule', 'enabled', 'points'):
                self.assertEqual(before['config'].get(field), after['config'].get(field))

    def test_mixed_profile_am_pm_cat_food_litter_and_bedding(self):
        args = argparse.Namespace(member=['First=kid', 'Second=kid2'], namespace='profile', dog_name='Example Dog',
            cat_name=['First Cat', 'Second Cat'], anchor='2026-12-04', personal_mode='routine', rotation='mixed', enable_selected=False)
        manifest = cli.render(args)
        byid = {r['import_key']: r for r in manifest['records']}
        am, pm = (byid['profile/chore.dog-feed/' + p]['config'] for p in ('am', 'pm'))
        self.assertNotEqual(am['rotation']['first_index'], pm['rotation']['first_index'])
        self.assertEqual(am['rotation']['mode'], 'daily')
        self.assertEqual(am['title'], 'Feed Example Dog')
        self.assertEqual((am['schedule']['due_time'], pm['schedule']['due_time']), ('07:00', '18:00'))
        food = byid['profile/chore.cat-food']['config']
        self.assertEqual(food['title'], 'Feed First Cat and Second Cat')
        self.assertNotIn('Example Dog', food['title'])
        self.assertEqual((food['schedule']['unit'], food['schedule']['every'], food['rotation']['mode']), ('days', 2, 'occurrence'))
        self.assertEqual(food['points'], 3)
        for key in ('litter', 'litter-empty', 'litter-topup', 'bird-feed'):
            self.assertFalse(byid['profile/chore.' + key]['config']['enabled'])
        self.assertEqual(byid['profile/chore.bird-feed']['config']['schedule']['unit'], 'weeks')
        self.assertEqual(byid['profile/chore.vacuum']['config']['rotation']['mode'], 'weekly')
        self.assertNotIn('rotation', byid['profile/chore.bedroom-floor']['config'])
        self.assertEqual(byid['profile/chore.bedding']['config']['schedule']['every'], 2)
        self.assertFalse(any(r['config'].get('enabled') or r['config'].get('active') for r in manifest['records']))
        markdown = cli.review_markdown(manifest)
        self.assertIn('Feed Example Dog', markdown)
        self.assertIn('Check the litter robot', markdown)
        self.assertIn('Instructions', markdown)
        for record in manifest['records']:
            self.assertIn(record['import_key'], markdown)

    def test_lan_http_explicit_opt_in_private_resolution_and_redaction(self):
        address = [(2, 1, 6, '', ('192.168.1.25', 80))]
        report = types.SimpleNamespace()
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, *args): return b'{"service_response":{"can_apply":true}}'
        opener = types.SimpleNamespace(open=lambda *args, **kwargs: Response())
        with patch.dict(os.environ, {'TEST_CATALOG_TOKEN': 'private-test-token'}), patch.object(cli.socket, 'getaddrinfo', return_value=address), patch('urllib.request.build_opener', return_value=opener) as factory:
            with self.assertRaisesRegex(ValueError, 'explicit_local_http'):
                cli.request_service('http://example.local', 'TEST_CATALOG_TOKEN', 'preview_catalog_import', {})
            self.assertTrue(cli.request_service('http://example.local', 'TEST_CATALOG_TOKEN', 'preview_catalog_import', {}, True)['can_apply'])
            handlers = factory.call_args.args
            self.assertTrue(any(isinstance(h, type) and h.__name__ == 'PinnedHTTP' for h in handlers))
            redirect = handlers[0]()
            with self.assertRaisesRegex(ValueError, 'redirect_refused'):
                redirect.redirect_request(None)
            with patch.object(cli.socket, 'getaddrinfo', return_value=[(2, 1, 6, '', ('8.8.8.8', 80))]):
                with self.assertRaisesRegex(ValueError, 'private_resolved'):
                    cli.request_service('http://example.local', 'TEST_CATALOG_TOKEN', 'preview_catalog_import', {}, True)
            with patch.object(cli.socket, 'getaddrinfo', return_value=address + [(2, 1, 6, '', ('8.8.8.8', 80))]):
                with self.assertRaisesRegex(ValueError, 'private_resolved'):
                    cli.request_service('http://example.local', 'TEST_CATALOG_TOKEN', 'preview_catalog_import', {}, True)
        with tempfile.TemporaryDirectory() as temp:
            private = Path(temp).resolve()
            os.chmod(private, 0o700)
            receipt = private / 'receipt.json'
            receipt.write_text(json.dumps({'can_apply': True, 'receipt_id': 'id', 'digest': 'digest'}))
            with patch.object(cli, 'request_service', side_effect=RuntimeError('http://private-host/token private-test-token')), patch('sys.stderr') as error:
                self.assertEqual(cli.main(['apply', '--preview-receipt', str(receipt), '--output', str(private / 'report.json'),
                    '--private-dir', str(private), '--url', 'https://private-host', '--apply', '--confirm', 'APPLY_CATALOG_IMPORT']), 1)
                self.assertNotIn('private-host', str(error.write.call_args_list))
                self.assertNotIn('private-test-token', str(error.write.call_args_list))

    def test_render_and_markdown_cli_are_offline(self):
        with tempfile.TemporaryDirectory() as temp:
            private = Path(temp).resolve()
            os.chmod(private, 0o700)
            manifest = private / 'draft.json'
            review = private / 'review.md'
            with patch.object(cli, 'request_service', side_effect=AssertionError('network_forbidden')), patch('sys.stdout'):
                self.assertEqual(cli.main(['render', '--member', 'Example', '--rotation', 'mixed', '--anchor', '2026-12-04',
                    '--output', str(manifest), '--private-dir', str(private)]), 0)
                self.assertEqual(cli.main(['review', '--manifest', str(manifest), '--format', 'markdown',
                    '--output', str(review), '--private-dir', str(private)]), 0)
            self.assertIn('unresolved', review.read_text())

    def test_network_credentials_and_redirect_policy(self):
        with self.assertRaisesRegex(ValueError, 'https_required'):
            cli.request_service('http://example.invalid', 'MISSING_CATALOG_TOKEN', 'preview_catalog_import', {})
        with self.assertRaisesRegex(ValueError, 'credentials'):
            cli.request_service('https://user:secret@example.invalid', 'MISSING_CATALOG_TOKEN', 'preview_catalog_import', {})
        with self.assertRaisesRegex(ValueError, 'environment'):
            cli.request_service('https://example.invalid', 'MISSING_CATALOG_TOKEN', 'preview_catalog_import', {})


if __name__ == '__main__':
    unittest.main()
