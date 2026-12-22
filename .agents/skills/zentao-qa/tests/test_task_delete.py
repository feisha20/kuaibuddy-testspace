"""使用合成数据验证删除任务及父子防级联保护，不连接禅道。"""
import copy
import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('qa_delete', Path(__file__).resolve().parents[1] / 'scripts/zentao_qa.py')
qa = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(qa)


def operation(tid=36090):
    return {
        'key': f'exec-884-delete-task-{tid}',
        'action': 'task.delete',
        'targetId': tid,
        'expected': {
            'executionId': 884,
            'storyId': 0,
            'status': 'closed',
            'lastEditedDate': '2026-12-18 15:31:12',
        },
        'data': {'reason': '按用户确认删除冲刺884中已关闭的私有化部署任务'},
    }


class Client:
    url = 'https://example.invalid/zentao'

    def __init__(self, task_type='devel'):
        self.task = {
            'id': '36090',
            'execution': '884',
            'parent': '36089',
            'isParent': '0',
            'story': '0',
            'type': task_type,
            'status': 'closed',
            'deleted': '0',
            'lastEditedDate': '2026-12-18 15:31:12',
            'children': {},
        }
        self.writes = []
        self.uncertain = False
        self.bad_verify = False
        self.not_found_after_delete = False
        self.unrelated_verify_error = False
        self.still_in_execution = False
        self.last_failure = None

    def detail(self, kind, oid):
        assert (kind, oid) == ('task', 36090)
        self.last_failure = None
        if self.writes and self.unrelated_verify_error:
            self.last_failure = {'message': 'Access denied.'}
            raise qa.QAError('BUSINESS_ERROR', '模拟无权限错误')
        if self.writes and self.not_found_after_delete:
            self.last_failure = {'message': 'Task does not exist.'}
            raise qa.QAError('BUSINESS_ERROR', '模拟任务不存在')
        value = copy.deepcopy(self.task)
        if self.bad_verify and self.writes:
            value['deleted'] = '0'
        return value

    def listing(self, path, key, all_pages=False):
        assert (path, key, all_pages) == ('/executions/884/tasks', 'tasks', True)
        items = [{'id': '36090'}] if self.still_in_execution else [{'id': '36091'}]
        return {'items': items, 'pager': None, 'complete': True}

    def request(self, method, path, data):
        assert (method, path) == ('DELETE', '/tasks/36090')
        assert data == {}
        self.writes.append(copy.deepcopy(data))
        self.task['deleted'] = '1'
        if self.uncertain:
            raise qa.QAError('UNCERTAIN_WRITE', '模拟响应丢失', uncertain=True)
        return {'status': 'success'}


class Tests(unittest.TestCase):
    def test_delete_leaf_and_repeat(self):
        for task_type in ('devel', 'misc', 'test'):
            with self.subTest(task_type=task_type), tempfile.TemporaryDirectory() as folder:
                client, op = Client(task_type=task_type), operation()
                qa.validate_operation(op)
                journal = qa.Journal(Path(folder) / 'journal.sqlite3')
                plan = {'schemaVersion': 1, 'operations': [op]}
                first = qa.apply_plan(client, plan, journal, 'linjt')
                self.assertTrue(first['ok'])
                self.assertEqual(first['completed'][0]['remote']['deleted'], True)
                second = qa.apply_plan(client, plan, journal, 'linjt')
                self.assertEqual(second['completed'][0]['state'], 'already_applied')
                self.assertEqual(len(client.writes), 1)

    def test_invalid_plan(self):
        for field in ('executionId', 'storyId', 'status', 'lastEditedDate'):
            op = operation()
            del op['expected'][field]
            with self.subTest(missing_expected=field), self.assertRaises(qa.QAError):
                qa.validate_operation(op)
        op_no_target = operation()
        del op_no_target['targetId']
        with self.assertRaises(qa.QAError):
            qa.validate_operation(op_no_target)
        for bad_reason in ('', '   ', None, 123):
            op = operation()
            op['data']['reason'] = bad_reason
            with self.subTest(bad_reason=bad_reason), self.assertRaises(qa.QAError):
                qa.validate_operation(op)
        op_extra_data = operation()
        op_extra_data['data']['extra'] = 'x'
        with self.assertRaises(qa.QAError):
            qa.validate_operation(op_extra_data)
        op_extra_expected = operation()
        op_extra_expected['expected']['extra'] = 'x'
        with self.assertRaises(qa.QAError):
            qa.validate_operation(op_extra_expected)
        bug_op = {
            'key': 'bug-40-close',
            'action': 'bug.close',
            'targetId': 40,
            'expected': {'storyId': 10, 'status': 'resolved', 'executionId': 884, 'lastEditedDate': '2026-11-12 10:00:00'},
            'data': {'comment': '关闭'},
        }
        with self.assertRaises(qa.QAError):
            qa.validate_operation(bug_op)

    def test_conflicts_and_parent_guard_do_not_write(self):
        cases = [
            ('deleted', '1'),
            ('execution', '999'),
            ('status', 'done'),
            ('story', '123'),
            ('lastEditedDate', '2026-12-19 00:00:00'),
            ('isParent', '1'),
            ('children', {'36091': {'id': '36091', 'deleted': '0'}}),
            ('children', [{'id': '36091', 'deleted': '0'}]),
        ]
        for field, value in cases:
            with self.subTest(field=field, value=value):
                client = Client()
                client.task[field] = value
                with self.assertRaises(qa.QAError) as ctx:
                    qa.submit(client, operation())
                self.assertIn(ctx.exception.code, {'CONFLICT', 'SCOPE_MISMATCH'})
                self.assertEqual(client.writes, [])

    def test_verification_failure_only_rechecks(self):
        with tempfile.TemporaryDirectory() as folder:
            client = Client()
            client.bad_verify = True
            journal = qa.Journal(Path(folder) / 'journal.sqlite3')
            plan = {'schemaVersion': 1, 'operations': [operation()]}
            first = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertEqual(first['failed']['code'], 'VERIFY_FAILED')
            client.bad_verify = False
            second = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertTrue(second['ok'])
            self.assertEqual(len(client.writes), 1)

    def test_uncertain_write_never_resends(self):
        with tempfile.TemporaryDirectory() as folder:
            client = Client()
            client.uncertain = True
            journal = qa.Journal(Path(folder) / 'journal.sqlite3')
            plan = {'schemaVersion': 1, 'operations': [operation()]}
            first = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertFalse(first['ok'])
            with self.assertRaises(qa.QAError) as ctx:
                qa.apply_plan(client, plan, journal, 'linjt')
            self.assertEqual(ctx.exception.code, 'UNCERTAIN_WRITE')
            self.assertEqual(len(client.writes), 1)

    def test_delete_verified_via_not_found_and_execution_listing(self):
        with tempfile.TemporaryDirectory() as folder:
            client = Client()
            client.not_found_after_delete = True
            journal = qa.Journal(Path(folder) / 'journal.sqlite3')
            plan = {'schemaVersion': 1, 'operations': [operation()]}
            first = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertTrue(first['ok'])
            self.assertEqual(first['completed'][0]['remote']['verifyMode'], 'not_found_and_absent_from_execution')
            second = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertEqual(second['completed'][0]['state'], 'already_applied')
            self.assertEqual(len(client.writes), 1)

    def test_not_found_but_still_in_execution_fails_verify(self):
        with tempfile.TemporaryDirectory() as folder:
            client = Client()
            client.not_found_after_delete = True
            client.still_in_execution = True
            journal = qa.Journal(Path(folder) / 'journal.sqlite3')
            plan = {'schemaVersion': 1, 'operations': [operation()]}
            res = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertFalse(res['ok'])
            self.assertEqual(res['failed']['code'], 'VERIFY_FAILED')

    def test_unrelated_business_error_in_verify_does_not_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            client = Client()
            client.unrelated_verify_error = True
            journal = qa.Journal(Path(folder) / 'journal.sqlite3')
            plan = {'schemaVersion': 1, 'operations': [operation()]}
            res = qa.apply_plan(client, plan, journal, 'linjt')
            self.assertFalse(res['ok'])
            self.assertEqual(res['failed']['code'], 'BUSINESS_ERROR')


if __name__ == '__main__':
    unittest.main()
