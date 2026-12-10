#!/usr/bin/env python3
"""Offline drafts first. Network access exists only for explicit preview/apply."""
import argparse
from copy import deepcopy
from datetime import date
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import stat
import socket
import sys
from urllib.parse import urlsplit
from urllib.request import Request


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('stock_catalog', ROOT / 'custom_components/chores4kids/catalog.py')
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)


def safe_output(path, private_dir):
    """Refuse web roots, Git trees, symlinks, non-private parents, and overwrites."""
    requested = Path(path).expanduser()
    private = Path(private_dir).expanduser()
    if not requested.is_absolute() or not private.is_absolute():
        raise ValueError('output_and_private_dir_must_be_absolute')
    for part in (requested, private):
        if any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction()) for p in (part, *part.parents)):
            raise ValueError('output_symlink_or_junction_refused')
    target, private = requested.resolve(), private.resolve(strict=True)
    if not private.is_dir() or target.parent != private:
        raise ValueError('output_must_be_direct_child_of_existing_private_dir')
    for parent in (private, *private.parents):
        if parent.name.lower() in ('www', 'public', 'static', 'htdocs', 'wwwroot') or (parent / '.git').exists():
            raise ValueError('output_inside_git_or_webroot_refused')
    if private == ROOT or ROOT in private.parents:
        raise ValueError('output_inside_repository_refused')
    if os.name == 'posix' and stat.S_IMODE(private.stat().st_mode) & 0o077:
        raise ValueError('private_dir_requires_mode_0700')
    if target.exists():
        raise ValueError('output_exists_choose_new_filename')
    return target


def write_private(path, private_dir, value):
    target = safe_output(path, private_dir)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(target, flags, 0o600)
    try:
        os.chmod(target, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            descriptor = None
            if isinstance(value, str):
                output.write(value)
            else:
                json.dump(value, output, indent=2, ensure_ascii=True, allow_nan=False)
            output.write('\n')
    finally:
        if descriptor is not None:
            os.close(descriptor)


def read_private(path):
    with Path(path).open(encoding='utf-8') as source:
        return json.load(source)


def render(args):
    stock = catalog.load_catalog()
    members = []
    for index, member in enumerate(args.member):
        # Bare names deliberately create unresolved drafts, never guessed HA IDs.
        name, separator, identifier = member.partition('=')
        if not name.strip() or separator and not identifier.strip():
            raise ValueError('member_format_is_NAME_equals_EXISTING_HA_ID')
        members.append(identifier.strip() if separator else 'UNRESOLVED_MEMBER_' + str(index + 1))
    if len(set(members)) != len(members):
        raise ValueError('duplicate_member_id')
    records = []
    personal_keys = {s['chore_key'] for r in stock['records'] if r['kind'] == 'routine' and
                     r['catalog_key'].startswith('routine.') for s in r['config']['steps']}
    for template in stock['records']:
        if template['catalog_key'].startswith('custom.'):
            continue
        kind, key = template['kind'], template['catalog_key']
        config = deepcopy(template['config'])
        if kind == 'definition':
            config['schedule']['anchor'] = args.anchor
            config['assignees'] = members[:]
            config['enabled'] = bool(args.enable_selected and template['frequency_suggestion'] != 'unconfirmed' and
                                     not (args.personal_mode == 'routine' and key in personal_keys))
            mode = args.rotation
            if mode == 'mixed':
                mode = ('occurrence' if key == 'chore.cat-food' else
                        'weekly' if template['frequency_suggestion'] == 'weekly' or key == 'chore.bird-feed' else 'daily')
                if config.get('manual') or key in personal_keys:
                    mode = 'none'
            personal = bool(set(config.get('categories', [])) &
                            {'category.PersonalCare', 'category.School', 'category.Bedroom'})
            if mode != 'none' and not personal:
                config['rotation'] = dict(mode=mode, people=members[:], anchor=args.anchor, first_index=0)
                config['assignees'] = []
            if key == 'chore.bird-feed':
                config['schedule'].update(unit='weeks', every=1)
            if config.get('manual'):
                config['assignees'] = []
            if args.dog_name and key in ('chore.dog-water', 'chore.dog-feed', 'chore.dog-walk'):
                config['title'] += ': ' + args.dog_name
            if args.cat_name and key == 'chore.cat-water':
                config['title'] += ': ' + ', '.join(args.cat_name)
            if args.cat_name and key == 'chore.cat-food':
                config['title'] = 'Feed ' + ' and '.join(args.cat_name)
        if kind == 'routine':
            config['people'] = members[:]
            config['enabled'] = bool(args.enable_selected and args.personal_mode == 'routine')
            for step in config['steps']:
                step['chore_key'] = args.namespace + '/' + step['chore_key']
        if kind == 'reward':
            config['active'] = False
            config['image_key'] = 'rewards'
        if 'categories' in config:
            config['categories'] = [args.namespace + '/' + c for c in config['categories']]
        if 'linked_return_id' in config:
            config['linked_return_id'] = args.namespace + '/' + config['linked_return_id']
        if key == 'chore.dog-feed':
            for period, due in (('am', '07:00'), ('pm', '18:00')):
                feeding = deepcopy(config)
                feeding['title'] = 'Feed ' + (args.dog_name or 'the dog')
                feeding['schedule']['due_time'] = due
                records.append(dict(import_key=args.namespace + '/' + key + '/' + period,
                                    catalog_key=key, kind=kind, config=feeding, managed_fields=sorted(feeding)))
        else:
            records.append(dict(import_key=args.namespace + '/' + key, catalog_key=key, kind=kind,
                                config=config, managed_fields=sorted(config)))
    counts = {}
    for record in sorted(records, key=lambda value: value['import_key']):
        rotation = record['config'].get('rotation')
        if not rotation:
            continue
        loads = counts.setdefault(rotation['mode'], {})
        owner = min(rotation['people'], key=lambda person: (loads.get(person, 0), person))
        rotation['first_index'] = rotation['people'].index(owner)
        loads[owner] = loads.get(owner, 0) + 1
    return dict(version=1, catalog_version=1, records=records, mappings={}, confirm_create=[])


def review(manifest):
    records = manifest['records']
    enabled = [r['import_key'] for r in records if r['config'].get('enabled') or r['config'].get('active')]
    unresolved = sorted({p for r in records for p in r['config'].get('people', r['config'].get('assignees', []))
                         if p.startswith('UNRESOLVED_MEMBER_')})
    unresolved = sorted(set(unresolved) | {p for r in records for p in r['config'].get('rotation', {}).get('people', [])
                                          if p.startswith('UNRESOLVED_MEMBER_')})
    return dict(version=1, records=len(records), selected_enabled=enabled, unresolved_members=unresolved,
                items=deepcopy(records),
                routine_totals={r['import_key']: sum(s['points'] for s in r['config']['steps']) + r['config']['bonus']
                                for r in records if r['kind'] == 'routine'},
                warnings=['Offline review only; HA preview validates existing IDs, duplicates, and current store.',
                          'Litter and bird feeding remain disabled pending parent confirmation.',
                          'Manual table/bird tasks require parent activation; bedding is every two weeks.',
                          'Rewards are inactive drafts. No balances or jobs are changed by rendering.'])


def review_markdown(manifest):
    summary = review(manifest)
    stock = {r['catalog_key']: r for r in catalog.load_catalog()['records']}
    def cell(value):
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=True, sort_keys=True)
        return str(value).replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')
    lines = ['# Private Household Catalog Draft', '', '**Not applied. All defaults are inactive.**', '']
    lines += ['- ' + w for w in summary['warnings']]
    if summary['unresolved_members']:
        lines += ['- Member IDs remain unresolved; replace them before HA preview.']
    for kind in ('category', 'definition', 'routine', 'reward'):
        lines += ['', '## ' + kind.title(), '',
                  '| Stable Key | Title | Enabled | Assignment / Rotation | Schedule | Points | Picture | Instructions |',
                  '| --- | --- | --- | --- | --- | --- | --- | --- |']
        for record in manifest['records']:
            if record['kind'] != kind: continue
            config = record['config']
            template = stock.get(record['catalog_key'], {})
            assignment = config.get('rotation') or config.get('people', config.get('assignees', []))
            schedule = config.get('schedule') or ({k: config[k] for k in ('weekdays', 'start_time', 'finish_time')} if kind == 'routine' else '')
            if config.get('manual'): schedule = 'Parent manual; ' + cell(schedule)
            points = config.get('points', config.get('cost', ''))
            if kind == 'routine':
                points = str(sum(s['points'] for s in config['steps'])) + ' steps + ' + str(config['bonus']) + ' bonus'
            row = [record['import_key'], config.get('title', config.get('name', '')),
                   config.get('enabled', config.get('active', False)), assignment, schedule, points,
                   config.get('image_key', config.get('image', '')),
                   config.get('description', template.get('instructions', ''))]
            lines.append('| ' + ' | '.join(cell(v) for v in row) + ' |')
            if kind == 'routine':
                for index, step in enumerate(config['steps'], 1):
                    lines.append('| ' + ' | '.join(cell(v) for v in ['', 'Step ' + str(index) + ': ' + step['title'],
                        '', '', '', step['points'], '', step.get('chore_key', '')]) + ' |')
    return '\n'.join(lines) + '\n'


def request_service(url, token_env, service, payload, allow_local_http=False):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
        raise ValueError('url_must_be_explicit_HA_origin_without_credentials')
    addresses = None
    if parsed.scheme == 'http':
        if not allow_local_http:
            raise ValueError('https_required_or_explicit_local_http_opt_in')
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 80, type=socket.SOCK_STREAM)
        networks = [ipaddress.ip_network(n) for n in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8', '::1/128', 'fc00::/7')]
        if not addresses or any(not any(ipaddress.ip_address(a[4][0]) in n for n in networks) for a in addresses):
            raise ValueError('local_http_requires_only_private_resolved_addresses')
    token = os.environ.get(token_env)
    if not token:
        raise ValueError('token_environment_variable_missing')
    # Never follow a redirect carrying an administrator credential elsewhere.
    from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            raise ValueError('HA_redirect_refused')
    request = Request(url.rstrip('/') + '/api/services/chores4kids/' + service + '?return_response',
                      data=json.dumps(payload, allow_nan=False).encode(),
                      headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}, method='POST')
    handlers = [NoRedirect, ProxyHandler({})]
    if addresses is not None:
        # Pin the verified address so a DNS rebind cannot redirect the bearer token.
        import http.client
        from urllib.request import HTTPHandler
        address = addresses[0][4][0]
        class PinnedConnection(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.create_connection((address, self.port), self.timeout)
        class PinnedHTTP(HTTPHandler):
            def http_open(self, request):
                return self.do_open(PinnedConnection, request)
        handlers.append(PinnedHTTP)
    with build_opener(*handlers).open(request, timeout=60) as response:
        body = json.load(response)
    report = body.get('service_response', body)
    if not isinstance(report, dict):
        raise ValueError('invalid_service_report')
    return report


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest='command', required=True)
    for name in ('render', 'review', 'preview', 'apply'):
        command = commands.add_parser(name)
        command.add_argument('--output', required=True)
        command.add_argument('--private-dir', required=True)
        if name == 'render':
            command.add_argument('--member', action='append', required=True, metavar='NAME[=HA_ID]')
            command.add_argument('--namespace', default='household-v1')
            command.add_argument('--dog-name')
            command.add_argument('--cat-name', action='append', default=[])
            command.add_argument('--anchor', default=date.today().isoformat())
            command.add_argument('--personal-mode', choices=('routine', 'standalone'), default='routine')
            command.add_argument('--rotation', choices=('none', 'daily', 'weekly', 'occurrence', 'mixed'), default='none')
            command.add_argument('--enable-selected', action='store_true')
        elif name in ('review', 'preview'):
            command.add_argument('--manifest', required=True)
            if name == 'review':
                command.add_argument('--format', choices=('json', 'markdown'), default='json')
        if name in ('preview', 'apply'):
            command.add_argument('--url', required=True)
            command.add_argument('--token-env', default='CHORES4KIDS_TOKEN')
            command.add_argument('--allow-local-http', action='store_true')
        if name == 'apply':
            command.add_argument('--preview-receipt', required=True)
            command.add_argument('--apply', action='store_true', required=True)
            command.add_argument('--confirm', required=True, choices=('APPLY_CATALOG_IMPORT',))
    return root


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        # Validate the destination before even contacting HA or consuming a receipt.
        safe_output(args.output, args.private_dir)
        if args.command == 'render':
            date.fromisoformat(args.anchor)
            if not args.namespace or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-' for c in args.namespace):
                raise ValueError('invalid_namespace')
            result = render(args)
        elif args.command in ('review', 'preview'):
            manifest = read_private(args.manifest)
            result = review(manifest)
            if args.command == 'preview':
                if result['unresolved_members']:
                    raise ValueError('resolve_member_IDs_before_preview')
                result = request_service(args.url, args.token_env, 'preview_catalog_import', {'manifest': manifest}, args.allow_local_http)
            elif args.format == 'markdown':
                result = review_markdown(manifest)
        else:
            receipt = read_private(args.preview_receipt)
            if not receipt.get('can_apply') or not receipt.get('receipt_id') or not receipt.get('digest'):
                raise ValueError('applicable_preview_receipt_required')
            result = request_service(args.url, args.token_env, 'apply_catalog_import',
                                     {k: receipt[k] for k in ('receipt_id', 'digest')} | {'confirm': True}, args.allow_local_http)
        write_private(args.output, args.private_dir, result)
    except Exception:
        # HTTP/parse errors can embed private URLs, names, payloads, or tokens.
        print('Catalog command failed. Check inputs, private output safety, IDs, authorization, and receipt freshness.', file=sys.stderr)
        return 1
    print('Private catalog output written. No output contents are printed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
