import argparse
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import deliverables
from timetracker_client import ApiError

ID = '12512749-aa88-41f9-b208-bd0790f1a1ca'
GOAL = '261f38e2-c8fc-462a-9dfd-7358e8b8f364'


class Api:
    """In-memory application boundary. No filesystem, container, credentials or time records."""
    def __init__(self):
        self.requests = []
        self.item = None
        self.seen = {}
        self.habits = []
        self.due = False

    def request(self, path, method='GET', body=None):
        self.requests.append((path, method, deepcopy(body)))
        if path == 'deliverables/followups/due':
            return [deepcopy(self.item)] if self.due else []
        if path.startswith('deliverables/for-plan/'):
            if self.item['plan_id'] == path.split('/')[-1] and self.item['followup_state'] != 'sent':
                return [deepcopy(self.item)]
            return []
        if path.startswith('deliverables?'):
            return {'items': [deepcopy(self.item)] if self.item else [], 'habits': self.habits}
        if path.startswith('deliverables/habits/') and method == 'PUT':
            self.habits = [{'goal_id': path.split('/')[-1], **body}]
            return self.habits[0]
        if method == 'POST':
            key = body['request_id']
            if key not in self.seen:
                self.item = dict(body, id=ID, version=1, followup_state='scheduled')
                self.seen[key] = ID
        elif method == 'PATCH':
            if body['request_id'] not in self.seen:
                if self.item['version'] != body['version']:
                    raise RuntimeError('HTTP 409')
                self.item.update(body)
                self.item['version'] += 1
                self.seen[body['request_id']] = ID
            self.due = False
        return deepcopy(self.item)


class DeliverablesTest(unittest.TestCase):
    def setUp(self):
        self.parser = argparse.ArgumentParser()
        deliverables.add_commands(self.parser.add_subparsers(required=True), ['reading'])
        self.api = Api()

    def run_command(self, *args):
        parsed = self.parser.parse_args(['deliverable', *args])
        return deliverables.run(self.api, parsed, lambda category, day: GOAL)

    def create(self, *options):
        return self.run_command('create', '--kind', 'week', '--date', '2026-11-30',
                                '--category', 'reading', '--title', 'Send notes',
                                '--acceptance', 'Sent to teacher', *options)

    def test_retry_and_deep_link(self):
        first = self.create('--due', '2026-12-04T17:00')
        self.assertEqual(self.create('--due', '2026-12-04T17:00'), first)
        self.assertEqual(len(self.api.seen), 1)
        self.assertEqual(first['goal_id'], GOAL)
        self.assertEqual(first['due_at'], '2026-12-04T17:00:00+08:00')
        self.assertTrue(first['url'].endswith('kind=week&date=2026-11-30#task-' + ID))
        self.assertEqual(self.api.requests[-1][:2], ('deliverables/' + ID, 'GET'))

    def test_update_deadline_only_does_not_move_or_contact_at_midnight(self):
        self.create('--due', '2026-12-04T17:00')
        task = self.run_command('update', '--id', ID, '--version', '1', '--due', '2026-12-07')
        self.assertIsNone(task['due_at'])
        self.assertEqual(task['period_start'], '2026-11-30')
        with self.assertRaises(RuntimeError):
            self.run_command('update', '--id', ID, '--version', '1', '--status', 'done')

    def test_duplicate_creation_with_different_anchor_in_same_week(self):
        a = self.create()
        b = self.run_command('create', '--kind', 'week', '--date', '2026-12-02', '--category', 'reading',
                             '--title', 'Send notes', '--acceptance', 'Sent to teacher')
        self.assertEqual(a, b)
        self.assertEqual(len(self.api.seen), 1)

    def test_explicit_wait_snooze_and_complete(self):
        self.create()
        changed = self.run_command('update', '--id', ID, '--version', '1', '--progress', 'Sent',
                                   '--next-step', 'Check reply', '--blocker', 'Waiting for feedback',
                                   '--follow-up', '2026-12-03T01:00Z')
        self.assertEqual(changed['next_followup_at'], '2026-12-03T09:00:00+08:00')
        self.assertEqual(changed['blocker'], 'Waiting for feedback')
        with self.assertRaises(ValueError):
            self.run_command('update', '--id', ID, '--version', '2', '--pause', '--resume')
        result = self.run_command('update', '--id', ID, '--version', '2', '--clear', 'blocker',
                                  '--status', 'done')
        self.assertIsNone(result['blocker'])
        self.assertEqual(result['status'], 'done')
        self.assertFalse(any('timelogs' in path for path, _, _ in self.api.requests))

    def test_ordinary_dispatch_requires_live_eligibility(self):
        self.create()
        self.api.due = True
        self.assertFalse(self.run_command('claim', '--id', ID, '--version', '2')['claimed'])
        self.assertTrue(self.run_command('claim', '--id', ID, '--version', '1')['claimed'])
        self.assertFalse(self.run_command('claim', '--id', ID, '--version', '1')['claimed'])
        self.assertEqual(sum(method == 'PATCH' for _, method, _ in self.api.requests), 1)

    def test_habit_read_back_and_month_view(self):
        habit = self.run_command('habit', '--date', '2026-11-30', '--goal-id', GOAL,
                                 '--frequency', '3', '--unit', 'days')
        view = self.run_command('list', '--kind', 'month', '--date', '2026-12-01')
        self.assertEqual(view['habits'], [habit])
        self.assertEqual(len(self.api.seen), 0)

    def test_plan_end_claim_uses_plan_receipt(self):
        self.create('--plan-id', GOAL)
        self.assertEqual(self.run_command('for-plan', '--plan-id', GOAL)[0]['id'], ID)
        result = self.run_command('claim', '--id', ID, '--version', '1', '--plan-id', GOAL)
        self.assertTrue(result['claimed'])
        self.assertEqual(self.api.requests[-2][2]['confirm_plan_id'], GOAL)
        self.assertEqual(self.run_command('for-plan', '--plan-id', GOAL), [])

    def test_concurrent_claim_conflict_is_silent(self):
        self.create()
        self.api.due = True
        request = self.api.request

        def raced(path, method='GET', body=None):
            if method == 'PATCH':
                raise ApiError(409, 'Version conflict')
            return request(path, method, body)

        self.api.request = raced
        self.assertFalse(self.run_command('claim', '--id', ID, '--version', '1')['claimed'])


if __name__ == '__main__':
    unittest.main()
