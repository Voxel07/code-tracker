# Code Tracker

Code Tracker is a local desktop explorer for C++ products built with CMake and Conan. Pick a product, search for a symbol or file, and follow calls, references, includes, and declarations. Select a relationship label to jump to its source locations. The **Compile command** button shows the target and flags behind a selected location.

## Setup

Use Python 3.10 or newer with Tk support (`python3 -m tkinter` checks this), a C++ compiler, CMake with Ninja or Unix Makefiles, and Conan 2. The Python dependency supplies libclang 18 to the indexer. If Clang reports missing built-in headers, install the matching Clang resource files and pass their resource directory with `--clang-resource-dir`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

## Index a product

1. Run `python code_tracker.py prepare /path/to/product-build` before configuring. An existing build only needs to be reconfigured.
2. Run your normal `conan install` and CMake configure commands for that product. Keep its usual Conan profiles, options, lockfile, toolchain, and environment. Enable `CMAKE_EXPORT_COMPILE_COMMANDS=ON`. Build the product if it needs generated headers or sources.
3. Run the following commands from the Code Tracker directory. Use the product's executable or library target as `--target`.

```sh
python code_tracker.py index --product ProductA --build-dir /path/to/product-build --target app
python code_tracker.py explore
```

Repeat with another name and the matching build directory and target for each product, including any Debug or Release variants you want to browse independently. If a single configure builds multiple products with distinct targets, use the same build directory and select a different root target for each index. If the products compile the same library with different flags in separate configurations, give each configuration its own CMake build directory. A compile definition on the app target alone only changes the app's compilation. To change a library's implementation, the definition must reach the library's own compile command.

Rerun `index` with the same product name after changes. It replaces that product's index in one SQLite transaction. Reopen the explorer after indexing to reload the product list. The index includes source snapshots and compiler arguments and lives at `.code-tracker/index.sqlite` by default. Both commands accept `--database` to choose a location.

### Libraries built separately through Conan

Headers reached through the product's compile commands can appear in the graph, including Conan package include directories. Use `--source-root /path/to/headers` to include an additional system-header directory. To navigate to a separately built Conan library's implementation, attach its CMake build with `--dependency /path/to/package-build library_target`. Prepare and configure that build with compilation database export too. Repeat `--dependency` for additional builds or explicit product roots.

Use the build directory for the exact dependency variant selected by Conan, including its recipe and source revision, host profile, options, and generated files. Code Tracker takes that mapping from the command line. When only a package binary and headers are available, navigation ends at the visible header declarations or inline definitions.

## Try the two-product demo

With Conan 2 and a default profile for your local compiler (`conan profile detect` if needed), run from this directory.

```sh
for product in road trail; do
  build_dir="$(pwd)/build/demo-$product"
  python code_tracker.py prepare "$build_dir"
  conan install demo -of "$build_dir" -s:h build_type=Release \
    -o "&:product=$product" -c 'tools.cmake.cmaketoolchain:generator=Unix Makefiles'
  cmake -S demo -B "$build_dir" -G 'Unix Makefiles' \
    -DCMAKE_TOOLCHAIN_FILE="$build_dir/conan_toolchain.cmake" \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
  cmake --build "$build_dir" --target device
  python code_tracker.py index --product "$product" --build-dir "$build_dir" --target device
done
python code_tracker.py explore
```

Open `main()` and follow the `Calls` edge to `read_route()`. In `road` it leads to `read_street_map()`. In `trail` it leads to `read_contour_map()`. Both compile the same `core.cpp` with different flags.

## How product scope works

- The CMake File API identifies the selected target, linked targets, and their source files. The compile database gives the working directory, defines, include order, and other compiler arguments for each translation unit. Code Tracker uses both the source and object output to match commands, since targets can compile the same file under different flags. [CMake File API](https://cmake.org/cmake/help/latest/manual/cmake-file-api.7.html), [Compilation database format](https://clang.llvm.org/docs/JSONCompilationDatabase.html)
- Conan configures the build through the CMake toolchain and package dependencies. Clang parses the resulting translation units with their own arguments. Active preprocessor branches naturally differ by command and product. Each stored relationship keeps the translation unit that produced it. [Conan CMakeToolchain](https://docs.conan.io/2/reference/tools/cmake/cmaketoolchain.html), [Clang source traversal](https://clang.llvm.org/docs/LibClang.html)
- The graph covers source from translation units in the selected target closure. It can include functions from static libraries that are later omitted by the linker. Calls show Clang's static resolution. Exact emitted code or runtime dispatch would require linker or runtime data.

The first version targets single-configuration Linux builds with Clang-compatible arguments. Unity builds and compiler-specific precompiled headers or modules can require a separate CMake profile for indexing. Older CMake versions expose fewer link relationships, so dependencies hidden behind custom linker flags may need an explicit `--dependency`. Parsing problems are shown in **Diagnostics** and an index with errors exits with code `2`.
