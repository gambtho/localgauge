"""Preflight the project identifiers a real task's hidden tests require."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from evals.capture_reconcile import is_test_path
from evals.real_task_python_names import check_python
from evals.real_tasks import _apply_patch, _git_environment
from evals.run_hybrid import _prepare_task
from evals.sandbox import BUBBLEWRAP, OfflineSandboxPaths, build_offline_bwrap_command
from evals.validate_real_tasks import discover_real_tasks


def hidden_paths(patch: Path) -> list[str]:
    output = subprocess.run(
        ['git', 'apply', '--numstat', '-z', str(patch.resolve())], env=_git_environment(),
        capture_output=True, check=True, timeout=60,
    ).stdout
    return sorted({row.split(b'\t', 2)[2].decode() for row in output.split(b'\0') if row})


# Split only outside quoted literals (Python and Go). A multiline literal
# stays together, so its contents cannot supply a separate contract line.
_CONTRACT_TOKENS = re.compile(
    r'''"""(?:\\[\s\S]|(?!""")[^\\])*"""|\x27\x27\x27(?:\\[\s\S]|(?!\x27\x27\x27)[^\\])*\x27\x27\x27'''
    r'''|"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|`[^`]*`|[^\S\n]+|\n|.''', re.S,
)


def _contract_lines(code: str) -> list[str]:
    lines = [[]]
    for token in _CONTRACT_TOKENS.findall(code):
        if token == '\n':
            lines.append([])
        else:
            lines[-1].append(' ' if token.isspace() else token)
    return [''.join(line).strip() for line in lines if line]


def grade_names(report: dict, prompt: str) -> dict:
    # A complete declaration must be provided as code, not a substring hit in
    # prose (e.g. Foo is not covered by FooBar or a different overload).
    fence = r'```[^\n]*\n(.*?)```'
    blocks = [_contract_lines(block) for block in re.findall(fence, prompt, re.S)]
    prose = re.sub(fence, '', prompt, flags=re.S)
    blocks.extend(_contract_lines(span) for span in re.findall(r'(?<!`)`([^`\n]+)`(?!`)', prose))
    single_lines = {line for block in blocks for line in block}

    def matches(module: str, declaration: str) -> bool:
        lines = _contract_lines(declaration)
        if not lines:
            return False
        prefixed = [f'{module}: {lines[0]}', *lines[1:]]
        if len(lines) == 1:
            return lines[0] in single_lines or prefixed[0] in single_lines
        return any(block[i:i + len(lines)] in (lines, prefixed)
                   for block in blocks for i in range(len(block) - len(lines) + 1))
    out = {}
    for path, refs in report['references'].items():
        refs = [dict(ref) for ref in refs]
        for ref in refs:
            key = f"{ref['module']}.{ref['name']}"
            prior = report['declarations'].get(key, {})
            decorators = ref.get('decorators', ())
            old_decorators = prior.get('decorators', ())
            signature = ref['declaration']
            decorated = '\n'.join((*decorators, signature))
            shape = ref.get('structshape')
            same_internal_shape = not ref['public'] and shape and shape == prior.get('structshape')
            if (prior.get('declaration') == signature and old_decorators == decorators) or same_internal_shape:
                ref['status'] = 'start'
            elif not ref['public']:
                ref['status'] = 'new-internal'
            elif matches(ref['module'], decorated) or (
                old_decorators == decorators and matches(ref['module'], signature)
            ):
                ref['status'] = 'prompt'
            else:
                ref['status'] = 'missing-contract'
        unresolved = report['unresolved'].get(path, [])
        out[path] = {'references': refs, 'unresolved': unresolved}
    for path in report['unresolved'].keys() - out.keys():
        out[path] = {'references': [], 'unresolved': report['unresolved'][path]}
    return {'pass': bool(out) and all(
        not row['unresolved'] and all(ref['status'] in {'start', 'prompt'} for ref in row['references'])
        for row in out.values()
    ), 'files': out}


def _go_configurations(commands) -> list[tuple[dict[str, str], str]]:
    configs = set()
    for command in commands:
        if 'go' not in command or 'test' not in command:
            continue
        env = tuple(sorted(arg.split('=', 1) for arg in command[:command.index('go')]
                           if '=' in arg and arg.partition('=')[0] in {'GOOS', 'GOARCH', 'CGO_ENABLED'}))
        # Use the same package visibility constraints as the judged tests.
        tags = next((arg.split('=', 1)[1] for arg in command if arg.startswith('-tags=')), '')
        if '-tags' in command:
            index = command.index('-tags') + 1
            if index == len(command):
                raise ValueError('missing Go test build tags')
            tags = command[index]
        configs.add((tuple(tuple(pair) for pair in env), tags))
    return [(dict(env), tags) for env, tags in sorted(configs or {((), '')})]


def _go_metadata(root: Path, name: str) -> Path | None:
    # These two fixed, top-level paths are read on the host, before the
    # sandbox starts. Do not follow links supplied by any of the patches.
    path = root / name
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f'cannot check Go names: {name} is not regular metadata')
    return path if path.is_file() else None


def _go_run(root: Path, state: Path, module_cache: Path, files: list[str], packages: list[str],
            env: dict[str, str], tags: str) -> dict:
    env = {**env, 'GODEBUG': 'gotypesalias=1'}
    # Listing packages can normalize module metadata. Make those changes on a
    # scratch copy, not in the read-only source tree being compared.
    mod, checksum = (_go_metadata(root, name) for name in ('go.mod', 'go.sum'))
    if mod is not None:
        (state / 'names.mod').unlink(missing_ok=True)
        shutil.copyfile(mod, state / 'names.mod')
        (state / 'names.sum').unlink(missing_ok=True)
        if checksum is not None:
            shutil.copyfile(checksum, state / 'names.sum')
        env['GOFLAGS'] = '-mod=mod -modfile=/sandbox/names.mod'
    paths = OfflineSandboxPaths.from_host()
    if paths.backend != BUBBLEWRAP:
        raise RuntimeError('checking Go names needs Bubblewrap: the command names sandbox paths in its arguments')
    command = build_offline_bwrap_command(
        paths, task_dir=root, state_dir=state,
        module_cache=module_cache, inner_command=['env', *(f'{key}={value}' for key, value in env.items()),
                                                 '/sandbox/go-names'],
    )
    completed = subprocess.run(
        command, input=json.dumps({'Files': files, 'Packages': packages, 'Tags': tags}),
        text=True, capture_output=True, timeout=180, check=False,
    )
    if completed.returncode:
        raise ValueError(completed.stderr.strip())
    return json.loads(completed.stdout)


def _normalize_go(symbol: dict) -> dict:
    return {key.lower(): value for key, value in {**symbol, 'Module': symbol['Package']}.items()
            if key != 'Package'}


def _go_report(reference: Path, start: Path, state: Path, cache: Path, binary: Path,
               files: list[str], env: dict[str, str] | None = None, tags: str = '') -> dict:
    env = env or {}
    state.mkdir()
    shutil.copyfile(binary, state/'go-names')
    (state/'go-names').chmod(0o755)
    directories = sorted({'./' + str(PurePosixPath(file).parent) for file in files})
    current = _go_run(reference, state, cache, files, directories, env, tags)
    packages = {ref['Package'] for refs in current['references'].values() for ref in refs}
    packages.update(directory for directory in directories if (start / directory).is_dir())
    old = _go_run(start, state, cache, [], sorted(packages), env, tags) if packages else {'declarations': {}}
    current['declarations'] = {key: _normalize_go(symbol) for key, symbol in old['declarations'].items()}
    current['references'] = {path: [_normalize_go(ref) for ref in refs] for path, refs in current['references'].items()}
    return current


def check_hidden_names(fixture: Path, cache: Path, scratch: Path, binary: Path | None) -> dict:
    task = _prepare_task(fixture, cache, scratch / 'prepared')
    manifest = task.spec
    patch = manifest.patches.get('hidden')
    if patch is None:
        return {'pass': False, 'error': 'no hidden patch'}
    start, root = scratch / 'start', scratch / 'reference'
    for destination in (start, root):
        shutil.copytree(task.root, destination, symlinks=True, ignore=shutil.ignore_patterns('.git'))
    _apply_patch(root, manifest.patches[str(manifest.acceptance.options.get('reference_patch', 'reference'))])
    _apply_patch(root, patch)
    files = hidden_paths(patch)
    for file in files:
        path = root / file
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            return {'pass': False, 'error': f'unsafe hidden file: {file}'}
    suffix = '.go' if manifest.runtime.language == 'go' else '.py'
    analysed = [file for file in files if file.endswith(suffix) and (root / file).is_file()]
    if not analysed:
        return {'pass': False, 'error': 'no analysable hidden tests'}
    extra = {file: ['unrecognised hidden file'] for file in files
             if file not in analysed and (root / file).exists() and (
                 not is_test_path(file) or file.endswith(('.sh', '.go', '.py', '.rs', '.js', '.ts'))
             )}

    def grade(report: dict) -> dict:
        report['unresolved'].update(extra)
        return grade_names(report, manifest.prompt)

    if suffix != '.go':
        return grade(check_python(root, start, analysed))
    if binary is None:
        raise ValueError('missing Go name checker binary')
    configurations = _go_configurations(manifest.runtime.commands)
    results = [grade(_go_report(root, start, scratch/f'state-{i}', cache/'go-mod', binary,
                                analysed, env, tags)) for i, (env, tags) in enumerate(configurations)]
    if len(results) == 1:
        return results[0]
    return {'pass': all(result['pass'] for result in results), 'configurations': [
        {'env': env, 'tags': tags, **result} for (env, tags), result in zip(configurations, results)
    ]}


def build_go_checker(output: Path) -> None:
    environment = {**os.environ, 'GO111MODULE': 'off', 'GOENV': 'off', 'GOWORK': 'off',
                   'GOTOOLCHAIN': 'local', 'GOPROXY': 'off', 'CGO_ENABLED': '0', 'GOFLAGS': ''}
    for name in ('GOARCH', 'GOOS'):
        environment.pop(name, None)
    subprocess.run(['go', 'build', '-o', str(output), str(Path(__file__).with_name('real_task_go_names.go'))],
                   env=environment, check=True, timeout=120)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir', type=Path, required=True)
    parser.add_argument('--task', action='append', required=True)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    rows = []
    with tempfile.TemporaryDirectory(prefix='real-task-names-') as directory:
        scratch = Path(directory)
        binary = scratch / 'go-names'
        for i, slug in enumerate(args.task):
            try:
                (fixture,) = discover_real_tasks(repo, slug)
                if json.loads(fixture.read_bytes())['runtime']['language'] == 'go' and not binary.is_file():
                    build_go_checker(binary)
                row = check_hidden_names(fixture, args.cache_dir.resolve(), scratch / str(i), binary)
            except (OSError, RuntimeError, TypeError, ValueError, KeyError, SyntaxError, subprocess.SubprocessError) as error:
                row = {'pass': False, 'error': str(error)}
            rows.append({'name': slug, **row})
    passed = all(row['pass'] for row in rows)
    print(json.dumps({'pass': passed, 'tasks': rows}, indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
