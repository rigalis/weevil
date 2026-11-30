#!/bin/sh
set -u
umask 077
ulimit -f 65536

# The tracer and sink retain root ownership. The package runs as nobody with no caps.
printf '//registry.npmjs.org/:_authToken=%s\n' "$WEEVIL_DECOY_TOKEN" > /work/.npmrc
chmod 0644 /work/.npmrc
printf '[pypi]\nusername = decoy\npassword = %s\n' "$WEEVIL_DECOY_TOKEN" > /work/.pypirc
chmod 0644 /work/.pypirc
unset WEEVIL_DECOY_TOKEN
if command -v node >/dev/null 2>&1; then
    node /usr/local/lib/weevil-sink.js /output/sink.jsonl /output/sink.ready &
else
    python3 /usr/local/lib/weevil-sink.py /output/sink.jsonl /output/sink.ready &
fi
sink_pid=$!
ready=0
for _ in 1 2 3 4 5 6 7 8 9 10; do
    if [ -f /output/sink.ready ]; then ready=1; break; fi
    sleep 0.1
done
if [ "$ready" -ne 1 ]; then
    kill "$sink_pid" 2>/dev/null || true
    exit 125
fi
strace -f -qq -ttt -s 256 -e trace=process,file,network \
    -o /output/trace.log -- \
    setpriv --reuid=65534 --regid=65534 --clear-groups \
    --bounding-set=-all --inh-caps=-all --ambient-caps=-all -- "$@"
status=$?
kill "$sink_pid" 2>/dev/null || true
wait "$sink_pid" 2>/dev/null || true
chmod 0644 /output/trace.log /output/sink.jsonl 2>/dev/null || true
exit "$status"
