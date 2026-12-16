"""Resolve Python test names without importing or executing the subject tree."""

from __future__ import annotations

import ast
import builtins
import sys
from dataclasses import dataclass, field
from os import stat_result
from pathlib import Path
from socket import socket
from subprocess import CompletedProcess
from threading import Thread


@dataclass(frozen=True)
class Symbol:
    module: str
    name: str
    declaration: str
    public: bool
    decorators: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.module}.{self.name}"


@dataclass
class Module:
    path: str
    tree: ast.Module
    package: str
    names: dict[str, ast.AST] = field(default_factory=dict)


Function = (ast.FunctionDef, ast.AsyncFunctionDef)


def _true_for_type_checking(test: ast.expr, scope: dict[str, ast.AST]) -> bool:
    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.Or):
            return any(_true_for_type_checking(value, scope) for value in test.values)
        return all(_true_for_type_checking(value, scope) for value in test.values)
    if isinstance(test, ast.Name):
        imported = scope.get(test.id)
        return (isinstance(imported, ast.ImportFrom) and imported.level == 0
                and imported.module == 'typing'
                and any(a.name == 'TYPE_CHECKING' and (a.asname or a.name) == test.id
                        for a in imported.names))
    if isinstance(test, ast.Attribute) and test.attr == 'TYPE_CHECKING' and isinstance(test.value, ast.Name):
        imported = scope.get(test.value.id)
        return (isinstance(imported, ast.Import)
                and any(a.name == 'typing' and (a.asname or a.name) == test.value.id
                        for a in imported.names))
    return False


def bindings(statements: list[ast.stmt]) -> dict[str, ast.AST]:
    out = {}
    for node in statements:
        if isinstance(node, (*Function, ast.ClassDef)):
            out[node.name] = node
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name != "*":
                    out[alias.asname or (alias.name if isinstance(node, ast.ImportFrom) else alias.name.split('.')[0])] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    out[target.id] = node
        elif isinstance(node, (ast.If, ast.Try)):
            # TYPE_CHECKING imports are the explicit static API of modules
            # that use lazy runtime imports. For other conditional bindings,
            # report uncertainty instead of picking a branch.
            if isinstance(node, ast.If) and _true_for_type_checking(node.test, out):
                out.update(bindings(node.body))
                continue
            branches = [node.body, node.orelse]
            if isinstance(node, ast.Try):
                branches.extend(handler.body for handler in node.handlers)
            for branch in branches:
                for name in bindings(branch):
                    out[name] = ast.Pass()
            if isinstance(node, ast.Try):
                out.update(bindings(node.finalbody))
    return out


class Source:
    def __init__(self, root: Path, hidden: set[str]):
        self.root = root.resolve()
        self.hidden = hidden
        self.modules: dict[str, Module | None] = {}

    def module(self, name: str) -> Module | None:
        if not name:
            return None
        if name not in self.modules:
            self.modules[name] = None
            parts = name.split('.')
            for base in (self.root/'src', self.root):
                prefix = base.joinpath(*parts)
                if not prefix.resolve().is_relative_to(self.root):
                    continue
                for path in (prefix / '__init__.py', prefix.with_suffix('.py')):
                    rel = path.relative_to(self.root).as_posix()
                    if path.is_file() and path.resolve().is_relative_to(self.root) and rel not in self.hidden:
                        tree = ast.parse(path.read_bytes(), filename=rel)
                        package = name if path.name == '__init__.py' else name.rpartition('.')[0]
                        self.modules[name] = Module(rel, tree, package, bindings(tree.body))
                        return self.modules[name]
                if prefix.is_dir():
                    self.modules[name] = Module(prefix.relative_to(self.root).as_posix(), ast.Module(body=[]), name)
                    return self.modules[name]
        return self.modules[name]

    def symbol(self, module: str, name: str) -> tuple[Symbol, ast.AST] | None:
        scope = self.module(module)
        if scope is None:
            return None
        parts = name.split('.')
        node = scope.names.get(parts[0])
        for part in parts[1:]:
            if not isinstance(node, ast.ClassDef):
                return None
            members = bindings(node.body)
            if part in members:
                node = members[part]
            else:
                # Class attributes are often declared by assignments to self
                # in the constructor rather than in the class body.
                node = next((statement for method in members.values() if isinstance(method, Function)
                             for statement in ast.walk(method) if isinstance(statement, (ast.Assign, ast.AnnAssign))
                             for target in (statement.targets if isinstance(statement, ast.Assign) else [statement.target])
                             if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                             and target.value.id == 'self' and target.attr == part), None)
        if node is None or isinstance(node, ast.Pass):
            return None
        declaration = name
        decorators = tuple('@' + ast.unparse(d) for d in node.decorator_list) if isinstance(node, (*Function, ast.ClassDef)) else ()
        if isinstance(node, Function):
            keyword = 'async def' if isinstance(node, ast.AsyncFunctionDef) else 'def'
            returns = f' -> {ast.unparse(node.returns)}' if node.returns else ''
            declaration = f'{keyword} {name}({ast.unparse(node.args)}){returns}'
        elif isinstance(node, ast.ClassDef):
            init = bindings(node.body).get('__init__')
            declaration = f'class {name}'
            bases = [ast.unparse(base) for base in (*node.bases, *node.keywords)]
            if bases:
                declaration += f'({", ".join(bases)})'
                if isinstance(init, Function):
                    declaration += f':\n    def __init__({ast.unparse(init.args)})'
            elif isinstance(init, Function):
                declaration += f'({ast.unparse(init.args)})'
            if init is None and any(self.is_dataclass(d, scope) for d in node.decorator_list) and self.module('dataclasses') is None:
                fields = [f'    {ast.unparse(item)}' for item in node.body
                          if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)]
                if fields:
                    declaration += ':\n' + '\n'.join(fields)
        elif isinstance(node, ast.AnnAssign):
            declaration = f'{name}: {ast.unparse(node.annotation)}'
        elif isinstance(node, ast.Assign):
            # For an unannotated value, don't invent a type.
            declaration = f'{name} = {ast.unparse(node.value)}'
        return Symbol(module, name, declaration, all(not p.startswith('_') for p in (*module.split('.'), *parts)),
                      decorators), node

    @staticmethod
    def is_dataclass(decorator: ast.expr, scope: Module) -> bool:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Name):
            binding = scope.names.get(target.id)
            return isinstance(binding, ast.ImportFrom) and import_target(binding, target.id, scope.package) == ('dataclasses', 'dataclass')
        if isinstance(target, ast.Attribute) and target.attr == 'dataclass' and isinstance(target.value, ast.Name):
            binding = scope.names.get(target.value.id)
            return isinstance(binding, ast.Import) and import_target(binding, target.value.id, scope.package) == ('dataclasses', '')
        return False

    def inherited_member(self, module: str, name: str, attr: str,
                         seen: frozenset[tuple[str, str]] = frozenset()) -> tuple[str, str] | None:
        # Resolve named bases only. If different bases declare the same
        # member, leave their precedence unresolved rather than guessing MRO.
        if (module, name) in seen:
            return None
        seen = seen | {(module, name)}
        result = self.symbol(module, name)
        if result is None:
            return None
        _, cls = result
        if isinstance(cls, (ast.Import, ast.ImportFrom)):
            return self.inherited_member(*import_target(cls, name, self.module(module).package), attr, seen)
        if not isinstance(cls, ast.ClassDef):
            return None
        if self.symbol(module, f'{name}.{attr}'):
            return module, f'{name}.{attr}'
        candidates = set()
        for base in cls.bases:
            if isinstance(base, ast.Subscript):
                base = base.value
            if isinstance(base, ast.Name):
                member = self.inherited_member(module, base.id, attr, seen)
            elif isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
                binding = self.module(module).names.get(base.value.id)
                if not isinstance(binding, (ast.Import, ast.ImportFrom)):
                    continue
                target, alias = import_target(binding, base.value.id, self.module(module).package)
                member = self.inherited_member('.'.join(filter(None, (target, alias))), base.attr, attr, seen)
            else:
                continue
            if member:
                candidates.add(member)
        return next(iter(candidates)) if len(candidates) == 1 else None


def import_target(node: ast.Import | ast.ImportFrom, name: str, package: str) -> tuple[str, str]:
    if isinstance(node, ast.Import):
        return next(((alias.name if alias.asname else name), '') for alias in node.names
                    if (alias.asname or alias.name.split('.')[0]) == name)
    root = package.split('.') if package else []
    if node.level:
        root = root[:len(root)-node.level+1] if node.level <= len(root) else []
    else:
        root = []
    module = '.'.join([*root, *([node.module] if node.module else [])])
    return module, next(alias.name for alias in node.names if (alias.asname or alias.name) == name)


@dataclass(frozen=True)
class Value:
    kind: str
    module: str = ''
    name: str = ''
    element: Value | None = None


EXTERNAL = Value('external')
UNKNOWN = Value('unknown')
PATH = Value('stdlib-instance', 'pathlib', 'Path')

# These concrete stdlib APIs do not return a project object merely because
# one was involved in computing an argument or used as a callback.
_STDLIB_RESULTS = {
    ('pathlib', 'Path'): PATH,
    ('socket', 'socket'): Value('stdlib-instance', 'socket', 'socket'),
    ('os', 'fstat'): Value('stdlib-instance', 'os', 'stat_result'),
    ('threading', 'Thread'): Value('stdlib-instance', 'threading', 'Thread'),
    ('subprocess', 'run'): Value('stdlib-instance', 'subprocess', 'CompletedProcess'),
}
# Only inspect classes imported by the checker, never imports from the subject tree.
_STDLIB_TYPES = {
    ('pathlib', 'Path'): Path,
    ('socket', 'socket'): socket,
    ('os', 'stat_result'): stat_result,
    ('threading', 'Thread'): Thread,
    ('subprocess', 'CompletedProcess'): CompletedProcess,
}


def external(value: Value) -> bool:
    return value.kind in {'external', 'third-party', 'stdlib', 'stdlib-instance', 'builtin'} or (
        value.kind == 'list' and value.element is not None and external(value.element)
    )


class References:
    def __init__(self, source: Source, path: str):
        self.source = source
        self.path = path
        self.symbols: dict[str, Symbol] = {}
        self.unresolved: set[str] = set()
        self.env: dict[str, Value] = {}
        self.local_functions: dict[int, tuple[ast.AST, str]] = {}
        self.lambdas: dict[int, tuple[dict[str, Value], dict[str, str]]] = {}
        self.active_calls: set[int] = set()
        self.visited_functions: set[int] = set()
        self.returns: list[list[Value]] = []
        self.strings: dict[str, str] = {}

    def unsure(self, at: ast.AST, message: str) -> Value:
        self.unresolved.add(f'{at.lineno}:{at.col_offset + 1}: {message}')
        return UNKNOWN

    def resolve(self, module: str, name: str, at: ast.AST, seen: frozenset[str] = frozenset()) -> Value:
        path = '.'.join(filter(None, (module, name)))
        if path in seen:
            return self.unsure(at, f'cyclic import: {path}')
        # Hidden files are not subject API. Rather than assume a helper in
        # another test file is external, reject its untracked provenance.
        for target in (path, module):
            if not target:
                continue
            rel = Path(*target.split('.'))
            for prefix in (rel, Path('src') / rel, Path(self.path).parent / rel):
                if (prefix.with_suffix('.py').as_posix() in self.source.hidden or
                        (prefix / '__init__.py').as_posix() in self.source.hidden):
                    return self.unsure(at, f'cannot resolve import from hidden file: {path}')
        if name:
            scope = self.source.module(module)
            if scope is not None and isinstance(scope.names.get(name), ast.Pass):
                return self.unsure(at, f'cannot resolve conditional binding {path}')
            result = self.source.symbol(module, name)
            if result:
                symbol, node = result
                self.symbols[symbol.key] = symbol
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    package = self.source.module(module).package
                    target = import_target(node, name, package)
                    return self.resolve(*target, at, seen | {path})
                if isinstance(node, ast.ClassDef):
                    return Value('class', module, name)
                if isinstance(node, Function):
                    return Value('function', module, name)
                if isinstance(node, ast.AnnAssign):
                    return self.annotation(node.annotation, self.source.module(module), module, at)
                if isinstance(node, ast.Assign):
                    if isinstance(node.value, ast.Constant):
                        return EXTERNAL
                    if isinstance(node.value, ast.Call) and ast.unparse(node.value.func) in {'NewType', 'typing.NewType'} and len(node.value.args) == 2:
                        return self.annotation(node.value.args[1], self.source.module(module), module, at)
                    if '.' in name and isinstance(node.value, ast.Name):
                        cls = self.source.symbol(module, name.partition('.')[0])
                        init = bindings(cls[1].body).get('__init__') if cls and isinstance(cls[1], ast.ClassDef) else None
                        if isinstance(init, Function) and node in ast.walk(init):
                            for arg in (*init.args.posonlyargs, *init.args.args, *init.args.kwonlyargs):
                                if arg.arg == node.value.id:
                                    return self.annotation(arg.annotation, self.source.module(module), module, at)
                return Value('subject', module, name)
        if self.source.module(path):
            return Value('module', path)
        top = path.split('.')[0]
        if module == 'builtins' and name in vars(builtins):
            return Value('builtin', name=name)
        if top in sys.stdlib_module_names:
            return Value('stdlib', module, name)
        if self.source.module(top) is None:
            return Value('third-party', module, name)
        return self.unsure(at, f'cannot resolve {path}')

    def annotation(self, node: ast.AST | None, module: Module, module_name: str, at: ast.AST) -> Value:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode='eval').body
            except SyntaxError:
                return UNKNOWN
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            if isinstance(node.right, ast.Constant) and node.right.value is None:
                return self.annotation(node.left, module, module_name, at)
        if isinstance(node, ast.Subscript):
            if isinstance(node.value, ast.Name) and node.value.id in {
                'Optional', 'Generator', 'Iterator', 'AsyncIterator', 'AsyncGenerator',
            }:
                if isinstance(node.slice, ast.Tuple) and not node.slice.elts:
                    return UNKNOWN
                element = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) else node.slice
                return self.annotation(element, module, module_name, at)
            if isinstance(node.value, ast.Name) and node.value.id == 'list' and 'list' not in module.names:
                return Value('list', element=self.annotation(node.slice, module, module_name, at))
            base = self.annotation(node.value, module, module_name, at)
            # A parameterized external container may hold local objects.
            # Without a tracked element type, do not assume its contents are external.
            return base if base.kind == 'instance' else UNKNOWN
        if isinstance(node, ast.Name):
            if node.id in module.names:
                value = self.resolve(module_name, node.id, at)
                if value.kind == 'class':
                    return Value('instance', value.module, value.name)
                return value if value.kind in {'instance', 'external', 'third-party', 'stdlib'} else UNKNOWN
            if node.id in {'int', 'str', 'bool', 'bytes', 'float', 'None'}:
                return EXTERNAL
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            binding = module.names.get(node.value.id)
            if isinstance(binding, (ast.Import, ast.ImportFrom)):
                target, name = import_target(binding, node.value.id, module.package)
                value = self.resolve('.'.join(filter(None, (target, name))), node.attr, at)
                if value.kind == 'class':
                    return Value('instance', value.module, value.name)
                if value.kind in {'external', 'third-party', 'stdlib'}:
                    return value
        if isinstance(node, ast.Constant) and node.value is None:
            return EXTERNAL
        return UNKNOWN

    def call_local(self, key: int, args: list[Value], keywords: dict[str, Value] | None = None) -> Value:
        if key in self.active_calls:
            return UNKNOWN
        function, package = self.local_functions[key]
        old = self.env
        old_strings = self.strings
        self.env = dict(old)
        self.strings = dict(old_strings)
        self.active_calls.add(key)
        self.visited_functions.add(key)
        self.returns.append([])
        try:
            posonly = function.args.posonlyargs
            positional = (*posonly, *function.args.args)
            for i, param in enumerate((*positional, *function.args.kwonlyargs)):
                annotation = self.expr(param.annotation) if param.annotation else UNKNOWN
                if annotation.kind == 'class':
                    annotation = Value('instance', annotation.module, annotation.name)
                arg = args[i] if i < min(len(args), len(positional)) else (
                    (keywords or {}).get(param.arg, UNKNOWN) if i >= len(posonly) else UNKNOWN
                )
                self.bind(param, arg if arg != UNKNOWN else annotation)
            for param in (function.args.vararg, function.args.kwarg):
                if param is not None:
                    self.bind(param, UNKNOWN)
            if isinstance(function, ast.Lambda):
                return self.expr(function.body)
            self.statements(function.body, package)
            returns = self.returns[-1]
            return self.merge(returns) if returns else EXTERNAL
        finally:
            self.returns.pop()
            self.active_calls.remove(key)
            self.env = old
            self.strings = old_strings

    @staticmethod
    def merge(values: list[Value]) -> Value:
        return values[0] if values and all(value == values[0] for value in values) else UNKNOWN

    def inspect_lambdas(self) -> None:
        while pending := self.lambdas.keys() - self.visited_functions:
            for key in sorted(pending):
                if key in self.visited_functions:
                    continue
                outer, outer_strings = self.env, self.strings
                self.env, self.strings = self.lambdas[key]
                try:
                    self.call_local(key, [])
                finally:
                    self.env, self.strings = outer, outer_strings

    def analyze_subprocess(self, node: ast.Call) -> None:
        argv = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == 'args'), None)
        if not isinstance(argv, (ast.List, ast.Tuple)):
            self.unsure(node, 'cannot resolve subprocess argv')
            return
        args = argv.elts
        if not args:
            return
        executable = args[0]
        if self.expr(executable) != Value('stdlib', 'sys', 'executable'):
            if not isinstance(executable, ast.Constant) or not isinstance(executable.value, str):
                self.unsure(executable, 'cannot resolve subprocess executable')
                return
            if not Path(executable.value).name.startswith(('python', 'pypy')):
                return
        for i, arg in enumerate(args):
            if not isinstance(arg, ast.Starred):
                continue
            # After a fixed -m target, argument expansion cannot switch
            # which code Python runs. Otherwise expansion may supply code.
            prefix = [arg.value if isinstance(arg, ast.Constant) else None for arg in args[1:i]]
            options = ('-B', '-E', '-I', '-s', '-S', '-u')
            target = next((j for j, flag in enumerate(prefix) if flag not in options), len(prefix))
            if len(prefix) > target + 1 and prefix[target] == '-m' and isinstance(prefix[target + 1], str):
                args = args[:target + 3]
                break
            self.unsure(node, 'cannot resolve unpacked subprocess argv')
            return
        for flag, argument in zip(args, args[1:]):
            if isinstance(flag, ast.Constant) and flag.value == '-c':
                script = (argument.value if isinstance(argument, ast.Constant) else
                          self.strings.get(argument.id) if isinstance(argument, ast.Name) else None)
                if not isinstance(script, str):
                    self.unsure(argument, f'cannot resolve Python subprocess code: {ast.unparse(argument)}')
                    continue
                try:
                    body = ast.parse(script).body
                except SyntaxError:
                    self.unsure(argument, 'cannot parse Python subprocess code')
                    continue
                outer, outer_strings = self.env, self.strings
                self.env, self.strings = {}, {}
                try:
                    self.statements(body, '')
                finally:
                    self.env, self.strings = outer, outer_strings
            if isinstance(flag, ast.Constant) and flag.value == '-m':
                if not isinstance(argument, ast.Constant) or not isinstance(argument.value, str):
                    self.unsure(argument, f'cannot resolve Python subprocess module: {ast.unparse(argument)}')
                elif self.source.module(argument.value):
                    module = argument.value
                    entry = self.source.module(f'{module}.__main__')
                    name = '__main__' if entry else module.split('.')[-1]
                    owner = module if entry else module.rpartition('.')[0]
                    symbol = Symbol(owner, name, f'python -m {module}', True)
                    self.symbols[symbol.key] = symbol

    def expr(self, node: ast.AST | None) -> Value:
        if node is None:
            return EXTERNAL
        if isinstance(node, ast.Name):
            if node.id in self.env:
                return self.env[node.id]
            if node.id in vars(builtins):
                return Value('builtin', name=node.id)
            return UNKNOWN
        if isinstance(node, ast.Attribute):
            return self.attribute(self.expr(node.value), node.attr, node)
        if isinstance(node, ast.NamedExpr):
            value = self.expr(node.value)
            self.bind(node.target, value)
            return value
        if isinstance(node, ast.Call):
            value = self.expr(node.func)
            args = [self.expr(arg) for arg in node.args]
            keyword_values = [self.expr(kw.value) for kw in node.keywords]
            if value.kind == 'builtin' and value.name in {'getattr', 'hasattr', 'setattr', 'delattr'}:
                if len(args) >= 2:
                    key = node.args[1]
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        result = self.attribute(args[0], key.value, node)
                        if value.name == 'getattr' and len(args) >= 3 and external(result) and not external(args[2]):
                            return UNKNOWN
                        return result
                    return self.unsure(node, f'dynamic {value.name} attribute {ast.unparse(key)}')
                return self.unsure(node, f'cannot resolve {value.name} arguments')
            if value.kind == 'builtin' and value.name in {'eval', 'exec', '__import__'}:
                if value.name == '__import__' and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    return self.resolve(node.args[0].value, '', node)
                return self.unsure(node, f'dynamic {value.name}: {ast.unparse(node.args[0]) if args else "?"}')
            if value.kind == 'local':
                function, _ = self.local_functions[int(value.name)]
                fixed = len(function.args.posonlyargs) + len(function.args.args)
                unpack = next((i for i, arg in enumerate(node.args) if isinstance(arg, ast.Starred)), None)
                if any(kw.arg is None for kw in node.keywords) or (
                    unpack is not None and (function.args.vararg is None or unpack < fixed)
                ):
                    return self.unsure(node, 'cannot bind unpacked arguments to local helper')
                keywords = {kw.arg: arg for kw, arg in zip(node.keywords, keyword_values) if kw.arg is not None}
                return self.call_local(int(value.name), args[:unpack], keywords)
            if value.kind == 'stdlib':
                if value.module == 'importlib' and value.name == 'import_module' and node.args:
                    target = node.args[0]
                    if isinstance(target, ast.Constant) and isinstance(target.value, str) and not target.value.startswith('.'):
                        return self.resolve(target.value, '', target)
                    return self.unsure(target, f'cannot resolve dynamic import: {ast.unparse(target)}')
                if value.module == 'subprocess' and value.name in {'run', 'call', 'check_call', 'check_output', 'Popen'}:
                    self.analyze_subprocess(node)
                if value.module == 'unittest.mock' and value.name == 'patch' and node.args:
                    target = node.args[0]
                    if isinstance(target, ast.Constant) and isinstance(target.value, str):
                        owner, _, attr = target.value.rpartition('.')
                        self.resolve(owner, attr, target)
                    else:
                        self.unsure(target, f'cannot resolve mock target: {ast.unparse(target)}')
                if value.module == 'unittest.mock' and value.name == 'patch.object' and len(args) >= 2:
                    target = node.args[1]
                    if isinstance(target, ast.Constant) and isinstance(target.value, str):
                        self.attribute(args[0], target.value, target)
                        if len(args) >= 3 and args[0].kind == 'class' and args[2].kind == 'local':
                            self.call_local(int(args[2].name), [Value('instance', args[0].module, args[0].name)])
                    else:
                        self.unsure(target, f'cannot resolve mock attribute: {ast.unparse(target)}')
                if result := _STDLIB_RESULTS.get((value.module, value.name)):
                    return result
                if (value.module, value.name) == ('pathlib', 'Path.resolve'):
                    return PATH
            if value.kind == 'builtin':
                if value.name in {'list', 'dict'} and not args and not keyword_values:
                    return Value(f'empty-{value.name}')
                if (value.name == 'next' and len(args) == 1 and not keyword_values and
                        not isinstance(node.args[0], ast.Starred) and args[0].kind == 'generator'):
                    return args[0].element
            if value.kind == 'third-party' and (value.module, value.name) in {('pytest', 'raises'), ('', 'pytest.raises')}:
                exception = args[0] if args and not isinstance(node.args[0], (ast.Tuple, ast.Starred)) else UNKNOWN
                return Value('exception-info', element=Value('instance', exception.module, exception.name)
                             if exception.kind == 'class' else UNKNOWN)
            if value.kind in {'builtin', 'stdlib', 'external', 'third-party'}:
                return EXTERNAL if all(external(arg) for arg in (*args, *keyword_values)) else UNKNOWN
            if value.kind == 'class':
                return Value('instance', value.module, value.name)
            if value.kind == 'function':
                _, decl = self.source.symbol(value.module, value.name)
                module = self.source.module(value.module)
                result = self.annotation(decl.returns, module, value.module, node)
                # For a locally passed callback, only use its return type if
                # the callee's annotation explicitly ties both return types.
                # Check callbacks even when their return value is not used.
                for arg, param in zip(args, (*decl.args.posonlyargs, *decl.args.args)):
                    if arg.kind == 'local':
                        returned = self.call_local(int(arg.name), [])
                        if result == UNKNOWN and isinstance(decl.returns, ast.Name) and param.annotation and any(
                            isinstance(n, ast.Name) and n.id == decl.returns.id for n in ast.walk(param.annotation)
                        ):
                            result = returned
                if result == UNKNOWN:
                    return Value('subject', value.module, value.name)
                return result
            return value if value.kind == 'subject' else UNKNOWN
        if isinstance(node, ast.Lambda):
            for default in (*node.args.defaults, *node.args.kw_defaults):
                self.expr(default)
            key = id(node)
            self.local_functions[key] = node, ''
            self.lambdas[key] = dict(self.env), dict(self.strings)
            return Value('local', name=str(key))
        if isinstance(node, ast.Await):
            return self.expr(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left, right = self.expr(node.left), self.expr(node.right)
            if left == PATH and (external(right) or isinstance(node.right, ast.JoinedStr)):
                return PATH
            return self.merge([left, right])
        if isinstance(node, ast.IfExp):
            self.expr(node.test)
            return self.merge([self.expr(node.body), self.expr(node.orelse)])
        if isinstance(node, (ast.List, ast.Dict)) and not (node.elts if isinstance(node, ast.List) else node.keys):
            return Value('empty-list' if isinstance(node, ast.List) else 'empty-dict')
        if isinstance(node, ast.Subscript):
            value = self.expr(node.value)
            self.expr(node.slice)
            if value.kind == 'list':
                return value if isinstance(node.slice, ast.Slice) else value.element or UNKNOWN
            if value.kind == 'instance':
                member = self.source.inherited_member(value.module, value.name, '__getitem__')
                if member:
                    sym, decl = self.source.symbol(*member)
                    self.symbols[sym.key] = sym
                    if isinstance(decl, Function):
                        return self.annotation(decl.returns, self.source.module(sym.module), sym.module, node)
            return value if value.kind in {'external', 'third-party', 'subject', 'stdlib'} else UNKNOWN
        if isinstance(node, ast.BoolOp):
            previous = self.env
            self.env = dict(previous)
            values = []
            try:
                for test in node.values:
                    values.append(self.expr(test))
                    if (isinstance(node.op, ast.And) and isinstance(test, ast.Call) and isinstance(test.func, ast.Name)
                        and test.func.id == 'isinstance' and test.func.id not in self.env
                        and len(test.args) == 2 and isinstance(test.args[0], ast.Name)):
                        typ = self.expr(test.args[1])
                        if typ.kind in {'class', 'stdlib'}:
                            self.env[test.args[0].id] = Value('instance', typ.module, typ.name) if typ.kind == 'class' else EXTERNAL
            finally:
                self.env = previous
            return EXTERNAL if all(external(value) for value in values) else self.merge(values)
        if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
            previous = self.env
            self.env = dict(previous)
            try:
                for generator in node.generators:
                    value = self.expr(generator.iter)
                    self.bind(generator.target, self.iterated(value))
                    for cond in generator.ifs:
                        self.expr(cond)
                value = self.expr(node.elt)
                if isinstance(node, ast.GeneratorExp) and value == PATH:
                    return Value('generator', element=PATH)
                return EXTERNAL if external(value) else UNKNOWN
            finally:
                self.env = previous
        results = [self.expr(child) for child in ast.iter_child_nodes(node)]
        if isinstance(node, ast.Constant):
            return EXTERNAL
        return UNKNOWN if UNKNOWN in results else next((v for v in results if v.kind != 'external'), EXTERNAL)

    def attribute(self, value: Value, attr: str, at: ast.AST) -> Value:
        if value.kind == 'exception-info':
            return value.element if attr == 'value' else EXTERNAL
        if value.kind == 'third-party':
            return Value('third-party', value.module, '.'.join(filter(None, (value.name, attr))))
        if value.kind == 'empty-list' and attr in {'append', 'extend', 'insert', 'clear', 'sort', 'reverse', 'copy', 'pop', 'remove', 'count', 'index'}:
            return Value('unknown-result')
        if value.kind == 'empty-dict' and attr in {'clear', 'copy', 'get', 'items', 'keys', 'pop', 'popitem', 'setdefault', 'update', 'values'}:
            return Value('unknown-result')
        if value.kind == 'stdlib-instance':
            cls = _STDLIB_TYPES[value.module, value.name]
            if cls is CompletedProcess:
                # These fields are set on the instance, not the class.
                if attr == 'args':
                    # CompletedProcess preserves the caller's argv object.
                    return UNKNOWN
                if attr in {'returncode', 'stderr', 'stdout'}:
                    return EXTERNAL
            if not any(attr in vars(base) for base in cls.__mro__):
                return self.unsure(at, f'cannot resolve attribute {attr}: {ast.unparse(at)}')
            if attr.startswith('__') and attr.endswith('__'):
                # Reflective members can expose stored inputs (e.g. via __dict__).
                return UNKNOWN
            if value == PATH:
                if attr == 'parent':
                    return PATH
                if attr == 'resolve':
                    return Value('stdlib', 'pathlib', 'Path.resolve')
            return EXTERNAL
        if value.kind == 'stdlib':
            if value.module == 'builtins' and not value.name and attr in vars(builtins):
                return Value('builtin', name=attr)
            return Value('stdlib', value.module, '.'.join(filter(None, (value.name, attr))))
        if value.kind == 'module':
            return self.resolve(value.module, attr, at)
        if value.kind in {'instance', 'class'}:
            owner, member = self.source.inherited_member(value.module, value.name, attr) or (
                value.module, f'{value.name}.{attr}',
            )
            result = self.resolve(owner, member, at)
            if value.kind == 'instance' and result.kind == 'function':
                _, decl = self.source.symbol(result.module, result.name)
                if any(ast.unparse(d).rsplit('.', 1)[-1] in {'property', 'cached_property'} for d in decl.decorator_list):
                    return self.annotation(decl.returns, self.source.module(owner), owner, at)
            return result
        if value.kind in {'subject', 'unknown', 'list', 'empty-list', 'empty-dict'}:
            return self.unsure(at, f'cannot resolve attribute {attr}: {ast.unparse(at)}')
        return EXTERNAL

    @staticmethod
    def iterated(value: Value) -> Value:
        if value.kind == 'list':
            return value.element or UNKNOWN
        return EXTERNAL if value == EXTERNAL else UNKNOWN

    def bind(self, target: ast.AST, value: Value) -> None:
        if isinstance(target, (ast.Name, ast.arg)):
            name = target.id if isinstance(target, ast.Name) else target.arg
            self.env[name] = value
            self.strings.pop(name, None)
        elif isinstance(target, ast.Starred):
            self.bind(target.value, UNKNOWN)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                self.bind(item, value if value == EXTERNAL else UNKNOWN)
        else:
            self.expr(target)

    def statements(self, statements: list[ast.stmt], package: str) -> None:
        # Function bodies are analysed after the enclosing scope is scanned so
        # they can see global imports anywhere in the module.
        delayed = []
        for stmt in statements:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for alias in stmt.names:
                    if alias.name == '*':
                        self.unsure(stmt, f'cannot resolve wildcard import from {stmt.module}')
                        continue
                    name = alias.asname or (alias.name if isinstance(stmt, ast.ImportFrom) else alias.name.split('.')[0])
                    target = import_target(stmt, name, package)
                    self.env[name] = self.resolve(*target, stmt)
                    self.strings.pop(name, None)
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                value = self.expr(stmt.value)
                if isinstance(stmt, ast.AnnAssign):
                    annotation = self.expr(stmt.annotation)
                    if annotation.kind == 'class':
                        value = Value('instance', annotation.module, annotation.name)
                for target in stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]:
                    self.bind(target, value)
                    if isinstance(target, ast.Name) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                        self.strings[target.id] = stmt.value.value
            elif isinstance(stmt, (ast.AugAssign, ast.Delete)):
                self.expr(stmt)
                for target in [stmt.target] if isinstance(stmt, ast.AugAssign) else stmt.targets:
                    self.bind(target, UNKNOWN)
            elif isinstance(stmt, Function):
                self.strings.pop(stmt.name, None)
                self.env[stmt.name] = Value('local', name=str(id(stmt)))
                self.local_functions[id(stmt)] = stmt, package
                delayed.append(stmt)
                for expr in (*stmt.decorator_list, *stmt.args.defaults, *stmt.args.kw_defaults, stmt.returns):
                    self.expr(expr)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    value = self.expr(item.context_expr)
                    if item.optional_vars:
                        self.bind(item.optional_vars, value)
                self.statements(stmt.body, package)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                value = self.expr(stmt.iter)
                self.bind(stmt.target, self.iterated(value))
                self.statements(stmt.body, package)
                self.statements(stmt.orelse, package)
            elif isinstance(stmt, ast.ClassDef):
                for expr in (*stmt.bases, *stmt.decorator_list):
                    self.expr(expr)
                outer, outer_strings = self.env, self.strings
                self.env, self.strings = dict(outer), dict(outer_strings)
                self.statements(stmt.body, package)
                self.env, self.strings = outer, outer_strings
                self.env[stmt.name] = UNKNOWN
                self.strings.pop(stmt.name, None)
            elif isinstance(stmt, (ast.If, ast.While, ast.Try)):
                branches = [stmt.body, stmt.orelse]
                if isinstance(stmt, ast.Try):
                    for handler in stmt.handlers:
                        self.expr(handler.type)
                        branches.append(handler.body)
                else:
                    self.expr(stmt.test)
                outer, outer_strings = self.env, self.strings
                alternatives, strings = [], []
                for branch in branches:
                    self.env, self.strings = dict(outer), dict(outer_strings)
                    self.statements(branch, package)
                    alternatives.append(self.env)
                    strings.append(self.strings)
                self.strings = {k: v for k, v in strings[0].items() if all(d.get(k) == v for d in strings)}
                merged = {k: v for k, v in alternatives[0].items() if all(d.get(k) == v for d in alternatives)}
                self.env = {**{k: UNKNOWN for d in alternatives for k in d}, **merged}
                if isinstance(stmt, ast.Try):
                    self.statements(stmt.finalbody, package)
            elif isinstance(stmt, ast.Return):
                value = self.expr(stmt.value)
                if self.returns:
                    self.returns[-1].append(value)
            else:
                for node in ast.iter_child_nodes(stmt):
                    self.expr(node)
        for stmt in delayed:
            # Inspect tests/helpers not called by the surrounding script too.
            if id(stmt) not in self.visited_functions:
                self.call_local(id(stmt), [])


def check_python(reference: Path, start: Path, files: list[str]) -> dict:
    old, new = Source(start, set()), Source(reference, set(files))
    references, unresolved, declarations = {}, {}, {}
    for path in files:
        package = '.'.join(Path(path).parts[:-1])
        finder = References(new, path)
        finder.env.update(__file__=EXTERNAL, __name__=EXTERNAL, __package__=EXTERNAL)
        finder.statements(ast.parse((reference / path).read_bytes(), filename=path).body, package)
        finder.inspect_lambdas()
        references[path] = [vars(sym) for _, sym in sorted(finder.symbols.items())]
        unresolved[path] = sorted(finder.unresolved)
        for sym in finder.symbols.values():
            prior = old.symbol(sym.module, sym.name)
            if prior is not None:
                declarations[sym.key] = vars(prior[0])
            elif sym.declaration.startswith('python -m ') and old.module(f'{sym.module}.{sym.name}'.lstrip('.')):
                declarations[sym.key] = vars(sym)
    return {'references': references, 'unresolved': unresolved, 'declarations': declarations}
