"""Private, preview-bound catalog imports. No scheduling or accounting actions.

Service payloads and the offline CLI are documented in tools/CATALOG_IMPORT.md.
"""
from copy import copy, deepcopy
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from .catalog import ASSET_KEYS, CATALOG_VERSION, load_catalog
from .workflow import clock, integer, text


FIELDS = {
    'category': {'name', 'color'},
    'definition': {'title', 'description', 'points', 'assignees', 'categories',
                   'schedule', 'enabled', 'image_key', 'assistance', 'manual',
                   'rotation', 'linked_return_id', 'link_return_id'},
    'routine': {'title', 'people', 'steps', 'weekdays', 'start_time',
                'finish_time', 'bonus', 'enabled', 'image_key'},
    'reward': {'name', 'cost', 'image', 'image_key', 'active'},
}
KEY = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,159}$')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


async def full_state(store):
    """Use the authoritative serializer without saving or changing the live store."""
    class Capture:
        async def async_save(self, value):
            self.value = deepcopy(value)
    shadow = copy(store)
    # The serializer may grow normalization later; isolate all serializable state.
    for name in ('children', 'tasks', 'items', 'categories', 'purchases', 'ui_colors',
                 'notify_services', 'notify_service_settings'):
        setattr(shadow, name, deepcopy(getattr(store, name)))
    shadow.workflow = copy(store.workflow)
    shadow.workflow.store = shadow
    shadow.workflow.data = deepcopy(store.workflow.data)
    shadow._store = Capture()
    await shadow.async_save()
    return shadow._store.value


def _key(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError('invalid_import_key')
    return value


def _list(value):
    if not isinstance(value, list):
        raise ValueError('expected_list')
    return value


def _boolean(value):
    if not isinstance(value, bool):
        raise ValueError('expected_boolean')
    return value


class CatalogImporter:
    """private_store(key) must return an HA Store outside the web root."""

    def __init__(self, store, private_store):
        self.store = store
        self.private_store = private_store

    def _receipt(self, receipt_id):
        try:
            if str(UUID(receipt_id)) != receipt_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ValueError('invalid_preview_receipt') from None
        return self.private_store('chores4kids_catalog_receipt_' + receipt_id)

    async def fingerprint(self):
        return digest({'memory': await full_state(self.store),
                       'disk': await self.store._store.async_load()})

    def plan(self, manifest):
        if not isinstance(manifest, dict) or set(manifest) - {'version', 'catalog_version', 'records', 'mappings', 'confirm_create'}:
            raise ValueError('invalid_manifest')
        if type(manifest.get('version')) is not int or manifest['version'] != 1 or manifest.get('catalog_version') != CATALOG_VERSION:
            raise ValueError('unsupported_manifest_version')
        records = _list(manifest.get('records'))
        if not records or len(records) > 500:
            raise ValueError('invalid_record_count')
        mappings = manifest.get('mappings', {})
        confirmed = _list(manifest.get('confirm_create', []))
        if not isinstance(mappings, dict) or any(not isinstance(v, str) for v in mappings.values()):
            raise ValueError('invalid_mappings')
        stock = load_catalog()
        stock_kinds = {r['catalog_key']: r['kind'] for r in stock['records']}
        registry = self.store.workflow.data.get('catalog_imports', {})
        collections = {'definition': self.store.workflow.data['definitions'],
                       'routine': self.store.workflow.data['routines'],
                       'category': {c.id: asdict(c) for c in self.store.categories},
                       'reward': {i.id: {('name' if k == 'title' else 'cost' if k == 'price' else k): v
                                         for k, v in asdict(i).items()} for i in self.store.items}}
        keys, targets, refs, catalog_refs, planned = set(), set(), {}, {}, []
        for record in records:
            if not isinstance(record, dict) or set(record) - {'import_key', 'catalog_key', 'kind', 'config', 'managed_fields'}:
                raise ValueError('invalid_record')
            key, catalog_key = _key(record.get('import_key')), _key(record.get('catalog_key'))
            kind = record.get('kind')
            if stock_kinds.get(catalog_key) != kind:
                raise ValueError('unknown_catalog_key_or_kind')
            if key in keys:
                raise ValueError('duplicate_import_key')
            keys.add(key)
            config = deepcopy(record.get('config'))
            managed = _list(record.get('managed_fields'))
            if not isinstance(config, dict) or set(config) - FIELDS[kind] or len(set(managed)) != len(managed) or set(managed) - set(config):
                raise ValueError('invalid_managed_fields_or_config')
            if 'link_return_id' in config:
                if 'linked_return_id' in config:
                    raise ValueError('duplicate_linked_return_field')
                config['linked_return_id'] = config.pop('link_return_id')
                managed = ['linked_return_id' if f == 'link_return_id' else f for f in managed]
            old_import = registry.get(key)
            if old_import and (old_import['kind'] != kind or old_import['catalog_key'] != catalog_key):
                raise ValueError('import_key_conflict')
            identifier = (old_import or {}).get('id') or mappings.get(key) or str(uuid5(NAMESPACE_URL, 'chores4kids/catalog/v1/' + key))
            if old_import and key in mappings and mappings[key] != identifier:
                raise ValueError('mapping_conflict')
            old = collections[kind].get(identifier)
            if old_import and old is None or key in mappings and old is None:
                raise ValueError('mapped_entry_missing')
            if old and not old_import and key not in mappings:
                raise ValueError('target_id_collision')
            if old and old.get('deleted_at'):
                raise ValueError('target_deleted')
            if any(v['kind'] == kind and v['id'] == identifier and k != key for k, v in registry.items()):
                raise ValueError('target_already_imported')
            if (kind, identifier) in targets:
                raise ValueError('duplicate_target')
            targets.add((kind, identifier))
            refs[key] = (kind, identifier)
            catalog_refs.setdefault(catalog_key, []).append((kind, identifier))
            planned.append(dict(import_key=key, catalog_key=catalog_key, kind=kind, id=identifier,
                                config=config, managed_fields=managed, old=old, previous=old_import))
        if set(mappings) - keys or set(confirmed) - keys:
            raise ValueError('unknown_resolution_key')

        def resolve(key, kind):
            if key is None:
                return None
            found = refs.get(key, catalog_refs.get(key))
            if found is None:
                candidates = [v for k, v in registry.items() if k == key or v['catalog_key'] == key]
                found = [(v['kind'], v['id']) for v in candidates]
            if isinstance(found, list):
                if len(found) != 1:
                    raise ValueError('ambiguous_or_missing_catalog_reference')
                found = found[0]
            if not found or found[0] != kind:
                raise ValueError('invalid_catalog_reference')
            return found[1]

        operations, blocked = [], False
        for entry in planned:
            kind, old, config = entry['kind'], entry['old'], entry['config']
            if 'categories' in config:
                config['categories'] = [resolve(k, 'category') for k in _list(config['categories'])]
            if 'linked_return_id' in config:
                config['linked_return_id'] = resolve(config['linked_return_id'], 'definition')
            if 'steps' in config:
                for step in _list(config['steps']):
                    if not isinstance(step, dict) or set(step) - {'id', 'title', 'points', 'chore_key', 'duration_minutes'}:
                        raise ValueError('invalid_step')
                    step['chore_id'] = resolve(step.pop('chore_key', None), 'definition')
            effective = deepcopy(old or {})
            preserved, changed = [], []
            for field in entry['managed_fields']:
                previous = entry['previous']
                if previous and field in previous['last_values'] and effective.get(field) != previous['last_values'][field]:
                    preserved.append(field)
                    continue
                if effective.get(field) != config[field]:
                    changed.append(field)
                effective[field] = deepcopy(config[field])
            self._validate(kind, effective)
            namefield = 'name' if kind in ('category', 'reward') else 'title'
            name = effective[namefield].strip().casefold()
            duplicates = [i for i, v in collections[kind].items() if i != entry['id'] and v[namefield].strip().casefold() == name]
            # Existing reward names vary by household; require an explicit decision
            # before introducing another price list alongside the current one.
            if kind == 'reward' and not old:
                duplicates += list(collections['reward'])
            # Legacy tasks are candidates too; never silently replace them.
            if kind == 'definition':
                duplicates += [t.id for t in self.store.tasks if t.title.strip().casefold() == name]
            duplicates += [e['id'] for e in planned if e is not entry and e['kind'] == kind and
                           e['config'].get(namefield, '').strip().casefold() == name]
            # AM/PM dog feeds intentionally share a child-friendly title, but
            # remain separate, independently scheduled/rotating definitions.
            if kind == 'definition' and entry['catalog_key'] == 'chore.dog-feed':
                prefix, _, period = entry['import_key'].rpartition('/')
                sibling_key = prefix + '/' + ('pm' if period == 'am' else 'am')
                if period in ('am', 'pm'):
                    def sibling_time(candidate):
                        previous = candidate.get('previous')
                        old = candidate.get('old') or {}
                        if previous and 'schedule' in previous['last_values'] and old.get('schedule') != previous['last_values']['schedule']:
                            return old.get('schedule', {}).get('due_time')
                        return candidate['config'].get('schedule', old.get('schedule', {})).get('due_time')
                    siblings = [e for e in planned if e['import_key'] == sibling_key and
                                e['catalog_key'] == entry['catalog_key'] and
                                sibling_time(e) != effective.get('schedule', {}).get('due_time')]
                    siblings += [dict(id=v['id']) for key, v in registry.items() if key == sibling_key and
                                 not any(e['import_key'] == key for e in planned) and
                                 v['kind'] == kind and v['catalog_key'] == entry['catalog_key'] and
                                 collections[kind].get(v['id'], {}).get('schedule', {}).get('due_time') != effective.get('schedule', {}).get('due_time')]
                    duplicates = [identifier for identifier in duplicates if identifier not in {sibling['id'] for sibling in siblings}]
            unresolved = not old and bool(duplicates) and entry['import_key'] not in confirmed
            blocked |= unresolved
            entry['effective'] = effective
            entry['changed_fields'] = changed
            entry['preserved_fields'] = preserved
            operations.append({**{k: entry[k] for k in ('import_key', 'catalog_key', 'kind', 'id')},
                               'action': 'create' if old is None else ('update' if changed else 'unchanged'),
                               'changed_fields': changed, 'preserved_fields': preserved,
                               'changes': {field: {'before': deepcopy((old or {}).get(field)), 'after': deepcopy(effective[field])} for field in changed},
                               'duplicate_candidates': sorted(set(duplicates)), 'needs_resolution': unresolved})
        definitions = dict(collections['definition'])
        definitions.update({e['id']: e['effective'] for e in planned if e['kind'] == 'definition'})
        categories = set(collections['category']) | {e['id'] for e in planned if e['kind'] == 'category'}
        for entry in planned:
            value = entry['effective']
            if entry['kind'] == 'definition':
                if any(c not in categories for c in value.get('categories', [])):
                    raise ValueError('invalid_categories')
                linked = value.get('linked_return_id')
                if linked:
                    target = definitions.get(linked)
                    if not value.get('manual') or linked == entry['id'] or not target or not target.get('manual') or target.get('deleted_at') or target.get('linked_return_id'):
                        raise ValueError('invalid_linked_return')
            if entry['kind'] == 'routine' and any(s.get('chore_id') and (s['chore_id'] not in definitions or definitions[s['chore_id']].get('deleted_at')) for s in value['steps']):
                raise ValueError('invalid_routine_chore_reference')
        return planned, {'version': 1, 'can_apply': not blocked, 'operations': operations,
                         'creates': sum(o['action'] == 'create' for o in operations),
                         'updates': sum(o['action'] == 'update' for o in operations),
                         'resolved_ids': {e['import_key']: e['id'] for e in planned}}

    def _validate(self, kind, value):
        if kind == 'category':
            text(value['name'])
            if not re.fullmatch(r'(#[0-9a-fA-F]{6})?', value.get('color', '')):
                raise ValueError('invalid_color')
            return
        if kind == 'reward':
            text(value['name'])
            integer(value['cost'])
            _boolean(value.get('active', False))
            if value.get('image_key') and value['image_key'] not in ASSET_KEYS:
                raise ValueError('invalid_image_key')
            if value.get('image', '') and not re.fullmatch(r'/local/chores4kids-assets/[a-z-]+\.svg', value['image']):
                raise ValueError('unsafe_reward_image')
            return
        text(value['title'])
        _boolean(value['enabled'])
        if value.get('image_key') and value['image_key'] not in ASSET_KEYS:
            raise ValueError('invalid_image_key')
        people = _list(value['assignees'] if kind == 'definition' else value['people'])
        if len(set(people)) != len(people):
            raise ValueError('duplicate_people')
        for person in people:
            self.store.workflow.child(person)
        if kind == 'definition':
            integer(value['points'])
            schedule = self.store.workflow.schedule(value['schedule'])
            _boolean(value.get('manual', False))
            if value.get('manual') and schedule.get('repeat_after_approval'):
                raise ValueError('repeat_after_approval_excludes_manual')
            if any(not isinstance(c, str) for c in _list(value.get('categories', []))):
                raise ValueError('invalid_categories')
            if value.get('assistance', 'independent') not in ('independent', 'ask_parent', 'with_parent', 'parent_only'):
                raise ValueError('invalid_assistance')
            rotation = value.get('rotation')
            if rotation:
                if people:
                    raise ValueError('rotation_excludes_assignees')
                if not isinstance(rotation, dict) or set(rotation) != {'mode', 'people', 'anchor', 'first_index'} or rotation['mode'] not in ('daily', 'weekly', 'occurrence'):
                    raise ValueError('invalid_rotation')
                rp = _list(rotation['people'])
                if not rp or len(set(rp)) != len(rp):
                    raise ValueError('invalid_rotation_people')
                for person in rp:
                    self.store.workflow.child(person)
                date.fromisoformat(rotation['anchor'])
                integer(rotation['first_index'], 0, len(rp) - 1)
            return
        if not people:
            raise ValueError('routine_requires_people')
        if clock(value['start_time']) >= clock(value['finish_time']):
            raise ValueError('invalid_routine_times')
        days = _list(value['weekdays'])
        if not days or len(set(days)) != len(days):
            raise ValueError('invalid_weekdays')
        for day in days:
            integer(day, 0, 6)
        integer(value['bonus'], 1)
        steps = _list(value['steps'])
        if not steps or len(steps) > 100 or len({s['id'] for s in steps}) != len(steps):
            raise ValueError('invalid_steps')
        for step in steps:
            text(step['id'])
            text(step['title'])
            integer(step['points'])
            integer(step.get('duration_minutes', 0), 0, 1440)

    async def preview(self, manifest, actor_id):
        async with self.store.workflow_lock.held():
            _, report = self.plan(deepcopy(manifest))
            receipt_id = str(uuid4())
            created = self.store.workflow.now().astimezone(timezone.utc)
            receipt = dict(id=receipt_id, manifest=deepcopy(manifest), manifest_digest=digest(manifest),
                           fingerprint=await self.fingerprint(), actor_id=actor_id, report=report,
                           created_at=created.isoformat(), expires_at=(created + timedelta(minutes=30)).isoformat())
            receipt['binding'] = digest([receipt['manifest_digest'], receipt['fingerprint'], report,
                                         receipt['created_at'], receipt['expires_at']])
            private = self._receipt(receipt_id)
            await private.async_save(receipt)
            if await private.async_load() != receipt:
                raise ValueError('preview_readback_failed')
            return dict(report, receipt_id=receipt_id, digest=receipt['binding'],
                        created_at=receipt['created_at'], expires_at=receipt['expires_at'])

    async def apply(self, receipt_id, binding, confirm, actor_id):
        if confirm is not True:
            raise ValueError('explicit_confirmation_required')
        async with self.store.workflow_lock.held():
            receipt = await self._receipt(receipt_id).async_load()
            if not receipt or receipt['actor_id'] != actor_id or receipt['binding'] != binding:
                raise ValueError('invalid_preview_receipt')
            if digest(receipt['manifest']) != receipt['manifest_digest'] or digest([receipt['manifest_digest'], receipt['fingerprint'], receipt['report'], receipt['created_at'], receipt['expires_at']]) != binding:
                raise ValueError('preview_integrity_failed')
            applied = self.store.workflow.data.get('catalog_import_receipts', {}).get(receipt_id)
            if applied:
                return deepcopy(applied)
            if self.store.workflow.now().astimezone(timezone.utc) >= datetime.fromisoformat(receipt['expires_at']):
                raise ValueError('preview_expired_preview_again')
            if await self.fingerprint() != receipt['fingerprint']:
                raise ValueError('storage_changed_preview_again')
            planned, report = self.plan(receipt['manifest'])
            if not report['can_apply'] or report != receipt['report']:
                raise ValueError('unresolved_duplicates_preview_again')
            backup_id = str(uuid4())
            backup = {'id': backup_id, 'data': await full_state(self.store),
                      'persisted': deepcopy(await self.store._store.async_load()),
                      'balances': {c.id: asdict(c) for c in self.store.children}}
            backup['checksum'] = digest(backup)
            private = self.private_store('chores4kids_catalog_backup_' + backup_id)
            await private.async_save(backup)
            if await private.async_load() != backup:
                raise ValueError('backup_readback_failed')
            before = deepcopy((self.store.children, self.store.tasks, self.store.items,
                               self.store.categories, self.store.workflow.data, self.store.purchases))
            try:
                for entry in planned:
                    self._write(entry)
                result = dict(report, receipt_id=receipt_id, digest=binding, applied=True,
                              backup_id=backup_id)
                self.store.workflow.data.setdefault('catalog_import_receipts', {})[receipt_id] = deepcopy(result)
                await self.store.async_save()
            except BaseException:
                (self.store.children, self.store.tasks, self.store.items, self.store.categories,
                 self.store.workflow.data, self.store.purchases) = before
                raise
            return result

    def _write(self, entry):
        from .storage import Category, ShopItem
        kind, identifier, effective = entry['kind'], entry['id'], deepcopy(entry['effective'])
        old = entry['old']
        if kind in ('category', 'reward'):
            collection = self.store.categories if kind == 'category' else self.store.items
            if old:
                target = next(i for i in collection if i.id == identifier)
                for field in entry['changed_fields']:
                    attr = {'name': 'title', 'cost': 'price'}.get(field, field) if kind == 'reward' else field
                    setattr(target, attr, effective[field])
            else:
                cls = Category if kind == 'category' else ShopItem
                values = deepcopy(effective)
                if kind == 'reward':
                    values['title'], values['price'] = values.pop('name'), values.pop('cost')
                    values.setdefault('active', False)
                collection.append(cls(id=identifier, **values))
        else:
            effective.update(id=identifier, revision=(old or {}).get('revision', 0) + bool(entry['changed_fields'] or old is None))
            if kind == 'definition':
                effective['schedule'] = self.store.workflow.schedule(effective['schedule'])
                owners = effective['assignees']
                effective['assignee'] = owners[0] if len(owners) == 1 else None
                if not old or any(f in entry['changed_fields'] for f in ('schedule', 'assignees', 'manual', 'rotation')):
                    day = self.store.workflow.next_day(effective['schedule'], self.store.workflow.now().date() - timedelta(days=1))
                    due = day.isoformat() if day and not effective.get('manual') else None
                    effective['assignment_cursors'] = ({'rotation': due} if effective.get('rotation') else
                        {self.store.workflow.assignment_key(p): due for p in owners or [None]})
                    effective['next_due'] = due
                if effective.get('rotation'):
                    effective.setdefault('rotation_counter', 0)
            collection = 'definitions' if kind == 'definition' else 'routines'
            self.store.workflow.data[collection][identifier] = effective
        previous = entry['previous'] or {}
        baseline = deepcopy(previous.get('last_values', {}))
        for field in entry['managed_fields']:
            if field not in entry['preserved_fields']:
                baseline[field] = deepcopy(effective[field])
        self.store.workflow.data.setdefault('catalog_imports', {})[entry['import_key']] = dict(
            id=identifier, kind=kind, catalog_key=entry['catalog_key'],
            catalog_version=CATALOG_VERSION, managed_fields=entry['managed_fields'], last_values=baseline)
