#!/bin/sh
set -eu
mode=$1
target=$2
module=$3
entry=$4
mkdir -p /work/site /work/dist
export PIP_NO_INDEX=1
export PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_CACHE_DIR=/work/pip-cache
if [ "$mode" = "build" ] || [ "$mode" = "build_import" ]; then
    python -m pip wheel --no-index --no-deps --no-build-isolation \
        --wheel-dir /work/dist "/input/$target"
    if [ "$mode" = "build_import" ]; then
        wheel=$(find /work/dist -maxdepth 1 -name '*.whl' -print -quit)
        test -n "$wheel"
        python -m pip install --no-index --no-deps --target /work/site "$wheel"
        PYTHONPATH=/work/site python -c \
            'import importlib,sys; importlib.import_module(sys.argv[1])' "$module"
    fi
elif [ "$mode" = "import" ] || [ "$mode" = "cli" ]; then
    python -m pip install --no-index --no-deps --target /work/site "/input/$target"
    if [ "$mode" = "import" ]; then
        PYTHONPATH=/work/site python -c \
            'import importlib,sys; importlib.import_module(sys.argv[1])' "$module"
    else
        PATH="/work/site/bin:$PATH" PYTHONPATH=/work/site python "/work/site/bin/$entry"
    fi
else
    exit 64
fi
