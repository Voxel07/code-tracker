"""Read the CMake metadata of a configured, single-configuration build."""

from collections import defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shlex


QUERY = Path('.cmake/api/v1/query/client-code-tracker/codemodel-v2')


class BuildError(Exception):
    pass


@dataclass(frozen=True)
class CompileUnit:
    target: str
    source: Path
    directory: Path
    arguments: tuple[str, ...]


@dataclass
class Build:
    source_dir: Path
    build_dir: Path
    configuration: str
    targets: list[str]
    units: list[CompileUnit]
    warnings: list[str]


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def link_words(target):
    for fragment in target.get('link', {}).get('commandFragments', []):
        if fragment['role'] in ('libraries', 'flags'):
            yield from shlex.split(fragment['fragment'])


def link_backtrace(target, dependency):
    graph = target.get('backtraceGraph', {})
    index = dependency.get('backtrace')
    while index is not None:
        node = graph['nodes'][index]
        command = node.get('command')
        if command is not None and graph['commands'][command] == 'target_link_libraries':
            return True
        index = node.get('parent')
    return False


def object_owner(path):
    match = re.search(r'(^|/)CMakeFiles/[^/]+\.dir/', path.as_posix())
    return Path(path.as_posix()[:match.end()]) if match else None


def target_closure(root, targets, source_dir, build_dir):
    artifacts = defaultdict(set)
    object_dirs = defaultdict(set)
    for identity, target in targets.items():
        for artifact in target.get('artifacts', []):
            artifacts[(build_dir / artifact['path']).resolve()].add(identity)
        directory = build_dir / target['paths']['build']
        object_dirs[(directory / 'CMakeFiles' / f"{target['name']}.dir").resolve()].add(identity)

    selected = set()
    pending = [root]
    while pending:
        identity = pending.pop()
        if identity in selected or identity not in targets:
            continue
        selected.add(identity)
        target = targets[identity]
        for field in ('linkLibraries', 'interfaceLinkLibraries'):
            pending.extend(entry['id'] for entry in target.get(field, []) if 'id' in entry)
        # Older codemodels provide link fragments and a build dependency graph.
        # Only use build edges attributed to target_link_libraries, since
        # add_dependencies also points at tools that generate sources.
        pending.extend(dep['id'] for dep in target.get('dependencies', [])
                       if link_backtrace(target, dep))
        for word in link_words(target):
            for directory in (build_dir, build_dir / target['paths']['build']):
                pending.extend(artifacts.get((directory / word).resolve(), ()))
        for source in target.get('sources', []):
            path = (source_dir / source['path']).resolve()
            owner = object_owner(path)
            if owner:
                pending.extend(object_dirs.get(owner, ()))
    return selected


def compile_output(entry, arguments):
    # The actual -o path is relative to the command's working directory.
    # In CMake's Makefile database, the optional output field can instead
    # be relative to the top-level build directory.
    for index, argument in enumerate(arguments[:-1]):
        if argument == '-o':
            return arguments[index + 1]
    return entry.get('output')


def load_build(build_dir, target_name):
    build_dir = build_dir.resolve()
    reply_dir = build_dir / '.cmake/api/v1/reply'
    replies = sorted(reply_dir.glob('index-*.json'))
    if not replies:
        raise BuildError(f'No CMake File API reply in {build_dir}. Run prepare and reconfigure.')
    reply = read_json(replies[-1])
    generator = reply['cmake']['generator']
    if generator.get('multiConfig') or generator['name'] not in ('Ninja', 'Unix Makefiles'):
        raise BuildError('Configure a single-configuration Ninja or Unix Makefiles build.')
    codemodel_ref = next((entry for entry in reply['objects']
                          if entry['kind'] == 'codemodel' and entry['version']['major'] == 2), None)
    if codemodel_ref is None:
        raise BuildError(f'No CMake codemodel in {build_dir}. Run prepare and reconfigure.')

    codemodel = read_json(reply_dir / codemodel_ref['jsonFile'])
    source_dir = Path(codemodel['paths']['source']).resolve()
    configuration, = codemodel['configurations']
    targets = {entry['id']: read_json(reply_dir / entry['jsonFile'])
               for entry in (*configuration['targets'], *configuration.get('abstractTargets', []))}
    target_id = next((identity for identity, entry in targets.items()
                      if entry['name'] == target_name), None)
    if target_id is None:
        available = ', '.join(sorted({entry['name'] for entry in targets.values()}))
        raise BuildError(f'Target {target_name!r} is absent in {build_dir}. Targets: {available}')

    selected = target_closure(target_id, targets, source_dir, build_dir)
    source_owners = defaultdict(set)
    for identity, target in targets.items():
        for source in target.get('sources', []):
            group = source.get('compileGroupIndex')
            if group is not None and target['compileGroups'][group]['language'] == 'CXX':
                source_owners[(source_dir / source['path']).resolve()].add(identity)

    database_path = build_dir / 'compile_commands.json'
    if not database_path.is_file():
        raise BuildError(f'Missing {database_path}. Configure with CMAKE_EXPORT_COMPILE_COMMANDS=ON.')
    matched = set()
    units = []
    for entry in read_json(database_path):
        directory = (build_dir / entry['directory']).resolve()
        source = (directory / entry['file']).resolve()
        owners = source_owners[source]
        if not selected.intersection(owners):
            continue
        arguments = tuple(entry['arguments'] if 'arguments' in entry else shlex.split(entry['command']))
        if not arguments:
            raise BuildError(f'Empty compiler command for {source}.')
        output = compile_output(entry, arguments)
        owner_dirs = {object_owner((base / output).resolve()) for base in (directory, build_dir)} if output else set()
        matching = {identity for identity in owners if (
            build_dir / targets[identity]['paths']['build'] / 'CMakeFiles' /
            f"{targets[identity]['name']}.dir").resolve() in owner_dirs}
        if len(matching) != 1:
            raise BuildError(f'Cannot assign the compile command for {source} to one CMake target '
                             f'(output: {output or "missing"}).')
        identity, = matching
        if identity in selected:
            units.append(CompileUnit(targets[identity]['name'], source, directory, arguments))
            matched.add((source, identity))

    expected = {(source, identity) for source, owners in source_owners.items()
                for identity in selected.intersection(owners)}
    warnings = [f'No compile command for {targets[identity]["name"]}: {source}'
                for source, identity in sorted(expected - matched)]
    if not units:
        raise BuildError(f'No C++ compile commands for target {target_name!r} in {build_dir}.')
    return Build(source_dir, build_dir, configuration['name'],
                 sorted(targets[identity]['name'] for identity in selected), units, warnings)
