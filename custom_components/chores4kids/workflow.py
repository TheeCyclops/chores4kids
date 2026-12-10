"""Versioned chore library and routines; activation never rewrites legacy records."""
from __future__ import annotations

import asyncio
import calendar
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps
import hashlib
import json
import re
from uuid import uuid4

from .reward_requests import RewardRequestsMixin
from .catalog import ASSET_KEYS


class WriteLock:
    """One reentrant lock for nested legacy methods and new accounting writes."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.owner = None

    @asynccontextmanager
    async def held(self):
        owner = asyncio.current_task()
        if self.owner is owner:
            yield
            return
        async with self.lock:
            self.owner = owner
            try:
                yield
            finally:
                self.owner = None


def locked_store_method(method):
    @wraps(method)
    async def guarded(store, *args, **kwargs):
        async with store.workflow_lock.held():
            if store.workflow.data['active'] and method.__name__ in LEGACY_WRITES:
                raise ValueError('legacy_chores_archived_use_workflow')
            before = deepcopy((store.children, store.tasks, store.items, store.purchases, store.categories))
            try:
                return await method(store, *args, **kwargs)
            except BaseException:
                store.children, store.tasks, store.items, store.purchases, store.categories = before
                raise
    return guarded


LEGACY_WRITES = {
    'add_task', 'assign_task', 'set_task_status', 'approve_task', 'delete_task',
    'set_task_repeat', 'set_task_icon', 'update_task', 'set_task_bonus_completed',
    'approve_bonus_task', 'reset_points', 'add_points', 'remove_child', 'clear_shop_history',
}


def integer(value, minimum=0, maximum=100000):
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError('invalid_integer')
    return value


def text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise ValueError('invalid_text')
    return value.strip()


def clock(value):
    if not isinstance(value, str) or len(value) != 5:
        raise ValueError('invalid_time')
    return time.fromisoformat(value)


def instant(value):
    return value.astimezone(timezone.utc)


def parent_metadata(payload, prefix, required=True):
    names = {'dad': 'Dad', 'mom': 'Mom'}
    if not required and 'parent_id' not in payload:
        return {prefix + '_parent_id': None, prefix + '_parent_name': 'Unknown'}
    parent = payload.get('parent_id')
    if not isinstance(parent, str) or parent not in names:
        raise ValueError('invalid_parent_id')
    return {prefix + '_parent_id': parent, prefix + '_parent_name': names[parent]}


def reversal_balance(balance, amount):
    """Provisional policy: spent awards may leave a negative spendable balance."""
    return balance - amount


def advance(day, schedule):
    """Advance from an anchor, preserving month-end intent without date drift."""
    every = schedule['every']
    if schedule['unit'] == 'months':
        month = day.year * 12 + day.month - 1 + every
        anchor = date.fromisoformat(schedule['anchor']).day
        year, month = divmod(month, 12)
        return date(year, month + 1, min(anchor, calendar.monthrange(year, month + 1)[1]))
    return day + timedelta(days=every * (7 if schedule['unit'] == 'weeks' else 1))


class Workflow(RewardRequestsMixin):
    def __init__(self, store):
        self.store = store
        self.data = dict(schema_version=2, active=False, definitions={}, occurrences={},
                         routines={}, runs={}, ledger={}, requests={}, activation=None)

    def now(self):
        from homeassistant.util import dt as dt_util
        return dt_util.now()

    def local(self, day, hhmm):
        from homeassistant.util import dt as dt_util
        zone = getattr(dt_util, 'DEFAULT_TIME_ZONE', self.now().tzinfo)
        value = datetime.combine(day, clock(hhmm), tzinfo=zone)
        # Round trips advance nonexistent spring times; ambiguous times use fold=0.
        return value.astimezone(timezone.utc).astimezone(zone)

    def protected(self):
        return dict(children=[asdict(c) for c in self.store.children],
                    items=[asdict(i) for i in self.store.items],
                    purchases=[asdict(p) for p in self.store.purchases])

    def digest(self):
        return hashlib.sha256(json.dumps(self.protected(), sort_keys=True).encode()).hexdigest()

    def child(self, child_id):
        return self.store._get_child(text(child_id))

    @staticmethod
    def assignment_key(owner):
        return 'anyone' if owner is None else 'child:' + owner

    def upgrade_definition(self, definition):
        """Lazily extend old cursors without recreating or rewriting their jobs."""
        definition.setdefault('assignees', [definition['assignee']] if definition['assignee'] else [])
        definition.setdefault('assignment_cursors', {
            key: definition['next_due'] for key in self.stream_keys(definition)})
        if definition.get('rotation'):
            definition['assignment_cursors'].setdefault('rotation', definition['next_due'])
        self.sync_next_due(definition)

    def sync_next_due(self, definition):
        dates = [definition['assignment_cursors'].get(key) for key in self.stream_keys(definition)]
        definition['next_due'] = min((day for day in dates if day), default=None)

    def stream_keys(self, definition):
        return (['rotation'] if definition.get('rotation') else
                [self.assignment_key(owner) for owner in definition['assignees'] or [None]])

    def rotation(self, raw):
        if raw is None:
            return None
        if not isinstance(raw, dict) or raw.get('mode') not in ('daily', 'weekly', 'occurrence'):
            raise ValueError('invalid_rotation')
        people = raw.get('people')
        if not isinstance(people, list) or not people:
            raise ValueError('invalid_rotation_people')
        for person in people:
            if not isinstance(person, str) or person != person.strip():
                raise ValueError('invalid_rotation_people')
            self.child(person)
        if len(set(people)) != len(people):
            raise ValueError('duplicate_rotation_people')
        anchor = raw.get('anchor')
        if not isinstance(anchor, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', anchor):
            raise ValueError('invalid_rotation_anchor')
        return dict(mode=raw['mode'], people=list(people), anchor=date.fromisoformat(anchor).isoformat(),
                    first_index=integer(raw.get('first_index', 0), 0, len(people) - 1))

    def rotation_owner(self, definition, day):
        rotation = definition['rotation']
        offset = definition.get('rotation_counter', 0)
        if rotation['mode'] != 'occurrence':
            offset = (day - date.fromisoformat(rotation['anchor'])).days
            if rotation['mode'] == 'weekly':
                offset //= 7
        return rotation['people'][(rotation['first_index'] + offset) % len(rotation['people'])]

    def visual_metadata(self, payload, fallback=None):
        fallback = fallback or {}
        result = {}
        key = payload.get('image_key', fallback.get('image_key'))
        if 'image' in payload:
            value = payload['image']
            if not isinstance(value, str):
                raise ValueError('invalid_image')
            match = re.fullmatch(r'(?:/local/chores4kids-assets/)?([a-z0-9-]+)\.svg', value)
            if not match or 'image_key' in payload and key != match[1]:
                raise ValueError('invalid_image')
            key = match[1]
        # Empty is the editor's Automatic selection, not a bundled filename.
        if key == '':
            key = None
        if key is not None:
            if not isinstance(key, str) or not re.fullmatch(r'[a-z0-9-]+', key) or key not in ASSET_KEYS:
                raise ValueError('invalid_image_key')
            result['image_key'] = key
        assistance = payload.get('assistance', fallback.get('assistance', 'independent'))
        if assistance not in ('independent', 'ask_parent', 'with_parent', 'parent_only'):
            raise ValueError('invalid_assistance')
        result['assistance'] = assistance
        return result

    def create_occurrence(self, definition, owner, key, opens, due, **extra):
        identifier = str(uuid4())
        job = dict(id=identifier, definition_id=definition['id'], title=definition['title'],
                   description=definition.get('description', ''), points=definition['points'],
                   assignee=owner, original_assignee=owner, assignment_key=key,
                   opens_at=opens.isoformat(), due=due.isoformat(), status='open',
                   completed_by=None, submitted_at=None, revision=1,
                   **self.visual_metadata(definition))
        job.update(extra)
        job['scheduled_due'] = due.isoformat()
        job['personal'] = key.startswith('child:') and not definition.get('rotation')
        job['expires_at'] = (self.window_end(definition, due.astimezone(self.now().tzinfo).date()).isoformat()
                             if self.calendar_rollover(definition) and not job.get('manual') else None)
        if definition['schedule'].get('repeat_after_approval'):
            job['repeat_after_approval'] = True
        self.data['occurrences'][identifier] = job
        if definition.get('rotation') and definition['rotation']['mode'] == 'occurrence':
            definition['rotation_counter'] = definition.get('rotation_counter', 0) + 1
        return job

    @staticmethod
    def calendar_rollover(definition):
        schedule = definition['schedule']
        return (schedule['basis'] == 'calendar' and not schedule['once'] and
                not schedule.get('repeat_after_approval') and not definition.get('manual'))

    def window_end(self, definition, day):
        schedule = definition['schedule']
        if schedule['unit'] == 'days' and schedule['every'] == 1:
            end = day + timedelta(days=1)
        else:
            end = self.next_day(schedule, day) - timedelta(days=schedule['lead_days'])
        return self.local(end, '00:00')

    def opening(self, definition, day):
        schedule = definition['schedule']
        lead = 0 if schedule['unit'] == 'days' and schedule['every'] == 1 else schedule['lead_days']
        return self.local(day - timedelta(days=lead), '00:00')

    def occurrence_start(self, occurrence):
        start = datetime.fromisoformat(occurrence['opens_at'])
        definition = self.data['definitions'][occurrence['definition_id']]
        if (self.calendar_rollover(definition) and not occurrence.get('manual') and
                not occurrence.get('repeat_after_approval')):
            schedule = definition['schedule']
            if schedule['unit'] == 'days' and schedule['every'] == 1:
                day = datetime.fromisoformat(occurrence.get('scheduled_due', occurrence['due'])).astimezone(self.now().tzinfo).date()
                start = max(start, self.local(day, '00:00'))
        return start

    def occurrence_end(self, occurrence):
        if 'expires_at' in occurrence:
            return datetime.fromisoformat(occurrence['expires_at']) if occurrence['expires_at'] else None
        definition = self.data['definitions'][occurrence['definition_id']]
        if occurrence.get('manual') or occurrence.get('repeat_after_approval') or not self.calendar_rollover(definition):
            return None
        day = datetime.fromisoformat(occurrence.get('scheduled_due', occurrence['due'])).astimezone(self.now().tzinfo).date()
        return self.window_end(definition, day)

    def occurrence_expired(self, occurrence):
        end = self.occurrence_end(occurrence)
        return end is not None and instant(self.now()) >= instant(end)

    def personal_occurrence(self, occurrence):
        if 'personal' in occurrence:
            return occurrence['personal']
        definition = self.data['definitions'][occurrence['definition_id']]
        if 'assignment_key' in occurrence:
            return occurrence['assignment_key'].startswith('child:')
        return (not definition.get('rotation') and
                occurrence['original_assignee'] is not None)

    def takeover_available(self, occurrence):
        return (occurrence['assignee'] is not None and not self.personal_occurrence(occurrence) and
                instant(self.now()) > instant(datetime.fromisoformat(occurrence['due'])) + timedelta(minutes=15))

    def chore_assignees(self, payload, old):
        def validate(owner):
            if not isinstance(owner, str) or not owner or owner != owner.strip():
                raise ValueError('invalid_assignee')
            self.child(owner)
            return owner

        if 'assignees' in payload:
            owners = payload['assignees']
            if not isinstance(owners, list):
                raise ValueError('invalid_assignees')
            owners = [validate(owner) for owner in owners]
            if len(set(owners)) != len(owners):
                raise ValueError('duplicate_assignees')
            projection = owners[0] if len(owners) == 1 else None
            if 'assignee' in payload and payload['assignee'] != projection:
                raise ValueError('conflicting_assignees')
            return owners
        if old and len(old['assignees']) > 1:
            if payload.get('assignee') is not None:
                raise ValueError('multi_assignee_requires_assignees')
            return list(old['assignees'])
        owner = payload.get('assignee')
        return [] if owner is None else [validate(owner)]

    def schedule(self, raw):
        if not isinstance(raw, dict):
            raise ValueError('invalid_schedule')
        result = dict(basis=raw.get('basis', 'calendar'), unit=raw.get('unit', 'days'),
                      every=integer(raw.get('every', 1), 1, 1200),
                      anchor=date.fromisoformat(raw['anchor']).isoformat(),
                      due_time=clock(raw['due_time']).strftime('%H:%M'),
                      lead_days=integer(raw.get('lead_days', 0), 0, 3650),
                      weekdays=raw.get('weekdays', []), once=raw.get('once', False))
        repeat = raw.get('repeat_after_approval', False)
        if result['basis'] not in ('calendar', 'completion') or result['unit'] not in ('days', 'weeks', 'months'):
            raise ValueError('invalid_schedule')
        if (not isinstance(result['once'], bool) or not isinstance(result['weekdays'], list) or
                not isinstance(repeat, bool)):
            raise ValueError('invalid_schedule')
        if result['once'] and repeat:
            raise ValueError('repeat_after_approval_excludes_once')
        if repeat:
            result['repeat_after_approval'] = True
        result['weekdays'] = sorted(set(integer(v, 0, 6) for v in result['weekdays']))
        if result['weekdays'] and (result['basis'] != 'calendar' or result['unit'] != 'weeks' or result['every'] != 1):
            raise ValueError('weekdays_require_weekly_calendar')
        return result

    def next_day(self, schedule, after=None, completion=None):
        day = date.fromisoformat(schedule['anchor'])
        if completion is not None and schedule['basis'] == 'completion':
            # Completion intervals anchor months to the actual completion day.
            interval = dict(schedule, anchor=completion.isoformat())
            return advance(completion, interval)
        if after is None:
            if schedule['weekdays']:
                while day.weekday() not in schedule['weekdays']:
                    day += timedelta(days=1)
            return day
        if schedule['once']:
            return day if day > after else None
        if schedule['weekdays']:
            day = max(day, after + timedelta(days=1))
            while day.weekday() not in schedule['weekdays']:
                day += timedelta(days=1)
            return day
        if schedule['unit'] == 'months':
            months = (after.year - day.year) * 12 + after.month - day.month
            steps = max(0, months // schedule['every'])
            candidate = advance(day, dict(schedule, every=steps * schedule['every']))
            return advance(candidate, schedule) if candidate <= after else candidate
        interval = schedule['every'] * (7 if schedule['unit'] == 'weeks' else 1)
        steps = max(0, (after - day).days // interval + 1)
        return day + timedelta(days=steps * interval)

    def latest_day(self, schedule, through):
        """Find the last scheduled date without replaying missed intervals."""
        if schedule['weekdays']:
            day = through
            while day.weekday() not in schedule['weekdays']:
                day -= timedelta(days=1)
        else:
            following = self.next_day(schedule, through)
            day = advance(following, dict(schedule, every=-schedule['every']))
        return day if day >= self.next_day(schedule) else None

    def unapproved_day(self, definition, key, day):
        """Schedule edits must not recreate an already approved ordinary due day."""
        if definition['schedule'].get('repeat_after_approval'):
            return day
        approved = {datetime.fromisoformat(o['due']).astimezone(self.now().tzinfo).date()
                    for o in self.data['occurrences'].values()
                    if o['definition_id'] == definition['id'] and o['status'] == 'approved' and
                    (key == 'rotation' or o.get('assignment_key', self.assignment_key(o['original_assignee'])) == key)}
        while day is not None and day in approved:
            day = self.next_day(definition['schedule'], day)
        return day

    def with_affected_occurrences(self, record, cancelled=()):
        """Public response convenience, never embedded in authoritative records."""
        result = self.occurrence_snapshot(record) if 'definition_id' in record else deepcopy(record)
        identifier = record.get('definition_id', record['id'])
        result['affected_occurrences'] = [self.occurrence_snapshot(o) for o in self.data['occurrences'].values()
            if o['definition_id'] == identifier and o['status'] in ('open', 'awaiting_approval', 'expired')]
        result['affected_occurrences'].extend(self.occurrence_snapshot(o) for o in cancelled
            if o['definition_id'] == identifier and o['status'] == 'cancelled')
        return result

    def occurrence_snapshot(self, job):
        occurrence = deepcopy(job)
        now = self.now()
        end = self.occurrence_end(occurrence)
        personal = self.personal_occurrence(occurrence)
        occurrence.setdefault('assignment_key', 'rotation' if
            self.data['definitions'][occurrence['definition_id']].get('rotation') else
            self.assignment_key(occurrence['original_assignee']))
        expired = occurrence['status'] == 'expired' or (occurrence['status'] in ('open', 'blocked') and
                                                       self.occurrence_expired(occurrence))
        if expired:
            occurrence['status'] = 'expired'
        takeover = self.takeover_available(occurrence) and occurrence['status'] == 'open' and not expired
        due = instant(datetime.fromisoformat(occurrence['due']))
        start = self.occurrence_start(occurrence).isoformat()
        occurrence.update(opens_at=start, occurrence_window_start=start,
            occurrence_window_end=end.isoformat() if end else None,
            due_window_start=(due - timedelta(minutes=15)).isoformat(),
            due_window_end=(due + timedelta(minutes=15)).isoformat(), expires_at=end.isoformat() if end else None,
            personal=personal, personal_assignment=personal, expired=expired,
            takeover_at=(due + timedelta(minutes=15)).isoformat()
                if not personal and occurrence['assignee'] is not None else None,
            takeover_available=takeover,
            is_takeover=bool(occurrence.get('completed_by') and occurrence['assignee'] is not None and
                             occurrence['completed_by'] != occurrence['assignee']),
            available_to_anyone=occurrence['assignee'] is None or takeover,
            overdue=instant(now) > instant(datetime.fromisoformat(occurrence['due'])))
        return occurrence

    @staticmethod
    def untouched_repeat_successor(job):
        # Only this feature's own cancel/reopen cycles may change an untouched job.
        return (job['status'] == 'open' and
                job['revision'] == 1 + 2 * len(job.get('repeat_undo_cancellations', [])) and
                not any(job.get(field) for field in
                        ('completed_by', 'submitted_at', 'rejections', 'approvals', 'undos')))

    def award(self, key, child_id, points, kind, actor=None):
        if key in self.data['ledger']:
            return
        child = self.child(child_id)
        before = child.points
        self.store._add_earned_points(child, points)
        self.data['ledger'][key] = dict(child_id=child_id, points=points, kind=kind,
            before=before, after=child.points, actor=actor, at=self.now().isoformat(),
            earned_effects={name: points for name in ('lifetime_earned', 'monthly_earned', 'weekly_earned')},
            earned_month=child.last_earned_month, earned_week=child.last_earned_week)

    async def execute(self, action, payload):
        """Atomic in memory and persisted in one save; failed saves restore state."""
        async with self.store.workflow_lock.held():
            request = text(payload.get('request_id'))
            fingerprint = hashlib.sha256(json.dumps([action, payload], sort_keys=True).encode()).hexdigest()
            old = self.data['requests'].get(request)
            if old:
                if old['fingerprint'] != fingerprint:
                    raise ValueError('request_id_conflict')
                if action == 'review_reward':
                    await self.store.async_dispatch_reward_actions()
                return deepcopy(old['result'])
            if not self.data['active'] and action != 'activate':
                raise ValueError('workflow_not_active')
            if action not in ACTIONS:
                raise ValueError('unknown_action')
            before = deepcopy(self.data)
            protected = deepcopy((self.store.children, self.store.items,
                                  self.store.purchases, self.store.categories))
            try:
                result = getattr(self, action)(payload)
                if action != 'tick':
                    self.data['requests'][request] = dict(fingerprint=fingerprint, result=deepcopy(result))
                await self.store.async_save()
                response = deepcopy(result)
            except BaseException:
                self.data = before
                self.store.children, self.store.items, self.store.purchases, self.store.categories = protected
                raise
            # Committed approvals must not roll back if an external action fails.
            if action == 'review_reward':
                await self.store.async_dispatch_reward_actions()
            return response

    def activate(self, payload):
        if self.data['active']:
            return {'active': True}
        # Digest is compared to the verified private backup by the activation handler.
        if payload.get('protected_digest') != self.digest() or not payload.get('backup_verified'):
            raise ValueError('verified_backup_required')
        self.data['activation'] = dict(at=self.now().isoformat(), protected=self.protected(),
                                       digest=self.digest(), backup_id=text(payload['backup_id']))
        self.data['active'] = True
        return {'active': True}

    def save_chore(self, payload):
        identifier = payload.get('id') or str(uuid4())
        old = self.data['definitions'].get(identifier)
        if payload.get('id') and not old:
            raise ValueError('chore_not_found')
        if old and old.get('deleted_at'):
            raise ValueError('chore_deleted')
        if old and payload.get('revision') != old['revision']:
            raise ValueError('revision_conflict')
        if old:
            self.upgrade_definition(old)
        owners = self.chore_assignees(payload, old)
        rotation = self.rotation(payload.get('rotation', (old or {}).get('rotation')))
        if rotation and (owners or payload.get('assignee') is not None):
            raise ValueError('rotation_excludes_assignees')
        if not isinstance(payload.get('categories', []), list):
            raise ValueError('invalid_categories')
        definition = dict(id=identifier, title=text(payload['title']),
                          description=str(payload.get('description', ''))[:4000],
                          points=integer(payload.get('points', 1)), assignees=owners,
                          assignee=owners[0] if len(owners) == 1 else None,
                          categories=list(payload.get('categories', [])),
                          schedule=self.schedule(payload['schedule']),
                          enabled=payload.get('enabled', True), revision=(old or {}).get('revision', 0) + 1)
        definition.update(self.visual_metadata(payload, old))
        definition['manual'] = payload.get('manual', (old or {}).get('manual', False))
        if not isinstance(definition['manual'], bool):
            raise ValueError('invalid_manual')
        if definition['manual'] and definition['schedule'].get('repeat_after_approval'):
            raise ValueError('repeat_after_approval_excludes_manual')
        if rotation:
            definition.update(rotation=rotation, rotation_counter=(old or {}).get('rotation_counter', 0))
        linked = payload.get('linked_return_id', (old or {}).get('linked_return_id'))
        if linked is not None:
            target = self.data['definitions'].get(text(linked))
            if (not definition['manual'] or linked == identifier or not target or
                    not target.get('manual') or target.get('deleted_at') or target.get('linked_return_id')):
                raise ValueError('invalid_linked_return')
            definition['linked_return_id'] = linked
        if not isinstance(definition['enabled'], bool) or any(not isinstance(c, str) for c in definition['categories']):
            raise ValueError('invalid_chore')
        cursors = deepcopy(old['assignment_cursors']) if old else {}
        same_schedule = old and definition['schedule'] == self.schedule(old['schedule'])
        keys = set(self.stream_keys(definition))
        # Rebase retired streams too, so reselecting a person uses the new schedule.
        if not same_schedule:
            keys.update(cursors)
        for key in sorted(keys):
            if same_schedule and key in cursors:
                continue
            # Include today on edits without replaying historical backlog.
            after = self.now().date() - timedelta(days=1) if old else None
            next_due = self.next_day(definition['schedule'], after)
            next_due = self.unapproved_day(definition, key, next_due)
            cursors[key] = next_due.isoformat() if next_due else None
        definition['assignment_cursors'] = cursors
        self.sync_next_due(definition)
        self.data['definitions'][identifier] = definition
        self.tick({})
        return self.with_affected_occurrences(definition)

    def activate_chore(self, payload):
        definition = self.data['definitions'].get(text(payload.get('id')))
        if not definition:
            raise ValueError('chore_not_found')
        parent = parent_metadata(payload, 'activated')
        if integer(payload.get('revision'), 1) != definition['revision']:
            raise ValueError('revision_conflict')
        if definition.get('deleted_at'):
            raise ValueError('chore_deleted')
        if not definition.get('manual') or not definition['enabled']:
            raise ValueError('manual_chore_required')
        targets = [definition]
        if definition.get('linked_return_id'):
            target = self.data['definitions'].get(definition['linked_return_id'])
            if not target or target.get('deleted_at'):
                raise ValueError('chore_deleted')
            if not target.get('manual') or not target['enabled'] or target.get('linked_return_id'):
                raise ValueError('invalid_linked_return')
            targets.append(target)
        ids = {target['id'] for target in targets}
        related = set()
        for job in self.data['occurrences'].values():
            if job['definition_id'] in ids:
                related.update((job['id'], job.get('linked_return_id'), job.get('linked_outward_id')))
        if any(job['id'] in related and job['status'] in ('open', 'blocked', 'awaiting_approval')
               for job in self.data['occurrences'].values()):
            raise ValueError('chore_already_outstanding')
        now = self.now()
        owner = None
        if 'child_id' in payload:
            owner = self.child(payload['child_id']).id
        elif definition.get('rotation'):
            owner = self.rotation_owner(definition, now.date())
        elif len(definition['assignees']) == 1:
            owner = definition['assignee']
        elif definition['assignees']:
            raise ValueError('child_id_required')
        jobs = []
        for target in targets:
            key = 'rotation' if target.get('rotation') else self.assignment_key(owner)
            jobs.append(self.create_occurrence(target, owner, key, now,
                self.local(now.date(), target['schedule']['due_time']), manual=True,
                activated_at=now.isoformat(), activated_by=payload.get('actor_id'), **parent))
        if len(jobs) == 2:
            jobs[0]['linked_return_id'] = jobs[1]['id']
            jobs[1].update(linked_outward_id=jobs[0]['id'], blocked_by=jobs[0]['id'], status='blocked')
        return jobs[0]

    def delete_chore(self, payload):
        definition = self.data['definitions'].get(text(payload.get('id')))
        if definition is None:
            raise ValueError('chore_not_found')
        parent = parent_metadata(payload, 'deleted')
        revision = integer(payload.get('revision'), 1)
        if revision != definition['revision']:
            raise ValueError('revision_conflict')
        if definition.get('deleted_at'):
            raise ValueError('chore_deleted')
        definition.update(deleted_at=self.now().isoformat(), deleted_by=payload.get('actor_id'),
                          enabled=False, revision=revision + 1, **parent)
        affected = {o['id'] for o in self.data['occurrences'].values()
                    if o['definition_id'] == definition['id']}
        for occurrence in self.data['occurrences'].values():
            if ((occurrence['id'] in affected or occurrence.get('linked_return_id') in affected or
                 occurrence.get('linked_outward_id') in affected) and occurrence['status'] in ('open', 'blocked')):
                occurrence.update(status='cancelled', revision=occurrence['revision'] + 1)
        return definition

    def require_live_chore(self, occurrence):
        if self.data['definitions'][occurrence['definition_id']].get('deleted_at'):
            raise ValueError('chore_deleted')
        for field in ('linked_return_id', 'linked_outward_id'):
            linked = self.data['occurrences'].get(occurrence.get(field))
            if linked and self.data['definitions'][linked['definition_id']].get('deleted_at'):
                raise ValueError('chore_deleted')

    def edit_occurrence(self, payload):
        occurrence = self.data['occurrences'][payload['id']]
        self.require_live_chore(occurrence)
        if occurrence['status'] != 'open' or self.occurrence_expired(occurrence):
            raise ValueError('occurrence_not_open')
        if payload.get('revision') != occurrence['revision']:
            raise ValueError('revision_conflict')
        if 'assignee' in payload:
            owner = payload['assignee'] or None
            if owner:
                self.child(owner)
            occurrence['assignee'] = owner
        if 'due' in payload:
            due = datetime.fromisoformat(payload['due'])
            if due.tzinfo is None or due < datetime.fromisoformat(occurrence['opens_at']):
                raise ValueError('invalid_due')
            occurrence['due'] = due.isoformat()
        occurrence['revision'] += 1
        return occurrence

    def submit_chore(self, payload):
        occurrence = self.data['occurrences'][payload['id']]
        self.require_live_chore(occurrence)
        completer = self.child(payload['child_id']).id
        now = self.now()
        if occurrence['status'] != 'open' or self.occurrence_expired(occurrence):
            raise ValueError('occurrence_not_open')
        if instant(now) < instant(self.occurrence_start(occurrence)):
            raise ValueError('not_available')
        if occurrence['assignee'] not in (None, completer) and not self.takeover_available(occurrence):
            raise ValueError('reserved_for_assignee')
        occurrence.update(status='awaiting_approval', completed_by=completer,
                          submitted_at=now.isoformat(), revision=occurrence['revision'] + 1)
        linked = self.data['occurrences'].get(occurrence.get('linked_return_id'))
        if linked and linked['status'] == 'blocked':
            self.require_live_chore(linked)
            linked.update(status='open', revision=linked['revision'] + 1)
        return occurrence

    def review_chore(self, payload):
        occurrence = self.data['occurrences'][payload['id']]
        parent = parent_metadata(payload, 'approved' if payload['decision'] == 'approve' else 'reviewed', required=False)
        decision = payload['decision']
        if occurrence['status'] != 'awaiting_approval' or decision not in ('approve', 'reject'):
            raise ValueError('invalid_review')
        if decision == 'reject':
            occurrence.setdefault('rejections', []).append(dict(completed_by=occurrence['completed_by'],
                submitted_at=occurrence['submitted_at'], reviewed_by=payload.get('actor_id'), at=self.now().isoformat(), **parent))
            deleted = self.data['definitions'][occurrence['definition_id']].get('deleted_at')
            for field in ('linked_return_id', 'linked_outward_id'):
                linked = self.data['occurrences'].get(occurrence.get(field))
                if linked and self.data['definitions'][linked['definition_id']].get('deleted_at'):
                    deleted = True
            expired = self.occurrence_expired(occurrence)
            key = occurrence.get('assignment_key', self.assignment_key(occurrence['original_assignee']))
            jobs = list(self.data['occurrences'].values())
            position = next(i for i, o in enumerate(jobs) if o['id'] == occurrence['id'])
            scheduled = instant(datetime.fromisoformat(occurrence.get('scheduled_due', occurrence['due'])))
            # Manual reactivation may have the same due time. Insertion order is
            # retained by persistence; cancelled undo successors are not replacements.
            replaced = any(o['id'] != occurrence['id'] and o['definition_id'] == occurrence['definition_id'] and
                o.get('assignment_key', self.assignment_key(o['original_assignee'])) == key and
                o.get('cancelled_by_undo') != occurrence['id'] and
                (instant(datetime.fromisoformat(o.get('scheduled_due', o['due']))) > scheduled or
                 i > position and instant(datetime.fromisoformat(o.get('scheduled_due', o['due']))) == scheduled)
                for i, o in enumerate(jobs))
            closed = deleted or expired or replaced
            occurrence.update(status='cancelled' if deleted else 'expired' if expired or replaced else 'open',
                              completed_by=None, submitted_at=None, **parent)
            linked = self.data['occurrences'].get(occurrence.get('linked_outward_id'))
            if not closed and linked and linked['status'] not in ('awaiting_approval', 'approved'):
                occurrence['status'] = 'cancelled' if linked['status'] == 'cancelled' else 'blocked'
            linked = self.data['occurrences'].get(occurrence.get('linked_return_id'))
            if not closed and linked and linked['status'] == 'open':
                linked.update(status='cancelled' if deleted else 'blocked', revision=linked['revision'] + 1)
        else:
            cycle = occurrence.get('approval_cycle', 0) + 1
            key = 'chore:' + occurrence['id'] + (f':approval:{cycle}' if cycle > 1 else '')
            if key in self.data['ledger']:
                raise ValueError('approval_award_already_exists')
            self.award(key, occurrence['completed_by'], occurrence['points'], 'chore', payload.get('actor_id'))
            self.data['ledger'][key].update(occurrence_id=occurrence['id'], approval_cycle=cycle, **parent)
            occurrence.update(status='approved', approved_at=self.data['ledger'][key]['at'], approved_by=payload.get('actor_id'),
                              approval_cycle=cycle, approval_ledger_key=key, **parent)
            occurrence.setdefault('approvals', []).append(dict(award_key=key, cycle=cycle,
                approved_at=occurrence['approved_at'], approved_by=payload.get('actor_id'), **parent))
            if not occurrence.get('recurrence_advanced'):
                definition = self.data['definitions'][occurrence['definition_id']]
                self.upgrade_definition(definition)
                key = occurrence.setdefault('assignment_key', self.assignment_key(occurrence['original_assignee']))
                schedule = definition['schedule']
                day = None
                if not schedule['once'] and not occurrence.get('manual'):
                    if schedule.get('repeat_after_approval'):
                        day = self.now().date()
                        occurrence['repeat_after_approval'] = True
                    else:
                        completed = datetime.fromisoformat(occurrence['submitted_at']).astimezone(self.now().tzinfo).date()
                        due_day = datetime.fromisoformat(occurrence.get('scheduled_due', occurrence['due'])).astimezone(self.now().tzinfo).date()
                        day = self.next_day(schedule, due_day, completed)
                        interval = dict(schedule, anchor=completed.isoformat()) if schedule['basis'] == 'completion' else schedule
                        # Only completion-based recurrence follows the submission
                        # day. Calendar replacement stays anchored to its due day.
                        if not self.calendar_rollover(definition):
                            floor = max(self.now().date() - timedelta(days=1), completed)
                            if day <= floor:
                                day = self.next_day(interval, floor)
                cursor = definition['assignment_cursors'].get(key)
                next_due = day.isoformat() if day else None
                definition['assignment_cursors'][key] = (max(cursor, next_due)
                    if cursor and next_due and not schedule.get('repeat_after_approval') else next_due)
                self.sync_next_due(definition)
                occurrence['recurrence_advanced'] = True
        occurrence['revision'] += 1
        self.tick({})
        return self.with_affected_occurrences(occurrence)

    def undo_chore_approval(self, payload):
        occurrence = self.data['occurrences'][text(payload.get('id'))]
        parent = parent_metadata(payload, 'undone')
        if integer(payload.get('revision'), 1) != occurrence['revision']:
            raise ValueError('revision_conflict')
        if occurrence['status'] != 'approved':
            raise ValueError('invalid_undo_approval')
        definition = self.data['definitions'][occurrence['definition_id']]
        cancel_successor = None
        successor = None
        if occurrence.get('repeat_after_approval') or definition['schedule'].get('repeat_after_approval'):
            key = occurrence.get('assignment_key', self.assignment_key(occurrence['original_assignee']))
            successor = self.data['occurrences'].get(occurrence.get('repeat_successor_id'))
            if successor:
                if self.untouched_repeat_successor(successor):
                    cancel_successor = successor
                elif successor['status'] != 'cancelled':
                    raise ValueError('undo_newer_occurrence_outstanding')
            if any(o['id'] != occurrence['id'] and o['definition_id'] == definition['id'] and
                    o is not cancel_successor and
                    o['status'] in ('open', 'blocked', 'awaiting_approval') and
                    (key == 'rotation' or definition.get('rotation') or
                     o.get('assignment_key', self.assignment_key(o['original_assignee'])) == key)
                    for o in self.data['occurrences'].values()):
                raise ValueError('undo_newer_occurrence_outstanding')
        cycle = occurrence.get('approval_cycle', 1)
        key = occurrence.get('approval_ledger_key', 'chore:' + occurrence['id'])
        award = self.data['ledger'].get(key)
        # Legacy awards prove the balance delta, but not historical counter effects.
        legacy = ('approval_cycle' not in occurrence and 'approval_ledger_key' not in occurrence and
                  isinstance(award, dict) and not any(name in award for name in
                      ('occurrence_id', 'approval_cycle', 'earned_effects', 'earned_month', 'earned_week')))
        expected_key = 'chore:' + occurrence['id'] + (f':approval:{cycle}' if cycle != 1 else '')
        if (type(cycle) is not int or cycle < 1 or key != expected_key or
                not isinstance(award, dict) or award.get('kind') != 'chore' or
                award.get('child_id') != occurrence['completed_by'] or
                type(award.get('points')) is not int or award['points'] < 0 or
                type(award.get('before')) is not int or type(award.get('after')) is not int or
                award['after'] - award['before'] != award['points'] or
                occurrence.get('approved_by') is not None and award.get('actor') != occurrence['approved_by']):
            raise ValueError('undo_award_proof_required')
        try:
            times = [datetime.fromisoformat(value) for value in
                     (occurrence['submitted_at'], award['at'], occurrence['approved_at'])]
            if any(value.tzinfo is None for value in times) or not (
                    instant(times[0]) <= instant(times[1]) <= instant(times[2]) <= instant(self.now())):
                raise ValueError('invalid_approval_timestamps')
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError('undo_award_proof_required') from error
        if not legacy and (award.get('occurrence_id') != occurrence['id'] or
                award.get('approval_cycle') != cycle or award.get('actor') != occurrence.get('approved_by') or
                award.get('earned_effects') != {name: award['points'] for name in
                    ('lifetime_earned', 'monthly_earned', 'weekly_earned')} or
                not isinstance(award.get('earned_month'), str) or not isinstance(award.get('earned_week'), str)):
            raise ValueError('undo_award_proof_required')
        reversal_key = 'reversal:' + key
        if reversal_key in self.data['ledger']:
            raise ValueError('approval_already_reversed')
        child = self.child(award['child_id'])
        before = child.points
        child.points = reversal_balance(before, award['points'])
        effects = {}
        for name, amount in ({} if legacy else award['earned_effects']).items():
            if (name == 'lifetime_earned' or
                    name == 'monthly_earned' and child.last_earned_month == award['earned_month'] or
                    name == 'weekly_earned' and child.last_earned_week == award['earned_week']):
                effects[name] = -amount
                setattr(child, name, getattr(child, name) - amount)
        audit = dict(child_id=child.id, points=-award['points'], kind='chore_approval_reversal',
            before=before, after=child.points, original_award_key=key, occurrence_id=occurrence['id'],
            actor=payload.get('actor_id'), at=self.now().isoformat(), earned_effects=effects,
            counter_policy='legacy_balance_only' if legacy else 'recorded_effects', **parent)
        self.data['ledger'][reversal_key] = audit
        if legacy:
            occurrence.setdefault('approvals', []).append(dict(award_key=key, cycle=1,
                approved_at=occurrence['approved_at'], approved_by=occurrence.get('approved_by'),
                approved_parent_id=occurrence.get('approved_parent_id'),
                approved_parent_name=occurrence.get('approved_parent_name', 'Unknown')))
        occurrence.setdefault('undos', []).append(dict(audit, reversal_key=reversal_key))
        occurrence.update(status='awaiting_approval', revision=occurrence['revision'] + 1,
                          undone_at=audit['at'], undone_by=payload.get('actor_id'),
                          recurrence_advanced=True, approval_cycle=occurrence.get('approval_cycle', 1), **parent)
        if cancel_successor is not None:
            cancel_successor.setdefault('repeat_undo_cancellations', []).append(dict(
                predecessor_id=occurrence['id'], at=audit['at'], actor=payload.get('actor_id'), **parent))
            cancel_successor.update(status='cancelled', revision=cancel_successor['revision'] + 1,
                                    cancelled_by_undo=occurrence['id'])
        cancelled = [successor] if successor and successor.get('cancelled_by_undo') == occurrence['id'] else []
        return self.with_affected_occurrences(occurrence, cancelled)

    def save_routine(self, payload):
        identifier = payload.get('id') or str(uuid4())
        old = self.data['routines'].get(identifier)
        if payload.get('id') and not old:
            raise ValueError('routine_not_found')
        if old and payload.get('revision') != old['revision']:
            raise ValueError('revision_conflict')
        people = list(dict.fromkeys(payload['people']))
        if not people:
            raise ValueError('routine_requires_people')
        for person in people:
            self.child(person)
        steps = []
        for step in payload['steps']:
            chore_id = step.get('chore_id')
            if chore_id and chore_id not in self.data['definitions']:
                raise ValueError('routine_chore_not_found')
            if chore_id and self.data['definitions'][chore_id].get('deleted_at'):
                # Existing copied steps remain independent snapshots, not new references.
                if not old or not any(s['id'] == step.get('id') and s.get('chore_id') == chore_id
                                      for s in old['steps']):
                    raise ValueError('chore_deleted')
            source = self.data['definitions'].get(chore_id, {})
            previous = next((s for s in (old or {}).get('steps', []) if s['id'] == step.get('id')), source)
            steps.append(dict(id=text(step.get('id') or str(uuid4())), title=text(step['title']),
                              description=str(step.get('description', previous.get('description', '')))[:4000],
                              points=integer(step.get('points', 1)),
                              chore_id=chore_id,
                              duration_minutes=integer(step.get('duration_minutes', 0), 0, 1440),
                              **self.visual_metadata(step, previous)))
        if not steps or len(steps) > 100 or len({s['id'] for s in steps}) != len(steps):
            raise ValueError('invalid_steps')
        start, finish = clock(payload['start_time']), clock(payload['finish_time'])
        if start >= finish:
            raise ValueError('routine_must_finish_same_day_after_start')
        weekdays = sorted(set(integer(v, 0, 6) for v in payload['weekdays']))
        if not weekdays:
            raise ValueError('routine_requires_days')
        routine = dict(id=identifier, title=text(payload['title']), people=people, steps=steps,
                       weekdays=weekdays, start_time=start.strftime('%H:%M'), finish_time=finish.strftime('%H:%M'),
                       bonus=integer(payload.get('bonus', 1), 1), enabled=payload.get('enabled', True),
                       revision=(old or {}).get('revision', 0) + 1)
        routine.update(self.visual_metadata(payload, old))
        if not isinstance(routine['enabled'], bool):
            raise ValueError('invalid_routine')
        self.data['routines'][identifier] = routine
        self.tick({})
        return routine

    def tick(self, payload):
        now = self.now()
        for job in self.data['occurrences'].values():
            if job['status'] in ('open', 'blocked') and self.occurrence_expired(job):
                job.update(status='expired', expired_at=self.occurrence_end(job).isoformat(),
                           revision=job['revision'] + 1)
        for definition in self.data['definitions'].values():
            if definition.get('deleted_at'):
                continue
            self.upgrade_definition(definition)
            jobs = [o for o in self.data['occurrences'].values() if o['definition_id'] == definition['id']]
            for job in jobs:
                job.setdefault('assignment_key', self.assignment_key(job['original_assignee']))
            if not definition['enabled'] or definition.get('manual'):
                continue
            for key in self.stream_keys(definition):
                owner = None if key in ('rotation', 'anyone') else key[len('child:'):]
                next_due = definition['assignment_cursors'][key]
                if self.calendar_rollover(definition):
                    stream = [o for o in jobs if key == 'rotation' or o['assignment_key'] == key]
                    if any(o['status'] in ('open', 'blocked') for o in stream):
                        continue
                    restored = next((o for o in stream if o['status'] == 'cancelled' and
                        o.get('cancelled_by_undo') and
                        self.data['occurrences'][o['cancelled_by_undo']]['status'] == 'approved'), None)
                    if restored:
                        restored.update(status='open', revision=restored['revision'] + 1)
                        restored.pop('cancelled_by_undo')
                        continue
                    day = date.fromisoformat(next_due) if next_due else None
                    schedule = definition['schedule']
                    cutoff = now.date() + timedelta(days=0 if schedule['unit'] == 'days' and
                                                    schedule['every'] == 1 else schedule['lead_days'])
                    latest = self.latest_day(schedule, cutoff)
                    if day is not None and latest is not None:
                        day = max(day, latest)
                    occupied = {datetime.fromisoformat(o.get('scheduled_due', o['due'])).astimezone(now.tzinfo).date()
                                for o in stream}
                    while day is not None and (day in occupied or instant(now) >= instant(self.window_end(definition, day))):
                        day = self.next_day(definition['schedule'], day)
                    if day is not None:
                        opens = self.opening(definition, day)
                        if definition['schedule']['unit'] == 'days' and definition['schedule']['every'] == 1:
                            completed = [datetime.fromisoformat(o['submitted_at']).astimezone(now.tzinfo).date()
                                         for o in stream if o['status'] == 'approved' and o.get('submitted_at')]
                            if completed:
                                opens = max(opens, self.local(max(completed) + timedelta(days=1), '00:00'))
                        if instant(now) >= instant(opens):
                            definition['assignment_cursors'][key] = day.isoformat()
                            self.sync_next_due(definition)
                            if definition.get('rotation'):
                                owner = self.rotation_owner(definition, day)
                            self.create_occurrence(definition, owner, key, opens,
                                                   self.local(day, definition['schedule']['due_time']))
                    continue
                if any(o['status'] in ('open', 'blocked', 'awaiting_approval') and
                        (key == 'rotation' or o['assignment_key'] == key) for o in jobs):
                    continue
                # Reapproval restores the exact cancelled successor, including its
                # rotation turn; creating another occurrence would skip that turn.
                cancelled = next((o for o in jobs if o['status'] == 'cancelled' and
                    o.get('cancelled_by_undo') and (key == 'rotation' or o['assignment_key'] == key) and
                    self.data['occurrences'][o['cancelled_by_undo']]['status'] == 'approved'), None)
                if cancelled:
                    cancelled.update(status='open', revision=cancelled['revision'] + 1)
                    cancelled.pop('cancelled_by_undo')
                    continue
                if not next_due:
                    continue
                day = date.fromisoformat(next_due)
                if definition['schedule'].get('repeat_after_approval') and day < now.date():
                    day = now.date()
                elif definition.get('rotation') and not definition['schedule']['once'] and day < now.date():
                    day = self.next_day(definition['schedule'], now.date() - timedelta(days=1))
                day = self.unapproved_day(definition, key, day)
                if (day.isoformat() if day else None) != next_due:
                    definition['assignment_cursors'][key] = day.isoformat() if day else None
                    self.sync_next_due(definition)
                if day is None:
                    continue
                due = self.local(day, definition['schedule']['due_time'])
                opens = self.local(day - timedelta(days=definition['schedule']['lead_days']), '00:00')
                if not definition['schedule'].get('repeat_after_approval'):
                    completed_days = [datetime.fromisoformat(o['submitted_at']).astimezone(now.tzinfo).date()
                        for o in jobs if o['status'] == 'approved' and o.get('submitted_at') and
                        (key == 'rotation' or o['assignment_key'] == key)]
                    if completed_days:
                        opens = max(opens, self.local(max(completed_days) + timedelta(days=1), '00:00'))
                if now >= opens:
                    if definition.get('rotation'):
                        owner = self.rotation_owner(definition, day)
                    created = self.create_occurrence(definition, owner, key, opens, due)
                    if definition['schedule'].get('repeat_after_approval'):
                        predecessors = [o for o in jobs if o['status'] == 'approved' and
                            o.get('repeat_after_approval') and o.get('recurrence_advanced') and
                            not o.get('repeat_successor_id') and
                            (key == 'rotation' or o['assignment_key'] == key)]
                        if predecessors:
                            predecessors[-1]['repeat_successor_id'] = created['id']
        for run in self.data['runs'].values():
            if datetime.fromisoformat(run['starts_at']).astimezone(now.tzinfo).date() < now.date():
                run['closed'] = True
                run['outcome'] = 'complete' if len(run['checked']) == len(run['steps']) else 'missed'
        for routine in self.data['routines'].values():
            for person in routine['people']:
                previous = [r for r in self.data['runs'].values() if r['routine_id'] == routine['id'] and r['child_id'] == person]
                if not routine['enabled'] or now.weekday() not in routine['weekdays']:
                    continue
                identifier = f"{routine['id']}:{person}:{now.date().isoformat()}"
                if identifier in self.data['runs']:
                    continue
                for run in previous:
                    run['closed'] = True
                    run['outcome'] = 'complete' if len(run['checked']) == len(run['steps']) else 'missed'
                self.data['runs'][identifier] = dict(id=identifier, routine_id=routine['id'], child_id=person,
                    title=routine['title'], steps=deepcopy(routine['steps']), checked={}, closed=False,
                    starts_at=self.local(now.date(), routine['start_time']).isoformat(),
                    finish_at=self.local(now.date(), routine['finish_time']).isoformat(),
                    bonus=routine['bonus'], bonus_status='not_eligible', **self.visual_metadata(routine))
        return {'updated_at': now.isoformat()}

    def check_step(self, payload):
        self.tick({})
        run = self.data['runs'][payload['run_id']]
        if run['closed']:
            raise ValueError('routine_run_closed')
        if instant(self.now()) < instant(datetime.fromisoformat(run['starts_at'])):
            raise ValueError('routine_not_started')
        step = next((s for s in run['steps'] if s['id'] == payload['step_id']), None)
        if step is None:
            raise ValueError('routine_step_not_found')
        if step['id'] not in run['checked']:
            self.award(f"step:{run['id']}:{step['id']}", run['child_id'], step['points'], 'routine_step', payload.get('actor_id'))
            run['checked'][step['id']] = self.now().isoformat()
        if len(run['checked']) == len(run['steps']) and run['bonus_status'] == 'not_eligible':
            run['bonus_status'] = ('awaiting_approval' if all(instant(datetime.fromisoformat(t)) <= instant(datetime.fromisoformat(run['finish_at'])) + timedelta(minutes=15)
                                    for t in run['checked'].values()) else 'late')
        return run

    def review_routine(self, payload):
        run = self.data['runs'][payload['run_id']]
        parent = parent_metadata(payload, 'reviewed', required=False)
        if run['bonus_status'] != 'awaiting_approval' or payload['decision'] not in ('approve', 'reject'):
            raise ValueError('invalid_review')
        if payload['decision'] == 'approve':
            self.award('bonus:' + run['id'], run['child_id'], run['bonus'], 'routine_bonus', payload.get('actor_id'))
            self.data['ledger']['bonus:' + run['id']].update(parent)
            run['bonus_status'] = 'approved'
        else:
            run['bonus_status'] = 'rejected'
        run['reviewed_by'] = payload.get('actor_id')
        run['reviewed_at'] = self.now().isoformat()
        run.update(parent)
        return run

    def adjust_points(self, payload):
        child = self.child(payload['child_id'])
        delta = integer(payload['amount'], -100000)
        reason = text(payload['reason'])
        before = child.points
        child.points += delta
        self.data['ledger']['adjust:' + payload['request_id']] = dict(child_id=child.id, points=delta,
            kind='parent_adjustment', reason=reason, before=before, after=child.points,
            actor=payload.get('actor_id'), at=self.now().isoformat())
        return {'balance': child.points}

    def snapshot(self):
        now = self.now()
        result = deepcopy(self.data)
        result['server_time'] = now.isoformat()
        result['timezone'] = (getattr(now.tzinfo, 'key', None) or
                              getattr(now.tzinfo, 'zone', None) or str(now.tzinfo))
        result['image_keys'] = sorted(ASSET_KEYS)
        result['capabilities'] = {'undo_chore_approval': True, 'parent_attribution': True,
                                  'multi_assignee_chores': True, 'delete_chore': True,
                                  'rotation': True, 'manual_chore': True, 'images': True,
                                  'catalog_import': True, 'repeat_after_approval': True,
                                  'affected_occurrences': True, 'child_friendly_today': True}
        if callable(getattr(self, 'request_reward', None)) and callable(getattr(self, 'review_reward', None)):
            result['capabilities']['reward_requests'] = True
            result.setdefault('reward_requests', {})
        for definition in result['definitions'].values():
            self.upgrade_definition(definition)
        result['occurrences'] = {key: self.occurrence_snapshot(o) for key, o in result['occurrences'].items()}
        for run in result['runs'].values():
            starts = datetime.fromisoformat(run['starts_at'])
            due = instant(datetime.fromisoformat(run['finish_at']))
            finish = due + timedelta(minutes=15)
            complete = len(run['checked']) == len(run['steps'])
            closed = run['closed'] or starts.astimezone(now.tzinfo).date() < now.date()
            run.update(closed=closed, occurrence_window_start=run['starts_at'],
                       occurrence_window_end=self.local(starts.astimezone(now.tzinfo).date() + timedelta(days=1), '00:00').isoformat(),
                       due_window_start=(due - timedelta(minutes=15)).isoformat(), due_window_end=finish.isoformat(),
                       status='complete' if complete else 'missed' if closed else
                              'upcoming' if instant(now) < instant(starts) else 'active',
                       bonus_state=run['bonus_status'] if run['bonus_status'] != 'not_eligible' else
                                   'missed' if closed else 'upcoming' if instant(now) < instant(starts) else
                                   'late' if instant(now) > finish else 'in_progress')
        result.pop('requests')
        result.pop('activation')
        result.pop('ledger')
        for private in ('reward_action_dispatches', 'catalog_imports', 'catalog_import_receipts', 'repairs'):
            result.pop(private, None)
        result['eligible'] = [dict(o)
                              for o in result['occurrences'].values() if o['status'] == 'open'
                              and not result['definitions'][o['definition_id']].get('deleted_at')
                              and instant(now) >= instant(datetime.fromisoformat(o['opens_at']))]
        result['archived_task_count'] = len(self.store.tasks) if result['active'] else 0
        return result


ACTIONS = {'activate', 'activate_chore', 'save_chore', 'delete_chore', 'edit_occurrence', 'submit_chore', 'review_chore',
           'undo_chore_approval', 'save_routine', 'check_step', 'review_routine', 'adjust_points', 'tick',
           'request_reward', 'review_reward'}
