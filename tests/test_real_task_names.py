import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import check_real_task_names
from evals.check_real_task_names import _go_configuration, _go_report, _go_run, build_go_checker, grade_names
from evals.real_task_python_names import check_python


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
            _go_configuration([['go', 'test', '-tags']])


@unittest.skipUnless(shutil.which('go') and shutil.which('bwrap'), 'Go and bwrap are required')
class GoHiddenNamesTests(unittest.TestCase):
    def test_type_contract_and_field_owner_in_a_dot_test_package(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            start, reference = workspace/'start', workspace/'reference'
            cache = workspace/'go-mod'
            cache.mkdir()
            for root in (start, reference):
                root.mkdir()
                (root/'go.mod').write_text('module example.invalid/codec.test\n\ngo 1.23\n')
                (root/'main.go').write_text('package codec\ntype Base struct { Field int }\n')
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
    _ = Mode(0)
    _ = Holder[int]{}
    _ = Config{}
}
''')
            binary = workspace/'checker'
            build_go_checker(binary)
            try:
                report = _go_report(reference, start, workspace/'state', cache, binary, [test.name], ())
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
                             {'Base': 'start', 'Base.Field': 'start', 'Mode': 'prompt', 'Holder': 'prompt', 'Config': 'prompt'})
            self.assertFalse(grade_names(report, full.replace('Mode int', 'Mode'))['pass'])
            self.assertFalse(grade_names(report, full.replace('Limit int', 'Limit string'))['pass'])
            test.write_text(test.read_text().replace('Config{}', 'Config{}.Options.Limit'))
            result = grade_names(_go_report(reference, start, workspace/'state2', cache, binary, [test.name], ()), full)
            self.assertFalse(result['pass'])
            self.assertIn('cannot check member Limit', result['files'][test.name]['unresolved'][0])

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
                report = _go_report(reference, start, workspace/'state', cache, binary, ['name_test.go'], ())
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
