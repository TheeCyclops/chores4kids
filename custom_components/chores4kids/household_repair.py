"""One-time, backed-up repair for the household dashboard's imported setup."""
from copy import deepcopy
from datetime import date, datetime
from hashlib import sha256
import json

from homeassistant.helpers.storage import Store


REPAIR_ID = 'child_friendly_today_v1'
ROUTINE_TITLES = {'routine.morning': 'Wakeup routine',
                  'routine.afterschool': 'After school', 'routine.bedtime': 'Bedtime'}
# Explicitly requested labels for this household fork, matched by provenance, not text.
PET_TITLES = {'chore.dog-feed': 'Feed Baxter', 'chore.cat-food': 'Feed Loki and Leo'}


async def repair_household(store, persisted, private_store=None):
    """No accounting writes; fail closed unless the complete backup reads back."""
    workflow = store.workflow
    if not workflow.data.get('active') or REPAIR_ID in workflow.data.get('repairs', {}):
        return False
    async with store.workflow_lock.held():
        if REPAIR_ID in workflow.data.get('repairs', {}):
            return False
        before = deepcopy(workflow.data)
        proposed = deepcopy(before)
        now = workflow.now()
        counts = {}
        for definition in sorted(proposed['definitions'].values(), key=lambda item: item['id']):
            rotation = definition.get('rotation')
            if not definition.get('enabled') or definition.get('deleted_at') or not rotation:
                continue
            people = rotation['people']
            if not people:
                continue
            loads = counts.setdefault(rotation['mode'], {})
            owner = min(people, key=lambda person: (loads.get(person, 0), person))
            loads[owner] = loads.get(owner, 0) + 1
            offset = definition.get('rotation_counter', 0)
            if rotation['mode'] == 'occurrence' and any(job['definition_id'] == definition['id'] and job['status'] in ('open', 'blocked') and not workflow.personal_occurrence(job) for job in proposed['occurrences'].values()):
                offset = max(0, offset - 1)
            if rotation['mode'] != 'occurrence':
                outstanding = [job for job in proposed['occurrences'].values() if job['definition_id'] == definition['id'] and job['status'] in ('open', 'blocked') and not workflow.personal_occurrence(job) and not workflow.occurrence_expired(job)]
                reference = (datetime.fromisoformat(outstanding[0].get('scheduled_due', outstanding[0]['due'])).astimezone(now.tzinfo).date()
                             if outstanding else now.date())
                offset = (reference - date.fromisoformat(rotation['anchor'])).days
                if rotation['mode'] == 'weekly':
                    offset //= 7
            rotation['first_index'] = (people.index(owner) - offset) % len(people)
            definition['revision'] = definition.get('revision', 0) + 1
            for job in proposed['occurrences'].values():
                if job['definition_id'] != definition['id'] or job['status'] not in ('open', 'blocked') or workflow.personal_occurrence(job):
                    continue
                turn = definition.get('rotation_counter', 0)
                if rotation['mode'] != 'occurrence':
                    turn = (datetime.fromisoformat(job.get('scheduled_due', job['due'])).astimezone(now.tzinfo).date() - date.fromisoformat(rotation['anchor'])).days
                    if rotation['mode'] == 'weekly':
                        turn //= 7
                else:
                    # Current occurrences have already consumed their creation turn.
                    turn = max(0, turn - 1)
                assigned = people[(rotation['first_index'] + turn) % len(people)]
                job.update(assignee=assigned, original_assignee=assigned, revision=job.get('revision', 0) + 1)
        provenance = {}
        for entry in proposed.get('catalog_imports', {}).values():
            provenance.setdefault((entry['kind'], entry['id']), set()).add(entry['catalog_key'])
        conflicts = []
        for (kind, identifier), keys in provenance.items():
            labels = {ROUTINE_TITLES[key] for key in keys if key in ROUTINE_TITLES} if kind == 'routine' else {PET_TITLES[key] for key in keys if key in PET_TITLES} if kind == 'definition' else set()
            if len(labels) > 1:
                conflicts.append(identifier)
                continue  # Never guess or merge records with conflicting provenance.
            if not labels:
                continue
            record = proposed['routines' if kind == 'routine' else 'definitions'].get(identifier)
            if not record or record.get('deleted_at'):
                continue
            record['title'] = next(iter(labels))
            record['revision'] = record.get('revision', 0) + 1
            if kind == 'definition':
                record['image_key'] = 'dog' if 'chore.dog-feed' in keys else 'cat'
                for job in proposed['occurrences'].values():
                    if job['definition_id'] == identifier and job['status'] in ('open', 'blocked'):
                        job.update(title=record['title'], image_key=record['image_key'], revision=job.get('revision', 0) + 1)
            else:
                for run in proposed['runs'].values():
                    if run['routine_id'] == identifier and not run['closed'] and datetime.fromisoformat(run['starts_at']).astimezone(now.tzinfo).date() == now.date():
                        run['title'] = record['title']
        backup_key = 'chores4kids_repair_backup_' + REPAIR_ID
        backup = {'repair': REPAIR_ID, 'persisted': deepcopy(persisted), 'workflow': before,
                  'created_at': now.isoformat()}
        backup['checksum'] = sha256(json.dumps(backup, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        private = private_store(backup_key) if private_store else Store(store.hass, 1, backup_key)
        await private.async_save(backup)
        if await private.async_load() != backup:
            raise ValueError('household_repair_backup_readback_failed')
        proposed.setdefault('repairs', {})[REPAIR_ID] = {'at': now.isoformat(), 'backup_key': backup_key,
                                                       'provenance_conflicts': conflicts}
        workflow.data = proposed
        try:
            await store.async_save()
        except BaseException:
            workflow.data = before
            raise
        return True
