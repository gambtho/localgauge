import contextlib
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from difflib import unified_diff
from pathlib import Path
from unittest import mock

from evals import check_real_task_names
from evals.check_real_task_names import _go_configurations, _go_report, _go_run, build_go_checker, grade_names
from evals.real_task_python_names import check_python
from tests.test_eval_real_tasks import VALID_MANIFEST, write_manifest


class PythonHiddenNamesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.start = Path(directory.name) / 'start'
        self.reference = Path(directory.name) / 'reference'
        self.start.mkdir()
        self.reference.mkdir()
        original = 'class Client:\n    def fetch(self) -> str:\n        return ""\n'
        (self.start/'package.py').write_text(original)
        (self.reference/'package.py').write_text(original + '''
    def flush(self, count: int) -> None:
        pass
    def _private(self) -> None:
        pass
''')

    def report(self, source, prompt=''):
        (self.reference/'test_contract.py').write_text(source)
        return grade_names(check_python(self.reference, self.start, ['test_contract.py']), prompt)

    def test_resolves_an_import_alias_and_instance_attribute(self):
        report = self.report('from package import Client as C\nclient = C()\nclient.fetch()\n')
        self.assertTrue(report['pass'])
        self.assertEqual([ref['name'] for ref in report['files']['test_contract.py']['references']],
                         ['Client', 'Client.fetch'])

    def test_new_signature_is_required_and_internal_name_never_qualifies(self):
        source = 'from package import Client\nClient().flush(2)\n'
        self.assertFalse(self.report(source, '`Client.flush`')['pass'])
        self.assertTrue(self.report(source, '`def Client.flush(self, count: int) -> None`')['pass'])
        self.assertFalse(self.report('from package import Client\nClient()._private()\n',
                                     '`def Client._private(self) -> None`')['pass'])

    def test_changed_function_requires_the_new_signature(self):
        (self.start/'package.py').write_text('def fetch(): ...\n')
        (self.reference/'package.py').write_text('def fetch(limit, *, strict): ...\n')
        source = 'from package import fetch\nfetch(2, strict=True)\n'
        self.assertFalse(self.report(source)['pass'])
        self.assertFalse(self.report(source, '`def fetch()`')['pass'])
        self.assertTrue(self.report(source, '`def fetch(limit, *, strict)`')['pass'])

    def test_class_contract_includes_changed_bases(self):
        common = 'class Base: ...\nclass Other: ...\n'
        (self.start/'package.py').write_text(common + 'class Client(Base): ...\n')
        (self.reference/'package.py').write_text(common + 'class Client(Other): ...\n')
        source = 'from package import Client\nClient()\n'
        self.assertFalse(self.report(source)['pass'])
        self.assertFalse(self.report(source, '`class Client`')['pass'])
        self.assertTrue(self.report(source, '`class Client(Other)`')['pass'])

    def test_builtin_and_stdlib_calls_do_not_erase_local_receivers(self):
        for root in (self.start, self.reference):
            with (root/'package.py').open('a') as f:
                f.write('\ndef clients() -> list[Client]: ...\n'
                        'async def fetch_client() -> Client: ...\n'
                        'def bare_list() -> list: ...\n'
                        'def bare_dict() -> dict: ...\n')
        prefix = 'from package import clients, fetch_client, bare_list, bare_dict\n'
        examples = (
            'next(iter(clients())).flush(2)',
            'sorted(clients())[0].flush(2)',
            'for _, client in enumerate(clients()): client.flush(2)',
            'import copy\ncopy.copy(clients()[0]).flush(2)',
            'import asyncio\nasyncio.run(fetch_client()).flush(2)',
            'bare_list()[0].flush(2)',
            'bare_dict()["client"].flush(2)',
            'next(iter(clients() if enabled else [])).flush(2)',
            'next(iter(enabled and clients())).flush(2)',
            'import copy\ncopy.copy(x=clients()[0]).flush(2)',
            'dict(**{"client": clients()[0]}, **{})["client"].flush(2)',
        )
        for code in examples:
            with self.subTest(code=code):
                result = self.report(prefix + code)
                self.assertFalse(result['pass'])
                self.assertIn('cannot resolve attribute flush', result['files']['test_contract.py']['unresolved'][0])
        self.assertTrue(self.report('next(iter(sorted(["b", "a"]))).strip()')['pass'])
        self.assertTrue(self.report('from pathlib import Path\nPath(__file__).exists()')['pass'])

    def test_project_receivers_are_not_erased_by_containers_or_third_party_calls(self):
        prefix = 'from package import Client\n'
        for code in (
            'clients = []\nclients.append(Client())\nclients[0].flush(1)',
            'clients = {}\nclients["main"] = Client()\nclients["main"].flush(1)',
            'clients = list()\nclients.append(Client())\nclients.pop().flush(1)',
            'clients = dict()\nclients["main"] = Client()\nclients.get("main").flush(1)',
            'import attr\nattr.evolve(Client()).flush(1)',
            'from attr import evolve\nevolve(obj=Client()).flush(1)',
        ):
            with self.subTest(code=code):
                row = self.report(prefix + code)['files']['test_contract.py']
                self.assertTrue(any('attribute flush' in msg for msg in row['unresolved']), row)

    def test_dataclass_field_addition_changes_constructor_contract(self):
        common = 'from dataclasses import dataclass as record\n@record\nclass Client:\n    a: int\n'
        (self.start/'package.py').write_text(common)
        (self.reference/'package.py').write_text(common + '    b: int = 2\n')
        source = 'from package import Client\nClient(1, b=2)'
        report = self.report(source)
        self.assertFalse(report['pass'], report)
        self.assertTrue(self.report(source, '```python\n@record\nclass Client:\n    a: int\n    b: int = 2\n```')['pass'])

    def test_added_decorator_changes_the_callable_contract(self):
        common = 'def wrap(fn): return fn\n'
        (self.start/'package.py').write_text(common + 'def fetch(): pass\n')
        (self.reference/'package.py').write_text(common + '@wrap\ndef fetch(): pass\n')
        source = 'from package import fetch\nfetch()'
        self.assertFalse(self.report(source, '`def fetch()`')['pass'])
        self.assertTrue(self.report(source, '```python\n@wrap\ndef fetch()\n```')['pass'])

    def test_pytest_exception_info_preserves_the_project_exception_type(self):
        (self.start/'package.py').write_text('class Failure(Exception): pass\n')
        (self.reference/'package.py').write_text('class Failure(Exception):\n    code: int = 1\n')
        source = '''from pytest import raises as expect
from package import Failure
with expect(Failure) as info:
    raise Failure()
assert info.value.code == 1
'''
        row = self.report(source)['files']['test_contract.py']
        self.assertIn(('Failure.code', 'missing-contract'), [(r['name'], r['status']) for r in row['references']])
        self.assertTrue(self.report(source, '`Failure.code: int`')['pass'])

    def test_lambda_and_getattr_alias_keep_local_references(self):
        for code in ('identity = lambda x: x\nidentity(Client()).flush(2)',
                     'lookup = getattr\nlookup(Client(), "flush")(2)'):
            with self.subTest(code=code):
                source = 'from package import Client\n' + code
                result = self.report(source)
                self.assertFalse(result['pass'])
                self.assertIn('Client.flush', [r['name'] for r in result['files']['test_contract.py']['references']])
                self.assertTrue(self.report(source, '`def Client.flush(self, count: int) -> None`')['pass'])

    def test_imported_hidden_helper_does_not_count_as_external(self):
        (self.reference/'helper.py').write_text('from package import Client\ndef make(): return Client()\n')
        (self.reference/'test_contract.py').write_text('from helper import make\nmake().flush(2)\n')
        result = grade_names(check_python(self.reference, self.start, ['test_contract.py', 'helper.py']), '')
        self.assertFalse(result['pass'])
        self.assertIn('cannot resolve import from hidden file: helper.make',
                      result['files']['test_contract.py']['unresolved'][0])

    def test_dynamic_attribute_is_listed_not_guessed(self):
        report = self.report('from package import Client\ngetattr(Client(), input())()\n')
        self.assertFalse(report['pass'])
        self.assertIn('dynamic getattr attribute input()', report['files']['test_contract.py']['unresolved'][0])

    def test_resolves_qualified_return_annotation_and_inherited_property(self):
        subject = '''import typing as t
if t.TYPE_CHECKING:
    import model as m
class Base:
    @property
    def client(self) -> m.Client[str]:
        return m.Client()
class View(Base):
    pass
'''
        for root in (self.start, self.reference):
            (root/'model.py').write_text((root/'package.py').read_text())
            (root/'view.py').write_text(subject)
        report = self.report('from view import View\nView().client.fetch()\n')
        self.assertTrue(report['pass'], report)
        self.assertEqual({r['name'] for r in report['files']['test_contract.py']['references']},
                         {'Client', 'Client.fetch', 'View', 'Base.client'})

    def test_lazy_reexport_is_resolved_only_when_static_branch_is_guaranteed(self):
        for root in (self.start, self.reference):
            (root/'lazy.py').write_text('''from typing import TYPE_CHECKING as checking
if checking or not install_lazy_importer():
    from package import Client
if checking and include_optional():
    from package import Client as OptionalClient
if not checking:
    from package import Client as RuntimeOnly
''')
        self.assertTrue(self.report('from lazy import Client\nClient().fetch()\n')['pass'])
        for name in ('OptionalClient', 'RuntimeOnly'):
            with self.subTest(name=name):
                self.assertFalse(self.report(f'from lazy import {name}\n{name}().fetch()\n')['pass'])

    def test_analyzes_callback_and_subprocess_code(self):
        report = self.report('''
from subprocess import run
import sys
script = "from package import Client; Client().flush(2)"
run([sys.executable, '-c', script])
''')
        self.assertEqual([r['status'] for r in report['files']['test_contract.py']['references']],
                         ['start', 'missing-contract'])


    def test_declaration_matching_preserves_literal_whitespace(self):
        (self.reference/'package.py').write_text("def render(label='a  b'):\n    pass\n")
        source = 'from package import render\nrender()\n'
        self.assertFalse(self.report(source, "`def render(label='a b')`")['pass'])
        self.assertTrue(self.report(source, "```python\n  def   render(label='a  b')\n```")['pass'])
        self.assertFalse(self.report(source, '```python\nx = """\ndef render(label=\'a  b\')\n"""\n```')['pass'])

    def test_conditional_rebind_of_a_subject_import_is_unresolved(self):
        (self.reference/'facade.py').write_text('''from package import Client
if use_modern():
    from modern import Client
''')
        report = self.report('from facade import Client\nClient().fetch()')
        self.assertFalse(report['pass'])
        self.assertIn('cannot resolve conditional binding facade.Client', report['files']['test_contract.py']['unresolved'][0])

    def test_list_elements_keep_the_subject_type(self):
        for root in (self.start, self.reference):
            with (root/'package.py').open('a') as f:
                f.write('\ndef list_clients() -> list[Client]: ...\n'
                        'def keyed_clients() -> dict[str, Client]: ...\n')
        source = 'from package import list_clients\nlist_clients()[0].flush(2)\n'
        report = self.report(source)
        row = report['files']['test_contract.py']
        self.assertFalse(report['pass'])
        self.assertEqual(row['unresolved'], [])
        self.assertIn(('Client.flush', 'missing-contract'), [(r['name'], r['status']) for r in row['references']])
        self.assertTrue(self.report(source, '`def Client.flush(self, count: int) -> None`')['pass'])
        source = 'from package import list_clients\n[client.flush(2) for client in list_clients()]\n'
        self.assertIn('Client.flush', [r['name'] for r in self.report(source)['files']['test_contract.py']['references']])
        source = 'from package import keyed_clients\nkeyed_clients()["test"].flush(2)\n'
        report = self.report(source)
        self.assertFalse(report['pass'])
        self.assertIn('cannot resolve attribute flush', report['files']['test_contract.py']['unresolved'][0])

    def test_conditional_expression_receiver_is_not_guessed(self):
        (self.reference/'modern.py').write_text('class Modern:\n    def fetch(self): ...\n')
        report = self.report('''from package import Client
from modern import Modern
(Client() if use_legacy else Modern()).fetch()
''', '`class Modern`')
        self.assertFalse(report['pass'])
        self.assertIn('cannot resolve attribute fetch', report['files']['test_contract.py']['unresolved'][0])

    def test_local_helper_binds_named_and_keyword_only_arguments(self):
        report = self.report('''from package import Client
def check(unused, /, client, *, other):
    client.fetch()
    other.fetch()
check(None, other=Client(), client=Client())
''')
        self.assertTrue(report['pass'], report)
        self.assertEqual([r['name'] for r in report['files']['test_contract.py']['references']], ['Client', 'Client.fetch'])

    def test_callable_getitem_assignment_keeps_reference_without_assuming_return_type(self):
        for root in (self.start, self.reference):
            (root/'items.py').write_text('class Items:\n    __getitem__ = lambda self, index: index\n')
        report = self.report('from items import Items\nItems()[0]\n')
        self.assertTrue(report['pass'], report)
        self.assertEqual([r['name'] for r in report['files']['test_contract.py']['references']], ['Items', 'Items.__getitem__'])
        self.assertFalse(self.report('from items import Items\nItems()[0].fetch()\n')['pass'])

    def scripts(self, source):
        return self.report('from subprocess import run\nimport sys\n' + source)['files']['test_contract.py']

    def test_known_stdlib_results_do_not_inherit_argument_uncertainty(self):
        report = self.report('''import os
import socket
from pathlib import Path
from threading import Thread
from zoneinfo import TZPATH

source = next(Path(root) / 'UTC' for root in TZPATH if (Path(root) / 'UTC').is_file())
assert source.read_bytes()
with (Path(__file__).parent / 'out').open('w', encoding='utf-8') as out:
    out.write('hello')
def worker(): pass
thread = Thread(target=worker)
thread.start()
thread.join(timeout=1)
assert os.fstat(fd).st_ino
with socket.socket(fileno=os.dup(fd)) as received:
    received.settimeout(1)
    assert received.recv(1)
''')
        self.assertTrue(report['pass'], report)
        report = self.report('from pathlib import Path\n(Path(untyped) / dynamic()).flush()')
        self.assertFalse(report['pass'])

    def test_path_division_keeps_types_for_external_names_only(self):
        report = self.report('''from pathlib import Path
for name in ('a', 'b'):
    (Path(__file__).parent / name).read_text()
''')
        self.assertTrue(report['pass'], report)
        for operand in ('untyped', 'Client()'):
            with self.subTest(operand=operand):
                report = self.report(f'''from pathlib import Path
from package import Client
(Path(__file__).parent / {operand}).read_text()
''')
                self.assertFalse(report['pass'])
                self.assertIn('cannot resolve attribute read_text', report['files']['test_contract.py']['unresolved'][0])

    def test_tracked_stdlib_instances_resolve_real_class_members(self):
        source = '''import os
from pathlib import Path
from threading import Thread

path = Path(__file__).parent
path.mkdir(exist_ok=True)
assert path.stat().st_size
assert path.glob('*.py') and path.iterdir()
assert path.joinpath('test.py').suffix == '.py'
assert path.stem
assert Thread().name and not Thread().daemon
assert os.fstat(fd).st_size and os.fstat(fd).st_mode
'''
        report = self.report(source)
        self.assertTrue(report['pass'], report)
        for receiver, member in (('path', 'not_a_real_member'), ('path', 'mro'),
                                 ('Thread()', 'not_a_real_member'), ('os.fstat(fd)', 'not_a_real_member')):
            with self.subTest(receiver=receiver, member=member):
                report = self.report(source + f'{receiver}.{member}\n')
                self.assertFalse(report['pass'])
                self.assertEqual(len(report['files']['test_contract.py']['unresolved']), 1)
                self.assertIn(f'cannot resolve attribute {member}', report['files']['test_contract.py']['unresolved'][0])

        for argv in ('result.args', "result.__dict__['args']", "result.__getattribute__('args')"):
            with self.subTest(argv=argv):
                row = self.scripts(f"result = run(['tool'])\n{argv}.flush()\n")
                self.assertEqual(len(row['unresolved']), 1)
                self.assertIn('cannot resolve attribute flush', row['unresolved'][0])

    def test_subprocess_module_with_program_args_in_a_variadic_helper(self):
        row = self.scripts('''def invoke(*args):
    return run([sys.executable, '-B', '-m', 'package', '--verbose', *map(str, args)],
               capture_output=True, text=True)
def check(*options):
    result = invoke('--report', *options)
    assert result.returncode == 0, result.stdout
    assert 'done' in result.stderr.lower()
check('x')
''')
        self.assertEqual(row['unresolved'], [])
        self.assertIn('python -m package', [ref['declaration'] for ref in row['references']])
        row = self.scripts("run([sys.executable, *options, '-m', 'package'])")
        self.assertIn('cannot resolve unpacked subprocess argv', row['unresolved'][0])
        row = self.scripts("def invoke(first, *args): return first\ninvoke(*options).flush()")
        self.assertTrue(any('cannot bind unpacked arguments' in msg for msg in row['unresolved']))

    def test_script_reassignment_and_helper_scope(self):
        report = self.scripts('''script = "from package import Client; Client().fetch()"
script = build_script()
run([sys.executable, '-c', script])
''')
        self.assertIn('cannot resolve Python subprocess code', report['unresolved'][0])
        self.assertEqual(report['references'], [])
        report = self.scripts('''script = "from package import Client; Client().flush(2)"
def helper():
    script = "from package import Client; Client().fetch()"
helper()
run([sys.executable, '-c', script])
''')
        self.assertEqual(report['unresolved'], [])
        self.assertIn('Client.flush', [r['name'] for r in report['references']])

    def test_script_branches_are_isolated_then_joined(self):
        report = self.scripts('''if condition:
    script = "from package import Client; Client().flush(2)"
    run([sys.executable, '-c', script])
else:
    script = "from package import Client; Client().fetch()"
    run([sys.executable, '-c', script])
run([sys.executable, '-c', script])
''')
        self.assertEqual({r['name'] for r in report['references']}, {'Client', 'Client.fetch', 'Client.flush'})
        self.assertEqual(len(report['unresolved']), 1)
        self.assertIn('cannot resolve Python subprocess code', report['unresolved'][0])
        report = self.scripts('''if condition:
    script = "from package import Client; Client().fetch()"
else:
    script = "from package import Client; Client().fetch()"
run([sys.executable, '-c', script])
''')
        self.assertEqual(report['unresolved'], [])
        self.assertIn('Client.fetch', [r['name'] for r in report['references']])

    def test_subprocess_argv_in_a_variable_is_unresolved(self):
        result = self.scripts('''argv = [sys.executable, '-c', 'from package import Client; Client().flush(2)']
run(args=argv)
''')
        self.assertIn('cannot resolve subprocess argv', result['unresolved'][0])

    def test_invalid_python_subprocess_code_does_not_abort_analysis(self):
        report = self.scripts('''run([sys.executable, '-c', 'if:'])
run([sys.executable, '-c', 'from package import Client; Client().fetch()'])
''')
        self.assertIn('cannot parse Python subprocess code', report['unresolved'][0])
        self.assertIn('Client.fetch', [r['name'] for r in report['references']])


class NamePreflightTests(unittest.TestCase):
    def test_array_manifest_does_not_stop_batch(self):
        with tempfile.TemporaryDirectory() as scratch:
            manifest = Path(scratch) / 'task.json'
            manifest.write_text('[]')
            valid = manifest.with_name('valid.json')
            valid.write_text('{"runtime": {"language": "python"}}')
            output = io.StringIO()
            with mock.patch.object(check_real_task_names, 'discover_real_tasks', side_effect=[[manifest], [valid]]), \
                 mock.patch.object(check_real_task_names, 'check_hidden_names', return_value={'pass': True}), \
                 mock.patch('sys.argv', ['names', '--cache-dir', scratch, '--task', 'bad', '--task', 'next']), \
                 contextlib.redirect_stdout(output):
                self.assertEqual(check_real_task_names.main(), 1)
            self.assertEqual([(r['name'], r['pass']) for r in json.loads(output.getvalue())['tasks']],
                             [('bad', False), ('next', True)])

    def test_go_metadata_copy_requires_regular_file(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            (root/'go.mod').write_text('module example.invalid/fixture\n')
            (root/'checksum.txt').write_text('dummy fixture checksum\n')
            (root/'go.sum').symlink_to('checksum.txt')
            with self.assertRaisesRegex(ValueError, 'go.sum is not regular metadata'):
                _go_run(root, root, root, [], ['.'], {}, '')

    def test_missing_go_tags_reports_configuration_error(self):
        with self.assertRaisesRegex(ValueError, 'missing Go test build tags'):
            _go_configurations([['go', 'test', '-tags']])


@unittest.skipUnless(shutil.which('go') and shutil.which('bwrap'), 'Go and bwrap are required')
class GoHiddenNamesTests(unittest.TestCase):
    def test_gin_toml_format_uses_the_tree_after_setup(self):
        # Reproduce the Gin task offline: upstream has TOML support, setup
        # removes it, and the reference adds it back under both build tags.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            upstream = root/'cache'/'sources'/'sources'/'gin'
            upstream.mkdir(parents=True)
            source = '''package gin
func (*Context) BindTOML(obj any) error { return nil }
func (*Context) TOML(code int, obj any) {}
type TOML struct { Data any }
func (TOML) Render() error { return nil }
'''
            (upstream/'go.mod').write_text('module example.invalid/gin\n\ngo 1.23\n')
            (upstream/'context.go').write_text('package gin\ntype Context struct{}\n')
            (upstream/'toml.go').write_text(source)
            git = ['git', '-C', str(upstream), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']
            for args in (['init', '-q'], ['add', '.'], ['commit', '--no-gpg-sign', '-qm', 'upstream']):
                subprocess.run([*git, *args], check=True)
            commit = subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip()
            commands = [['go', 'test', '.'], ['go', 'test', '-tags', 'nomsgpack', '.']]
            fixture = write_manifest(root/'fixture', {**VALID_MANIFEST, 'name': 'gin-toml-format',
                'source': {**VALID_MANIFEST['source'], 'start_commit': commit, 'reference_commit': commit},
                'runtime': {**VALID_MANIFEST['runtime'], 'commands': commands},
                'patches': {**VALID_MANIFEST['patches'], 'setup': 'setup.patch'},
            })
            hidden = '''package gin
func check() {
    _ = (&Context{}).BindTOML(nil)
    (&Context{}).TOML(200, nil)
    _ = (TOML{}).Render()
}
'''
            for patch, path, before, after in (
                ('setup', 'toml.go', source, ''), ('reference', 'toml.go', '', source),
                ('hidden', 'names_test.go', '', hidden),
            ):
                mode = 'deleted' if before else 'new'
                diff = unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                    f'a/{path}' if before else '/dev/null', f'b/{path}' if after else '/dev/null')
                fixture.with_name(f'{patch}.patch').write_text(
                    f'diff --git a/{path} b/{path}\n{mode} file mode 100644\n' + ''.join(diff))
            (root/'cache'/'go-mod').mkdir()
            binary = root/'checker'
            build_go_checker(binary)
            scratch = root/'scratch'
            try:
                result = check_real_task_names.check_hidden_names(fixture, root/'cache', scratch, binary)
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                raise
            self.assertFalse((scratch/'start'/'.git').exists())
            self.assertFalse((scratch/'start'/'toml.go').exists())
            self.assertFalse(result['pass'])
            self.assertEqual([row['tags'] for row in result['configurations']], ['', 'nomsgpack'])
            for config in result['configurations']:
                row = config['files']['names_test.go']
                self.assertEqual(row['unresolved'], [])
                self.assertEqual({r['name']: r['status'] for r in row['references']}, {
                    'Context': 'start', 'Context.BindTOML': 'missing-contract', 'Context.TOML': 'missing-contract',
                    'TOML': 'missing-contract', 'TOML.Render': 'missing-contract',
                })

    def test_changed_contracts_and_go_implicit_uses(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            start, reference = workspace/'start', workspace/'reference'
            cache = workspace/'go-mod'
            cache.mkdir()
            for root in (start, reference):
                root.mkdir()
                (root/'go.mod').write_text('module example.invalid/client\n\ngo 1.23\n')
            (start/'main.go').write_text('package client\ntype Client struct{}\nfunc Fetch() {}\ntype Pair struct { A int }\n')
            (reference/'main.go').write_text('''package client
type Client struct{}
func (*Client) Flush(int) {}
func (Client) String() string { return "" }
func Fetch(limit int, strict bool) {}
type Pair struct { A, B int }
''')
            test_files = {
                'interface_test.go': 'var _ interface{ Flush(int) } = (*Client)(nil)\nvar _ error = nil',
                'argument_test.go': '''func use(x interface{ Flush(int) }) {}
func verify() { use(&Client{}) }
''',
                'constraint_test.go': '''func generic[T interface{ Flush(int) }](x T) {}
func verifyGeneric() { generic(&Client{}) }
''',
                'format_test.go': 'import "fmt"\nvar _ = fmt.Sprint(Client{})',
                'format_interface_test.go': 'import "fmt"\nfunc diagnostic(err error) string { return fmt.Sprintf("%s", err) }',
                'reflect_test.go': 'import "reflect"\nvar _ = reflect.ValueOf(Client{}).Method(0)',
                'changed_test.go': 'func example() { Fetch(2, true); _ = Pair{1, 2} }',
            }
            for name, code in test_files.items():
                (reference/name).write_text(f'package client\n{code}\n')
            binary = workspace/'checker'
            build_go_checker(binary)
            try:
                report = _go_report(reference, start, workspace/'state', cache, binary, list(test_files))
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                raise
            result = grade_names(report, '')
            self.assertFalse(result['pass'])
            expected = {'interface_test.go': {'Client.Flush'}, 'argument_test.go': {'Client.Flush'},
                        'constraint_test.go': {'Client.Flush'}, 'format_test.go': {'Client.String'},
                        'format_interface_test.go': set(), 'reflect_test.go': set(), 'changed_test.go': {'Fetch', 'Pair'}}
            for name, missing in expected.items():
                with self.subTest(file=name):
                    row = result['files'][name]
                    self.assertEqual({r['name'] for r in row['references'] if r['status'] == 'missing-contract'}, missing)
                    if name == 'reflect_test.go':
                        self.assertIn('reflect.Method', row['unresolved'][0])
                    elif name == 'format_interface_test.go':
                        self.assertIn('fmt dispatch on an interface value', row['unresolved'][0])
                    else:
                        self.assertEqual(row['unresolved'], [])
            result = grade_names(report, '''`func (*Client) Flush(int)` and `func (Client) String() string`
`func Fetch(limit int, strict bool)`
```go
type Pair struct{ A, B int }
```
''')
            for name, row in result['files'].items():
                self.assertTrue(all(r['status'] in {'start', 'prompt'} for r in row['references']), (name, row))
            self.assertFalse(result['pass'])  # Dynamic reflection and fmt dispatch remain unresolved.

    def test_interface_assertions_cannot_hide_new_methods(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            start, reference = workspace/'start', workspace/'reference'
            cache = workspace/'go-mod'
            cache.mkdir()
            for root in (start, reference):
                root.mkdir()
                (root/'go.mod').write_text('module example.invalid/client\n\ngo 1.23\n')
                (root/'main.go').write_text('package client\ntype Client struct{}\nfunc (*Client) Ready() {}\n')
            (reference/'added.go').write_text('package client\nfunc (*Client) Flush(int) {}\n')
            sources = {
                'any_test.go': 'var x any = &Client{}; x.(interface{ Flush(int) }).Flush(1)',
                'narrow_test.go': 'var x interface{ Ready() } = &Client{}; x.(interface{ Flush(int) }).Flush(1)',
                'known_test.go': 'var x interface{ Ready() } = &Client{}; x.(interface{ Ready() }).Ready()',
                'switch_test.go': 'var x any = &Client{}; switch y := x.(type) { case interface{ Flush(int) }: y.Flush(1) }',
            }
            for name, body in sources.items():
                (reference/name).write_text('package client\nfunc check_' + name.split('_')[0] + '() { ' + body + ' }\n')
            binary = workspace/'checker'
            build_go_checker(binary)
            try:
                report = _go_report(reference, start, workspace/'state', cache, binary, list(sources))
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                raise
            files = grade_names(report, '')['files']
            for name in sources.keys() - {'known_test.go'}:
                with self.subTest(name=name):
                    self.assertTrue(any('interface assertion' in msg for msg in files[name]['unresolved']), files[name])
            self.assertEqual(files['known_test.go']['unresolved'], [])

    def test_internal_json_tags_do_not_make_an_existing_type_new(self):
        # Extract both actual type declarations and hidden tests from the
        # fixtures so this regression needs no upstream checkout or modules.
        fixtures = Path(__file__).resolve().parents[1] / 'evals/tasks/real'
        cases = [('dhlisting', 'DHListingResult', ''), ('intelligence', 'Suggestion', 'import "time"\n')]
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            start, reference, cache = (workspace / name for name in ('start', 'reference', 'go-mod'))
            for root in (start, reference, cache):
                root.mkdir()
            for root in (start, reference):
                (root/'go.mod').write_text('module example.invalid/fixture\n\ngo 1.23\n')
            files = []
            for name, typ, imports in cases:
                fixture = fixtures/f'bugfix-{name}-json'
                patch = (fixture/'reference.patch').read_text().splitlines()[5:]
                path = Path('internal/domain')/name
                for root, excluded in ((start, '+'), (reference, '-')):
                    lines = [line[1:] for line in patch if line[0] != excluded]
                    first = lines.index(f'type {typ} struct {{')
                    last = lines.index('}', first) + 1
                    (root/path).mkdir(parents=True)
                    (root/path/'types.go').write_text(f'package {name}\n{imports}' + '\n'.join(lines[first:last]) + '\n')
                hidden = (fixture/'hidden.patch').read_text().splitlines()
                files.append((path/'types_json_test.go').as_posix())
                (reference/files[-1]).write_text('\n'.join(line[1:] for line in hidden[6:]) + '\n')
            binary = workspace/'checker'
            build_go_checker(binary)
            try:
                report = _go_report(reference, start, workspace/'state', cache, binary, files)
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                raise
            result = grade_names(report, '')
            for path, (_, typ, _) in zip(files, cases):
                with self.subTest(path=path):
                    refs = {r['name']: r['status'] for r in result['files'][path]['references']}
                    self.assertEqual(refs[typ], 'start')
            self.assertTrue(result['pass'], result)

    def test_type_contract_and_field_owner_in_a_dot_test_package(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            start, reference = workspace/'start', workspace/'reference'
            cache = workspace/'go-mod'
            cache.mkdir()
            for root in (start, reference):
                root.mkdir()
                (root/'go.mod').write_text('module example.invalid/codec.test\n\ngo 1.23\n')
                (root/'main.go').write_text('package codec\ntype Base struct { Field int }\n'
                                           'type Existing struct { Options struct { Limit int } }\n')
            (reference/'added.go').write_text('''package codec
type Mode int
type Holder[T any] []T
type Config struct {
    Options struct {
        Limit int
    }
}
''')
            test = reference/'names_test.go'
            test.write_text('''package codec
type Z Base
func check() {
    _ = Base{}.Field
    _ = Existing{}.Options.Limit
    _ = Mode(0)
    _ = Holder[int]{}
    _ = Config{}
}
''')
            binary = workspace/'checker'
            build_go_checker(binary)
            try:
                report = _go_report(reference, start, workspace/'state', cache, binary, [test.name])
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                raise
            full = '''`type Mode int` and `type Holder[T any] []T`
```go
type Config struct {
    Options struct {
        Limit int
    }
}
```
'''
            result = grade_names(report, full)
            self.assertTrue(result['pass'], result)
            self.assertEqual({r['name']: r['status'] for r in result['files'][test.name]['references']},
                             {'Base': 'start', 'Base.Field': 'start', 'Existing': 'start',
                              'Existing.Options': 'start', 'Existing.Options.Limit': 'start',
                              'Mode': 'prompt', 'Holder': 'prompt', 'Config': 'prompt'})
            self.assertFalse(grade_names(report, full.replace('Mode int', 'Mode'))['pass'])
            self.assertFalse(grade_names(report, full.replace('Limit int', 'Limit string'))['pass'])
            test.write_text(test.read_text().replace('Config{}', 'Config{}.Options.Limit'))
            result = grade_names(_go_report(reference, start, workspace/'state2', cache, binary, [test.name]), full)
            self.assertFalse(result['pass'])
            row = result['files'][test.name]
            self.assertEqual(row['unresolved'], [])
            self.assertIn(('Config.Options.Limit', 'missing-contract'),
                          [(ref['name'], ref['status']) for ref in row['references']])

    def test_local_cgo_package_is_reported_as_unsupported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root/'cache'
            cache.mkdir()
            state = root/'state'
            state.mkdir()
            source = root/'source'
            source.mkdir()
            (source/'go.mod').write_text('module example.invalid/native\n\ngo 1.23\n')
            (source/'plain.go').write_text('package native\nfunc Existing() {}\n')
            (source/'native.go').write_text('package native\nimport "C"\n')
            build_go_checker(state/'go-names')
            try:
                _go_run(source, state, cache, [], ['.'], {'CGO_ENABLED': '1'}, '')
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                self.assertIn('cannot check Go names in local cgo package example.invalid/native', str(error))
            else:
                self.fail('local cgo package unexpectedly accepted')

    def test_checks_fields_methods_imports_and_internal_declarations(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            start, reference = workspace/'start', workspace/'reference'
            cache = workspace/'go-mod'
            cache.mkdir()
            for root in (start, reference):
                (root/'sub').mkdir(parents=True)
                (root/'go.mod').write_text('module example.invalid/fixture\n\ngo 1.23\n')
                (root/'main.go').write_text('package fixture\nfunc old() {}\n')
                (root/'sub/source.go').write_text('package sub\ntype Data[T any] struct { Field T }\n')
            (reference/'added.go').write_text('''package fixture
func API(value int) int { return value }
func hidden() {}
''')
            (reference/'name_test.go').write_text('''package fixture
import alias "example.invalid/fixture/sub"
func check() {
    instance := alias.Data[int]{Field: API(2)}
    _ = instance.Field
    old()
    hidden()
}
''')
            binary = workspace/'checker'
            build_go_checker(binary)
            try:
                report = _go_report(reference, start, workspace/'state', cache, binary, ['name_test.go'])
            except ValueError as error:
                if 'Operation not permitted' in str(error):
                    self.skipTest(str(error))
                raise
            result = grade_names(report, '`func API(value int) int` and `func hidden()`')
            statuses = {r['name']: r['status'] for r in result['files']['name_test.go']['references']}
            self.assertEqual(statuses, {'old': 'start', 'hidden': 'new-internal', 'API': 'prompt',
                                        'Data': 'start', 'Data.Field': 'start'})
            self.assertEqual(result['files']['name_test.go']['unresolved'], [])
            self.assertFalse(result['pass'])
