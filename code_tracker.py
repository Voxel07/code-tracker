"""Command-line entry points for preparing, indexing and exploring a CMake build."""

import argparse
from pathlib import Path
import sqlite3
import sys

from build_model import BuildError, QUERY, load_build
from code_index import index_product


DEFAULT_DB = Path('.code-tracker/index.sqlite')


def main():
    parser = argparse.ArgumentParser(description='Explore C++ code in a configured product build.')
    commands = parser.add_subparsers(dest='command', required=True)
    prepare = commands.add_parser('prepare', help='Request CMake File API data before configuration')
    prepare.add_argument('build_dir', type=Path)
    index = commands.add_parser('index', help='Index one product from its configured build directories')
    index.add_argument('--product', required=True, help='Name displayed in the explorer')
    index.add_argument('--build-dir', type=Path, required=True)
    index.add_argument('--target', required=True, help='Root CMake target for this product')
    index.add_argument('--dependency', action='append', nargs=2, default=[], metavar=('BUILD_DIR', 'TARGET'),
                       help='Also index a separately built dependency or another product root')
    index.add_argument('--source-root', action='append', type=Path, default=[],
                       help='Include headers under this path even when treated as system headers')
    index.add_argument('--clang-resource-dir', type=Path, help='Path to matching Clang built-in headers')
    index.add_argument('--database', type=Path, default=DEFAULT_DB)
    explore = commands.add_parser('explore', help='Open the desktop explorer')
    explore.add_argument('--database', type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    try:
        if args.command == 'prepare':
            query = args.build_dir / QUERY
            query.parent.mkdir(parents=True, exist_ok=True)
            query.touch()
            print(f'Prepared {args.build_dir}. Configure or reconfigure CMake with '
                  'CMAKE_EXPORT_COMPILE_COMMANDS=ON.')
        elif args.command == 'index':
            builds = [load_build(args.build_dir, args.target)]
            builds.extend(load_build(Path(directory), target) for directory, target in args.dependency)
            resource = args.clang_resource_dir.resolve() if args.clang_resource_dir else None
            count, errors = index_product(args.database, args.product, args.target, builds,
                                          {path.resolve() for path in args.source_root}, resource,
                                          lambda message: print(message, flush=True))
            print(f'Indexed {count} translation unit(s) for {args.product} in {args.database}.')
            if errors:
                print(f'Index may be incomplete. See {errors} error(s) in Diagnostics.', file=sys.stderr)
                return 2
        elif args.command == 'explore':
            from explorer import launch

            launch(args.database)
    except (BuildError, OSError, sqlite3.Error, ValueError, ImportError) as error:
        print(f'Code Tracker: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
