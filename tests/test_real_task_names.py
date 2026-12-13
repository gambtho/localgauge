import shutil
import tempfile
import unittest
from pathlib import Path

from evals.check_real_task_names import _go_report, build_go_checker, grade_names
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


@unittest.skipUnless(shutil.which('go') and shutil.which('bwrap'), 'Go and bwrap are required')
class GoHiddenNamesTests(unittest.TestCase):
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
            self.assertFalse(result['pass'])
