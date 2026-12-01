"""Read and maintain a personal knowledge tree through the authenticated TimeTracker API."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import subprocess
import urllib.error
import uuid
from urllib.parse import urlencode

from timetracker_client import Client

NODES = 'knowledge/nodes'
SITE = 'https://time.trackinbal.win/knowledge?node='
KINDS = ('topic', 'book', 'insight')
STATUS = ('to_read', 'reading', 'finished')


def identifier(value):
    return str(uuid.UUID(value))


def source_args(parser):
    parser.add_argument('--source-type', choices=('timelog', 'activity'))
    parser.add_argument('--source-id', type=identifier)


def add_commands(sub):
    knowledge = sub.add_parser('knowledge', help='Topics, books, lessons, and their sources')
    actions = knowledge.add_subparsers(dest='action', required=True)
    listing = actions.add_parser('list')
    listing.add_argument('--kind', choices=KINDS)
    listing.add_argument('--q')
    listing.add_argument('--goal-id', type=identifier, help='Knowledge sourced from completed time entries for this quarterly or annual goal')
    listing.add_argument('--book-status', choices=STATUS)
    listing.add_argument('--period-basis', choices=('added', 'source'), help='Use the knowledge registration date or the original record date')
    listing.add_argument('--from-day', help='Inclusive Beijing calendar date, YYYY-MM-DD')
    listing.add_argument('--to-day', help='Inclusive Beijing calendar date, YYYY-MM-DD')
    listing.add_argument('--archived', choices=('active', 'archived', 'all'), default='active')
    group = listing.add_mutually_exclusive_group()
    group.add_argument('--parent-id', type=identifier)
    group.add_argument('--inbox', action='store_true')
    group.add_argument('--roots-only', action='store_true')
    source_args(listing)
    candidates = actions.add_parser('candidates', help='Browse recent confirmed source records')
    candidates.add_argument('--from-day')
    candidates.add_argument('--to-day')
    candidates.add_argument('--include-linked', action='store_true')
    candidates.add_argument('--limit', type=int, default=10)
    candidates.add_argument('--skip', type=int, default=0)
    export = actions.add_parser('export')
    export.add_argument('--id', type=identifier, required=True)
    export.add_argument('--scope', choices=('node', 'branch'), default='node')
    export.add_argument('--output', type=Path, required=True)
    for name in ('get', 'sources', 'link', 'unlink'):
        p = actions.add_parser(name)
        p.add_argument('--id', type=identifier, required=True)
        if name == 'sources':
            p.add_argument('--limit', type=int, default=25)
            p.add_argument('--skip', type=int, default=0)
        if name in ('link', 'unlink'):
            source_args(p)
            p.add_argument('--version', type=int, required=name == 'unlink')
    listing.add_argument('--limit', type=int, default=25)
    listing.add_argument('--skip', type=int, default=0)
    for name in ('add', 'update'):
        p = actions.add_parser(name)
        p.add_argument('--id', type=identifier, required=name == 'update')
        p.add_argument('--title', required=name == 'add')
        p.add_argument('--body', help='User-confirmed lesson or notes')
        p.add_argument('--parent-id', type=identifier)
        p.add_argument('--author')
        p.add_argument('--book-status', choices=STATUS)
        source_args(p)
        if name == 'add':
            p.add_argument('--kind', required=True, choices=KINDS)
        else:
            p.add_argument('--version', type=int, required=True)
            p.add_argument('--unfile', action='store_true', help='Move to the top level')
            p.add_argument('--archived', choices=('yes', 'no'))
    chat = sub.add_parser('chat', help='Send one chat message with a stable receipt identifier')
    chat.add_argument('--request-id', type=identifier, required=True, help='Reuse this UUID if the response is lost')
    chat.add_argument('--text', required=True)
    chat.add_argument('--reply-to', type=int, help='Receipt ID for an explicit follow-up')
    chat.add_argument('--node-id', type=identifier)
    source_args(chat)
    history = sub.add_parser('history', help='Read recent chat receipts before answering an earlier turn')
    history.add_argument('--limit', type=int, default=5)
    cursor = history.add_mutually_exclusive_group()
    cursor.add_argument('--before', type=int)
    cursor.add_argument('--after', type=int)


def linked(row, compact=False):
    if compact:
        row = {key: row.get(key) for key in ('id', 'kind', 'title', 'parent_id', 'version', 'book_status', 'source_count', 'archived')}
    return {**row, 'url': SITE + row['id']}


def run(client, args):
    fields = vars(args)
    source = fields.get('source_type')
    source_id = fields.get('source_id')
    type_filter = fields.get('action') == 'list' and fields.get('period_basis') == 'source' and source and not source_id
    if not type_filter and bool(source) != bool(source_id):
        raise ValueError('Provide both --source-type and --source-id')
    if args.command == 'history':
        if not 1 <= args.limit <= 100 or (args.before is not None and args.before < 1) or (args.after is not None and args.after < 0):
            raise ValueError('Use 1–100 results and a valid receipt cursor')
        params = {k: fields[k] for k in ('limit', 'before', 'after') if fields[k] is not None}
        return client.request('conversation/messages?' + urlencode(params))
    if args.command == 'chat':
        body = {'client_message_id': args.request_id, 'text': args.text, 'reply_to_id': args.reply_to}
        if args.node_id:
            body['context_node_id'] = args.node_id
        if source:
            body.update(context_source_id=source_id, context_source_type=source)
        receipt = client.request('conversation/messages', 'POST', body)
        if receipt.get('client_message_id') != args.request_id or receipt.get('text') != args.text.strip():
            raise RuntimeError('Message receipt differs; inspect history before retrying')
        return receipt
    action = args.action
    if action == 'export':
        target = args.output.expanduser().resolve()
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                temp = Path(out.name)
                client.download_markdown(NODES + '/' + args.id + '/export?' + urlencode({'scope': args.scope}), out)
            size = temp.stat().st_size
            if size == 0:
                raise RuntimeError('Export was empty')
            os.replace(temp, target)
            return {'file': str(target), 'bytes': size, 'url': SITE + args.id}
        finally:
            if temp is not None and temp.exists():
                temp.unlink()
    if action == 'candidates':
        if not 1 <= args.limit <= 50 or args.skip < 0:
            raise ValueError('Use 1–50 results and a non-negative offset')
        params = {k: fields[k] for k in ('from_day', 'to_day', 'skip', 'limit') if fields.get(k) is not None}
        params['unlinked'] = str(not args.include_linked).lower()
        rows = client.request('knowledge/sources?' + urlencode(params))
        return {'items': rows, 'next_skip': args.skip + len(rows) if len(rows) == args.limit else None}
    if action == 'list':
        period = [fields.get(k) for k in ('period_basis', 'from_day', 'to_day')]
        if any(period) and not all(period):
            raise ValueError('Provide --period-basis, --from-day and --to-day together')
    if action in ('list', 'sources'):
        if not 1 <= args.limit <= 100 or args.skip < 0:
            raise ValueError('Use 1–100 results and a non-negative offset')
        params = {k: fields[k] for k in ('kind', 'q', 'book_status', 'parent_id', 'archived', 'source_type', 'source_id', 'goal_id', 'period_basis', 'from_day', 'to_day', 'limit', 'skip') if fields.get(k) is not None}
        for key in ('roots_only', 'inbox'):
            if fields.get(key):
                params[key] = 'true'
        path = NODES if action == 'list' else NODES + '/' + args.id + '/sources'
        if action == 'list':
            params['view'] = 'summary'
        rows = client.request(path + '?' + urlencode(params))
        return {'items': [linked(row, True) for row in rows] if action == 'list' else rows,
                'next_skip': args.skip + len(rows) if len(rows) == args.limit else None}
    if action == 'get':
        return linked(client.request(NODES + '/' + args.id))
    body = {k: fields[k] for k in ('kind', 'title', 'body', 'author', 'book_status', 'parent_id', 'source_type', 'source_id') if fields.get(k) is not None}
    if action == 'update':
        if args.unfile and args.parent_id:
            raise ValueError('Choose a parent or --unfile')
        if args.unfile:
            body['parent_id'] = None
        if args.archived:
            body['archived'] = args.archived == 'yes'
        if not body or args.version < 1:
            raise ValueError('Provide changed fields and the current positive version')
        body['expected_version'] = args.version
    node_id = args.id
    if not node_id:
        # Keep a lost creation request repeatable within the same account and branch.
        identity = [client.request('users/me')['id'], args.kind, args.parent_id, args.title.strip()]
        node_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'TimeTracker knowledge ' + json.dumps(identity, ensure_ascii=False)))
    path = NODES + '/' + node_id
    if action in ('link', 'unlink'):
        if not source:
            raise ValueError('Choose a confirmed source to link')
        relation = path + '/sources/' + source + '/' + source_id
        if args.version is not None:
            if args.version < 1:
                raise ValueError('Provide the current positive version')
            relation += '?' + urlencode({'expected_version': args.version})
        written = client.request(relation, 'PUT' if action == 'link' else 'DELETE')
    else:
        written = client.request(path, 'PUT', body)
    saved = client.request(path)
    if written['id'] != node_id or saved['id'] != node_id or saved['version'] < written['version']:
        raise RuntimeError('Write returned but read-back differs; inspect the node before retrying')
    if saved['version'] == written['version'] and saved != written:
        raise RuntimeError('Inconsistent read-back at the same version')
    return linked(saved)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', action='store_true', help='Use the local Docker application API')
    add_commands(parser.add_subparsers(dest='command', required=True))
    args = parser.parse_args()
    try:
        print(json.dumps(run(Client(container=args.container), args), ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, urllib.error.URLError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(str(exc)) from None
