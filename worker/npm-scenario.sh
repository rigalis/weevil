#!/bin/sh
set -eu
mode=$1
package=$2
mkdir -p /work/app
cp /input/project.json /work/app/package.json
cd /work/app
export npm_config_cache=/work/npm-cache
export npm_config_offline=true
export npm_config_audit=false
export npm_config_fund=false
export npm_config_update_notifier=false
if [ "$mode" = "install" ]; then
    npm install --offline --no-audit --no-fund --package-lock=false --foreground-scripts
elif [ "$mode" = "import" ]; then
    npm install --offline --no-audit --no-fund --package-lock=false --ignore-scripts
    node --input-type=module -e 'import(process.argv[1])' "$package"
else
    exit 64
fi
