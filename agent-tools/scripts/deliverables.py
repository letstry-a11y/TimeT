"""Commands for agent-managed weekly/monthly deliverables, via the Docker application API."""
import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import subprocess
import uuid
import urllib.error
from urllib.parse import urlencode
from timetracker_client import Client

BEIJING = timezone(timedelta(hours=8))
KINDS = ('week', 'month')


def calendar_date(value):
    return date.fromisoformat(value).isoformat()


def period_start(kind, value):
    day = date.fromisoformat(value)
    first = day - timedelta(days=day.weekday()) if kind == 'week' else day.replace(day=1)
    return first.isoformat()


def contact_time(value):
    if 'T' not in value and ' ' not in value:
        raise argparse.ArgumentTypeError('Provide a date and time, such as 2026-12-17T09:00')
    moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=BEIJING)
    return moment.astimezone(BEIJING).isoformat()


def deadline(value):
    try:
        return {'due_date': calendar_date(value), 'due_at': None}
    except ValueError:
        moment = contact_time(value)
        return {'due_date': moment[:10], 'due_at': moment}


def task_id(value):
    return str(uuid.UUID(value))


def add_goal_selection(parser, categories):
    target = parser.add_mutually_exclusive_group(required=True)
    if categories:
        target.add_argument('--category', choices=categories)
    target.add_argument('--goal-id', type=task_id, help='Explicit quarterly goal ID')


def add_fields(parser, create):
    parser.add_argument('--title', required=create)
    parser.add_argument('--acceptance', required=create, help='What the user will confirm as done')
    parser.add_argument('--next-step')
    parser.add_argument('--parent-id', type=task_id, help='Monthly parent of a weekly milestone')
    parser.add_argument('--plan-id', type=task_id, help='Time plan whose end confirmation covers this task')
    parser.add_argument('--due', type=deadline, help='Date only, or a date and time')
    parser.add_argument('--follow-up', dest='next_followup_at', type=contact_time)
    parser.add_argument('--pause', dest='followup_paused', action='store_const', const=True)
    parser.add_argument('--request-id', help='Reuse for replay of the same intent; generated from payload if omitted')


def add_commands(parent, categories):
    sub = parent.add_parser('deliverable', help=__doc__).add_subparsers(dest='action', required=True)
    p = sub.add_parser('list', help='Browse a week or month, including habits')
    p.add_argument('--kind', choices=KINDS, required=True)
    p.add_argument('--date', type=calendar_date, required=True)
    p = sub.add_parser('get')
    p.add_argument('--id', type=task_id, required=True)
    p = sub.add_parser('create', help='Create a weekly milestone or monthly outcome')
    p.add_argument('--kind', choices=KINDS, required=True)
    p.add_argument('--date', type=calendar_date, required=True, help='A date in the intended period')
    add_goal_selection(p, categories)
    add_fields(p, create=True)
    p = sub.add_parser('update', help='Update latest user-confirmed progress using the version shown by get/list')
    p.add_argument('--id', type=task_id, required=True)
    p.add_argument('--version', type=int, required=True)
    add_fields(p, create=False)
    p.add_argument('--goal-id', type=task_id, help='Change quarterly goal after confirming with the user')
    p.add_argument('--kind', choices=KINDS, help='Change the type of a deliverable')
    p.add_argument('--move-to', dest='period_start', type=calendar_date)
    p.add_argument('--progress', dest='progress_note')
    p.add_argument('--blocker')
    p.add_argument('--status', choices=('todo', 'in_progress', 'done', 'cancelled'))
    p.add_argument('--resume', action='store_true', help='Resume paused follow-up')
    p.add_argument('--followup-state', choices=('pending', 'scheduled'), help='Internal scheduling status')
    p.add_argument('--clear', nargs='+', choices=('due', 'parent_id', 'plan_id', 'blocker',
                   'next_step', 'next_followup_at'), help='Explicitly clear these fields')
    p = sub.add_parser('habit', help='Set weekly frequency on an existing quarterly goal')
    p.add_argument('--date', type=calendar_date, required=True)
    add_goal_selection(p, categories)
    p.add_argument('--frequency', type=int, required=True)
    p.add_argument('--unit', choices=('sessions', 'days'), required=True)
    sub.add_parser('due', help='Read candidates currently eligible for a proactive check-in')
    p = sub.add_parser('for-plan', help='Read open, unsent outcomes associated with a time plan')
    p.add_argument('--plan-id', type=task_id, required=True)
    p = sub.add_parser('claim', help='Reserve one regular check-in after checking live conditions again')
    p.add_argument('--id', type=task_id, required=True)
    p.add_argument('--version', type=int, required=True)
    p.add_argument('--plan-id', type=task_id, help='Combine with the pending plan’s own end confirmation')


def linked(item):
    query = urlencode({'kind': item['kind'], 'date': item['period_start']})
    return {**item, 'url': 'http://localhost:8080/deliverables?' + query + '#task-' + item['id']}


def request_id(action, body):
    content = json.dumps([action, body], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return 'agent-' + hashlib.sha256(content.encode()).hexdigest()


def write_and_read(client, path, method, body):
    written = client.request(path, method, body)
    saved = client.request('deliverables/' + written['id'])
    fields = ('kind', 'period_start', 'title', 'goal_id', 'status', 'due_at', 'due_date', 'next_step',
              'acceptance', 'progress_note', 'next_followup_at', 'followup_state', 'followup_paused')
    inconsistent = saved['version'] == written['version'] and any(saved.get(k) != written.get(k) for k in fields)
    if written['id'] != saved['id'] or saved['version'] < written['version'] or inconsistent:
        raise RuntimeError('Write returned but read-back differs; inspect before retrying')
    return linked(saved)


def run(client, args, goal_for_category):
    if args.action == 'list':
        view = client.request('deliverables?' + urlencode({'kind': args.kind, 'date': args.date}))
        return {**view, 'items': [linked(item) for item in view['items']]}
    if args.action == 'get':
        return linked(client.request('deliverables/' + args.id))
    if args.action in ('due', 'claim', 'for-plan'):
        plan_id = getattr(args, 'plan_id', None)
        path = 'deliverables/for-plan/' + plan_id if plan_id else 'deliverables/followups/due'
        candidates = client.request(path)
        if args.action != 'claim':
            return [linked(item) for item in candidates]
        current = next((item for item in candidates if item['id'] == args.id), None)
        if current is None or current['version'] != args.version:
            return {'claimed': False, 'reason': 'no longer eligible at the selected version'}
        # Each delivery attempt competes with a distinct key. Losing reservations must never authorize a send.
        try:
            command = {'request_id': str(uuid.uuid4()), 'version': args.version, 'followup_state': 'sent'}
            if plan_id:
                command['confirm_plan_id'] = plan_id
            claimed = write_and_read(client, 'deliverables/' + args.id, 'PATCH', command)
        except RuntimeError as error:
            if getattr(error, 'status', None) == 409:
                return {'claimed': False, 'reason': 'another update or delivery won the reservation'}
            raise
        return {'claimed': claimed['followup_state'] == 'sent' and claimed['version'] == args.version + 1,
                'item': claimed}

    if args.action in ('create', 'habit'):
        goal_id = args.goal_id or goal_for_category(args.category, date.fromisoformat(args.date))
        if args.action == 'habit':
            client.request('deliverables/habits/' + goal_id, 'PUT', {'frequency': args.frequency, 'unit': args.unit})
            view = client.request('deliverables?' + urlencode({'kind': 'week', 'date': args.date}))
            habit = next((row for row in view['habits'] if row['goal_id'] == goal_id), None)
            if not habit or habit['frequency'] != args.frequency or habit['unit'] != args.unit:
                raise RuntimeError('Habit frequency differs on read-back; inspect before retrying')
            return habit
        body = {'kind': args.kind, 'period_start': period_start(args.kind, args.date), 'goal_id': goal_id}
        path, method = 'deliverables', 'POST'
    else:
        body = {'version': args.version}
        if args.goal_id:
            body['goal_id'] = args.goal_id
        if args.kind:
            body['kind'] = args.kind
        path, method = 'deliverables/' + args.id, 'PATCH'

    for field in ('title', 'acceptance', 'next_step', 'parent_id', 'plan_id', 'next_followup_at',
                  'followup_paused', 'progress_note', 'blocker', 'status', 'period_start', 'followup_state'):
        value = getattr(args, field, None)
        if value is not None:
            body[field] = value
    if args.due is not None:
        body.update(args.due)
    for field in getattr(args, 'clear', None) or []:
        fields = ('due_date', 'due_at') if field == 'due' else (field,)
        if any(key in body for key in fields):
            raise ValueError('Conflicting set and clear for ' + field)
        body.update(dict.fromkeys(fields))
    if getattr(args, 'resume', False):
        if args.followup_paused:
            raise ValueError('Choose pause or resume')
        body['followup_paused'] = False
    if args.action == 'update' and len(body) == 1:
        raise ValueError('Provide the fields to update')
    body['request_id'] = args.request_id or request_id(path, body)
    return write_and_read(client, path, method, body)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', action='store_true', help='Use the local timetracker_backend container')
    add_commands(parser.add_subparsers(required=True), categories=())
    args = parser.parse_args()
    try:
        result = run(Client(container=args.container), args, goal_for_category=None)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, urllib.error.URLError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(str(exc)) from None
