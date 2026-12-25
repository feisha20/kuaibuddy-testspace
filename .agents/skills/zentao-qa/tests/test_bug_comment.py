"""使用合成数据验证Bug添加备注、操作历史读取及防重边界，不连接禅道。"""
import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('qa_comment', Path(__file__).resolve().parents[1] / 'scripts/zentao_qa.py')
qa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qa)


def operation(comment='<p>补充核查结论。</p>'):
    return {
        'key': 'bug-40-comment-1',
        'action': 'bug.comment',
        'targetId': 40,
        'expected': {'storyId': 10, 'lastEditedDate': '2026-12-22 10:00:00'},
        'data': {'comment': comment},
    }


class Client:
    url = 'https://example.invalid/zentao'

    def __init__(self, actions_as_dict=False):
        self.bug = {
            'id': '40',
            'story': '10',
            'status': 'active',
            'assignedTo': 'wlx',
            'deleted': '0',
            'lastEditedDate': '2026-12-22 10:00:00',
            'pri': '2',
            'severity': '3',
            'type': 'security',
        }
        self.actions = [
            {
                'id': '100',
                'objectType': 'bug',
                'objectID': '40',
                'actor': 'alice',
                'action': 'opened',
                'date': '2026-12-22 09:50:00',
                'comment': '',
            }
        ]
        self.actions_as_dict = actions_as_dict
        self.writes = []
        self.uncertain = False
        self.missing_action_id = False
        self.bad_verify_missing = False
        self.bad_verify_text = False
        self.transform_comment = None

    def detail(self, kind, oid):
        assert (kind, oid) == ('bug', 40)
        return copy.deepcopy(self.bug)

    def request(self, method, path, data=None, params=None):
        if method == 'GET' and path == '/bugs/40':
            actions = copy.deepcopy(self.actions)
            if self.bad_verify_missing:
                actions = [a for a in actions if str(a['id']) != '201']
            if self.bad_verify_text:
                for a in actions:
                    if str(a['id']) == '201':
                        a['comment'] = '<p>被篡改的备注</p>'
            if self.actions_as_dict:
                actions = {str(a['id']): a for a in actions}
            return {'status': 'success', 'bug': copy.deepcopy(self.bug), 'actions': actions}

        assert (method, path) == ('POST', '/actions/comment')
        assert params == [('objectType', 'bug'), ('objectID', 40)]
        assert set(data) == {'comment'}
        self.writes.append({'data': copy.deepcopy(data), 'params': list(params)})
        if self.uncertain:
            raise qa.QAError('UNCERTAIN_WRITE', '模拟响应丢失', uncertain=True)
        if self.missing_action_id:
            return {'status': 'success'}
        stored = self.transform_comment(data['comment']) if self.transform_comment else data['comment']
        self.actions.append({
            'id': '201',
            'objectType': 'bug',
            'objectID': '40',
            'actor': 'linjt',
            'action': 'commented',
            'date': '2026-12-22 10:05:00',
            'comment': stored,
        })
        return {'status': 'success', 'data': 201}


class Tests(unittest.TestCase):
    def test_comment_and_repeat(self):
        for status in ('active', 'resolved', 'closed'):
            for as_dict in (False, True):
                with self.subTest(status=status, as_dict=as_dict), tempfile.TemporaryDirectory() as folder:
                    client = Client(actions_as_dict=as_dict)
                    client.bug['status'] = status
                    op = operation()
                    qa.validate_operation(op)
                    journal = qa.Journal(Path(folder) / 'journal.sqlite3')
                    plan = {'schemaVersion': 1, 'operations': [op]}
                    first = qa.apply_plan(client, plan, journal, 'linjt')
                    self.assertTrue(first['ok'])
                    self.assertEqual(first['completed'][0]['remote']['actionId'], 201)
                    self.assertEqual(first['completed'][0]['remote']['action'], 'commented')
                    second = qa.apply_plan(client, plan, journal, 'linjt')
                    self.assertEqual(second['completed'][0]['state'], 'already_applied')
                    self.assertEqual(len(client.writes), 1)
                    self.assertEqual(client.bug['status'], status)
                    self.assertEqual(client.bug['pri'], '2')

    def test_html_block_whitespace_normalization(self):
        with tempfile.TemporaryDirectory() as folder:
            client = Client()
            client.transform_comment = lambda text: text.replace('\n', '')
            rich_comment = '<p><strong>标题</strong></p>\n<ul>\n<li><strong>问题</strong>：说明</li>\n</ul>'
            op = operation(comment=rich_comment)
            qa.validate_operation(op)
            journal = qa.Journal(Path(folder) / 'journal.sqlite3')
            result = qa.apply_plan(client, {'schemaVersion': 1, 'operations': [op]}, journal, 'linjt')
            self.assertTrue(result['ok'])
            self.assertEqual(result['completed'][0]['remote']['actionId'], 201)

    def test_invalid_plan(self):
        op_no_target = operation()
        del op_no_target['targetId']
        with self.assertRaises(qa.QAError):
            qa.validate_operation(op_no_target)
        for field in ('storyId', 'lastEditedDate'):
            op = operation()
            del op['expected'][field]
            with self.subTest(missing_expected=field), self.assertRaises(qa.QAError):
                qa.validate_operation(op)
        for bad_expected in ({'status': 'active'}, {'executionId': 852}):
            op = operation()
            op['expected'].update(bad_expected)
            with self.subTest(bad_expected=bad_expected), self.assertRaises(qa.QAError):
                qa.validate_operation(op)
        for value in ('', '   ', None, 123):
            op = operation(comment=value)
            with self.subTest(comment=value), self.assertRaises(qa.QAError):
                qa.validate_operation(op)
        op_extra = operation()
        op_extra['data']['extra'] = 'x'
        with self.assertRaises(qa.QAError):
            qa.validate_operation(op_extra)

    def test_conflicts_do_not_write(self):
        for field, value in (('deleted', '1'), ('story', '11'), ('lastEditedDate', '2026-12-22 10:01:00')):
            client = Client()
            client.bug[field] = value
            with self.subTest(field=field), self.assertRaises(qa.QAError) as ctx:
                qa.submit(client, operation())
            self.assertEqual(ctx.exception.code, 'CONFLICT')
            self.assertEqual(client.writes, [])

    def test_verification_failure_only_rechecks(self):
        for mode in ('missing', 'text'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                client = Client()
                if mode == 'missing':
                    client.bad_verify_missing = True
                else:
                    client.bad_verify_text = True
                journal = qa.Journal(Path(folder) / 'journal.sqlite3')
                plan = {'schemaVersion': 1, 'operations': [operation()]}
                first = qa.apply_plan(client, plan, journal, 'linjt')
                self.assertFalse(first['ok'])
                self.assertEqual(first['failed']['code'], 'VERIFY_FAILED')
                client.bad_verify_missing = False
                client.bad_verify_text = False
                second = qa.apply_plan(client, plan, journal, 'linjt')
                self.assertTrue(second['ok'])
                self.assertEqual(len(client.writes), 1)

    def test_uncertain_write_never_resends(self):
        for missing_id in (False, True):
            with self.subTest(missing_id=missing_id), tempfile.TemporaryDirectory() as folder:
                client = Client()
                client.uncertain = not missing_id
                client.missing_action_id = missing_id
                journal = qa.Journal(Path(folder) / 'journal.sqlite3')
                plan = {'schemaVersion': 1, 'operations': [operation()]}
                first = qa.apply_plan(client, plan, journal, 'linjt')
                self.assertFalse(first['ok'])
                with self.assertRaises(qa.QAError) as ctx:
                    qa.apply_plan(client, plan, journal, 'linjt')
                self.assertEqual(ctx.exception.code, 'UNCERTAIN_WRITE')
                self.assertEqual(len(client.writes), 1)

    def test_changed_original_field_fails_verification(self):
        for field, value in (('pri', '1'), ('status', 'resolved')):
            with self.subTest(field=field):
                client, op = Client(), operation()
                remote = qa.submit(client, op)
                client.bug[field] = value
                with self.assertRaises(qa.QAError) as ctx:
                    qa.verify(client, op, remote)
                self.assertEqual(ctx.exception.code, 'VERIFY_FAILED')

    def test_read_bugactions(self):
        client = Client()
        bug, actions = qa.bug_actions_info(client, 40)
        self.assertEqual(bug['id'], '40')
        self.assertEqual(len(actions), 1)
        orig = qa.configured
        try:
            qa.configured = lambda args: (client, 'linjt')
            args = qa.parser().parse_args(['read', 'bugactions', '--id', '40'])
            result = qa.run(args)
            self.assertTrue(result['ok'])
            self.assertEqual(result['data']['bugId'], 40)
            self.assertEqual(result['data']['status'], 'active')
            self.assertEqual(result['data']['lastEditedDate'], '2026-12-22 10:00:00')
            self.assertEqual(result['data']['actions'][0]['action'], 'opened')
        finally:
            qa.configured = orig


if __name__ == '__main__':
    unittest.main()
