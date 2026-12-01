import argparse
from pathlib import Path
import sys
import unittest
from tempfile import TemporaryDirectory
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import knowledge


class MemoryAPI:
    def __init__(self):
        self.user = str(uuid4())
        self.writes = []
        self.records = {}

    def request(self, path, method='GET', body=None):
        if path == 'users/me':
            return {'id': self.user}
        if path == 'conversation/messages':
            self.writes.append(body)
            return {**body, 'text': body['text'].strip(), 'reply': {'status': 'saved'}}
        if '?' in path and method == 'GET':
            return list(self.records.values())
        uid = path.split('?')[0].split('/')[2]
        if method == 'DELETE':
            self.writes.append((path, body))
            self.records[uid]['source_count'] = 0
        if method == 'PUT':
            self.writes.append((path, body))
            if '/sources/' in path:
                self.records[uid]['source_count'] = 1
            elif uid not in self.records or body.get('expected_version'):
                self.records[uid] = {**self.records.get(uid, {}), **body, 'id': uid, 'version': 1 + body.get('expected_version', 0)}
        return self.records[uid].copy()


class KnowledgeCommands(unittest.TestCase):
    def setUp(self):
        self.client = MemoryAPI()
        self.parser = argparse.ArgumentParser()
        knowledge.add_commands(self.parser.add_subparsers(dest='command', required=True))

    def invoke(self, *argv):
        return knowledge.run(self.client, self.parser.parse_args(argv))

    def test_safe_repeat_and_account_scope(self):
        args = ('knowledge', 'add', '--kind', 'book', '--title', '习惯')
        first = self.invoke(*args)
        self.assertEqual(self.invoke(*args)['id'], first['id'])
        self.assertEqual(first['url'], knowledge.SITE + first['id'])
        self.client.user = str(uuid4())
        self.assertNotEqual(self.invoke(*args)['id'], first['id'])

    def test_compact_search_and_update(self):
        row = self.invoke('knowledge','add','--kind','insight','--title','观察','--body','长正文')
        compact = self.invoke('knowledge','list','--q','观察','--limit','1')
        self.assertEqual(compact['next_skip'], 1)
        self.assertNotIn('body', compact['items'][0])
        updated = self.invoke('knowledge','update','--id',row['id'],'--version','1','--unfile','--body','新心得')
        self.assertEqual(updated['body'], '新心得')
        self.assertEqual(updated['version'], 2)
        with self.assertRaises(ValueError):
            self.invoke('knowledge','update','--id',row['id'],'--version','1')
        self.assertEqual(len(self.client.writes), 2)

    def test_export_is_atomic_on_transport_failure(self):
        uid = str(uuid4())
        def stream(path, out):
            self.assertIn('/' + uid + '/export?scope=branch', path)
            out.write('阅读方法'.encode())
        def interrupted(path, out):
            out.write(b'partial')
            raise RuntimeError('Disconnected')
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'reading.md'
            args = ('knowledge','export','--id',uid,'--scope','branch','--output',str(target))
            self.client.download_markdown = stream
            result = self.invoke(*args)
            self.assertEqual(result['bytes'], len('阅读方法'.encode()))
            self.client.download_markdown = interrupted
            with self.assertRaises(RuntimeError):
                self.invoke(*args)
            self.assertEqual(target.read_text(), '阅读方法')
            self.assertEqual(list(target.parent.iterdir()), [target])

    def test_source_and_chat_receipts(self):
        row = self.invoke('knowledge','add','--kind','book','--title','阅读方法')
        with self.assertRaises(ValueError):
            self.invoke('knowledge','link','--id',row['id'],'--source-type','timelog')
        source = str(uuid4())
        saved = self.invoke('knowledge','link','--id',row['id'],'--source-type','activity','--source-id',source)
        self.assertEqual(saved['source_count'], 1)
        undone = self.invoke('knowledge','unlink','--id',row['id'],'--version','1','--source-type','activity','--source-id',source)
        self.assertEqual(undone['source_count'], 0)
        self.assertIn('expected_version=1', self.client.writes[-1][0])
        mid = str(uuid4())
        receipt = self.invoke('chat','--text','查看书架','--request-id',mid,'--node-id',row['id'])
        self.assertEqual(receipt['client_message_id'], mid)
        self.assertEqual(receipt['context_node_id'], row['id'])

    def test_history_and_period_query_preserve_explicit_cursors_and_filters(self):
        calls = []
        def read(path):
            calls.append(urlsplit(path))
            return {"items": [], "has_more": False} if path.startswith("conversation/") else []
        self.client.request = read
        self.assertEqual(self.invoke("history", "--after", "0"), {"items": [], "has_more": False})
        self.assertEqual(parse_qs(calls[-1].query), {"after": ["0"], "limit": ["5"]})
        self.invoke("knowledge", "list", "--period-basis", "source", "--from-day", "2025-12-01",
                    "--to-day", "2025-12-07", "--source-type", "timelog", "--archived", "all")
        params = parse_qs(calls[-1].query)
        self.assertEqual((params["period_basis"], params["from_day"], params["source_type"]), (["source"], ["2025-12-01"], ["timelog"]))
        with self.assertRaises(ValueError):
            self.invoke("knowledge", "list", "--period-basis", "added")
        self.assertEqual(len(calls), 2)
