"""Build a product-scoped SQLite index using Clang's C++ parser."""

from functools import cache
import json
from pathlib import Path
import shlex
import sqlite3


SCHEMA = '''
CREATE TABLE IF NOT EXISTS products (
    name TEXT PRIMARY KEY, target TEXT NOT NULL, configuration TEXT NOT NULL,
    build_dir TEXT NOT NULL, targets TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS units (
    id INTEGER PRIMARY KEY, product TEXT NOT NULL REFERENCES products(name) ON DELETE CASCADE,
    build_dir TEXT NOT NULL, target TEXT NOT NULL, source TEXT NOT NULL,
    directory TEXT NOT NULL, arguments TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS units_product ON units(product);
CREATE TABLE IF NOT EXISTS nodes (
    product TEXT REFERENCES products(name) ON DELETE CASCADE,
    id TEXT, name TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY (product, id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS files (
    product TEXT REFERENCES products(name) ON DELETE CASCADE,
    path TEXT, content TEXT, PRIMARY KEY (product, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS locations (
    unit INTEGER REFERENCES units(id) ON DELETE CASCADE,
    node TEXT, role TEXT, path TEXT, line INTEGER, column INTEGER,
    PRIMARY KEY (unit, node, role, path, line, column)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS locations_node ON locations(node);
CREATE TABLE IF NOT EXISTS edges (
    unit INTEGER REFERENCES units(id) ON DELETE CASCADE,
    source TEXT, destination TEXT, role TEXT, path TEXT, line INTEGER, column INTEGER,
    PRIMARY KEY (unit, source, destination, role, path, line, column)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS edges_source ON edges(source);
CREATE INDEX IF NOT EXISTS edges_destination ON edges(destination);
CREATE TABLE IF NOT EXISTS diagnostics (
    id INTEGER PRIMARY KEY, product TEXT NOT NULL REFERENCES products(name) ON DELETE CASCADE,
    unit INTEGER, severity INTEGER NOT NULL, message TEXT NOT NULL,
    path TEXT, line INTEGER, column INTEGER
);
CREATE INDEX IF NOT EXISTS diagnostics_product ON diagnostics(product);
'''


def connect(database, *, read_only=False):
    address = database.resolve().as_uri() + '?mode=ro' if read_only else database
    connection = sqlite3.connect(address, uri=read_only)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys = ON')
    return connection


def expand_response_files(arguments, directory, seen=frozenset()):
    for argument in arguments:
        response = (directory / argument[1:]).resolve() if argument.startswith('@') else None
        if response and response.is_file():
            if response in seen:
                raise ValueError(f'Cyclic compiler response file: {response}')
            yield from expand_response_files(shlex.split(response.read_text(encoding='utf-8')),
                                             directory, seen | {response})
        else:
            yield argument


def clang_arguments(unit, resource_dir):
    command = list(expand_response_files(unit.arguments, unit.directory))
    while command and Path(command[0]).name in ('ccache', 'sccache', 'distcc', 'icecc'):
        command.pop(0)
    result = [f'-working-directory={unit.directory}']
    if resource_dir:
        result.append(f'-resource-dir={resource_dir}')
    roots = set()
    include_flags = ('-isystem', '-iquote', '-idirafter', '-I')
    arguments = iter(command[1:])
    for arg in arguments:
        if arg in ('-o', '-MF', '-MT', '-MQ', '-MJ'):
            next(arguments, None)
            continue
        if arg in ('-c', '-MD', '-MMD', '-MP', '-MG') or arg.startswith(('-MF', '-MT', '-MQ', '-MJ')):
            continue
        if not arg.startswith('-') and (unit.directory / arg).resolve() == unit.source:
            continue
        result.append(arg)
        for flag in include_flags:
            if arg.startswith(flag):
                path = arg[len(flag):]
                if not path:
                    path = next(arguments, '')
                    if path:
                        result.append(path)
                if path and not path.startswith(('=', '$SYSROOT')):
                    roots.add((unit.directory / path).resolve())
                break
    return result, roots


class UnitIndexer:
    def __init__(self, connection, product, unit_id, unit, roots, known_files, kinds):
        self.db = connection
        self.product = product
        self.unit_id = unit_id
        self.unit = unit
        self.roots = roots
        self.known_files = known_files
        self.kinds = kinds
        self.path = cache(lambda filename: (unit.directory / filename).resolve())
        self.in_roots = cache(lambda path: any(path.is_relative_to(root) for root in roots))
        self.callables = {kinds.FUNCTION_DECL, kinds.FUNCTION_TEMPLATE, kinds.CXX_METHOD,
                          kinds.CONSTRUCTOR, kinds.DESTRUCTOR, kinds.CONVERSION_FUNCTION}

    def source_path(self, location):
        filename = location.file
        if filename is None:
            return None
        path = self.path(filename.name)
        if self.in_roots(path) or not location.is_in_system_header:
            return path
        return None

    def add_file(self, path):
        identity = f'file:{path}'
        if path not in self.known_files:
            try:
                content = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                content = None
            self.db.execute('INSERT INTO files VALUES (?, ?, ?)', (self.product, str(path), content))
            self.db.execute('INSERT INTO nodes VALUES (?, ?, ?, ?)',
                            (self.product, identity, path.name, 'File'))
            self.known_files.add(path)
        return identity

    def add_symbol(self, cursor):
        identity = cursor.get_usr()
        if not identity or not cursor.spelling:
            return None
        kind = cursor.kind.name.replace('_', ' ').title()
        name = cursor.displayname or cursor.spelling
        self.db.execute('INSERT OR IGNORE INTO nodes VALUES (?, ?, ?, ?)',
                        (self.product, identity, name, kind))
        return identity

    def add_edge(self, source, destination, role, path, location):
        self.add_file(path)
        self.db.execute('INSERT OR IGNORE INTO edges VALUES (?, ?, ?, ?, ?, ?, ?)',
                        (self.unit_id, source, destination, role, str(path), location.line,
                         location.column))

    def walk(self, translation_unit):
        self.add_file(self.unit.source)
        stack = [(iter(translation_unit.cursor.get_children()), None, None)]
        while stack:
            children, owner, caller = stack[-1]
            cursor = next(children, None)
            if cursor is None:
                stack.pop()
                continue
            kind = cursor.kind
            location = cursor.location
            path = self.source_path(location)
            if path is None:
                continue
            if kind == self.kinds.INCLUSION_DIRECTIVE:
                included = cursor.get_included_file()
                if included:
                    included_location = type(location).from_position(translation_unit, included, 1, 1)
                    destination = self.source_path(included_location)
                    if destination:
                        self.add_edge(self.add_file(path), self.add_file(destination),
                                      'Includes', path, location)
                continue

            next_owner, next_caller = owner, caller
            if kind.is_declaration() or kind == self.kinds.MACRO_DEFINITION:
                symbol = self.add_symbol(cursor)
                if symbol:
                    is_definition = cursor.is_definition() or kind == self.kinds.MACRO_DEFINITION
                    role = 'Definition' if is_definition else 'Declaration'
                    self.db.execute('INSERT OR IGNORE INTO locations VALUES (?, ?, ?, ?, ?, ?)',
                                    (self.unit_id, symbol, role, str(path), location.line, location.column))
                    self.add_edge(self.add_file(path), symbol, 'Declares', path, location)
                    if owner and owner != symbol:
                        self.add_edge(owner, symbol, 'Contains', path, location)
                    if kind != self.kinds.PARM_DECL:
                        next_owner = symbol
                    if kind in self.callables:
                        next_caller = symbol
            elif kind.is_reference() or kind in (self.kinds.CALL_EXPR, self.kinds.DECL_REF_EXPR,
                                                 self.kinds.MEMBER_REF_EXPR, self.kinds.MACRO_INSTANTIATION):
                referenced = cursor.referenced
                if referenced and self.source_path(referenced.location):
                    destination = self.add_symbol(referenced)
                    if destination:
                        is_call = kind == self.kinds.CALL_EXPR
                        relation = 'Calls' if is_call else 'References'
                        origin = (caller or owner) if is_call else owner
                        self.add_edge(origin or self.add_file(path), destination, relation, path, location)
            stack.append((iter(cursor.get_children()), next_owner, next_caller))


def index_product(database, product, target, builds, extra_roots, resource_dir, progress):
    from clang import cindex

    compiler = cindex.Index.create()
    database.parent.mkdir(parents=True, exist_ok=True)
    db = connect(database)
    main, *dependencies = builds
    known_files = set()
    seen_units = set()
    count = 0
    errors = 0
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute('DELETE FROM products WHERE name = ?', (product,))
            targets = [name for build in builds for name in build.targets]
            db.execute('INSERT INTO products VALUES (?, ?, ?, ?, ?)',
                       (product, target, main.configuration, str(main.build_dir), json.dumps(targets)))
            for build in (main, *dependencies):
                for warning in build.warnings:
                    db.execute('INSERT INTO diagnostics (product, severity, message) VALUES (?, ?, ?)',
                               (product, 3, warning))
                    errors += 1
                for unit in build.units:
                    if (build.build_dir, unit) in seen_units:
                        continue
                    seen_units.add((build.build_dir, unit))
                    count += 1
                    progress(f'[{count}] {unit.target} · {unit.source.name}')
                    unit_id = db.execute('INSERT INTO units VALUES (NULL, ?, ?, ?, ?, ?, ?)',
                                         (product, str(build.build_dir), unit.target, str(unit.source),
                                          str(unit.directory), json.dumps(unit.arguments))).lastrowid
                    try:
                        arguments, includes = clang_arguments(unit, resource_dir)
                        translation_unit = compiler.parse(
                            str(unit.source), args=arguments,
                            options=cindex.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)
                    except (OSError, ValueError, cindex.TranslationUnitLoadError) as error:
                        db.execute('INSERT INTO diagnostics (product, unit, severity, message, path) '
                                   'VALUES (?, ?, ?, ?, ?)',
                                   (product, unit_id, 4, str(error), str(unit.source)))
                        errors += 1
                        continue

                    roots = includes | extra_roots | {build.build_dir, build.source_dir, unit.source.parent}
                    indexer = UnitIndexer(db, product, unit_id, unit, roots, known_files, cindex.CursorKind)
                    for diagnostic in translation_unit.diagnostics:
                        if diagnostic.severity >= cindex.Diagnostic.Warning:
                            loc = diagnostic.location
                            path = indexer.path(loc.file.name) if loc.file else unit.source
                            indexer.add_file(path)
                            db.execute('INSERT INTO diagnostics VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)',
                                       (product, unit_id, diagnostic.severity, diagnostic.spelling,
                                        str(path), loc.line, loc.column))
                            errors += diagnostic.severity >= cindex.Diagnostic.Error
                    indexer.walk(translation_unit)
    finally:
        db.close()
    return count, errors
