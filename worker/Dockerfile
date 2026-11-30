# The base reference is immutable; every run records the built image ID too.
FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb

RUN apt-get update \
    && apt-get install -y --no-install-recommends strace \
    && rm -rf /var/lib/apt/lists/*

COPY --chmod=755 trace-entry.sh /usr/local/bin/weevil-trace-entry
COPY --chmod=755 npm-scenario.sh /usr/local/bin/weevil-npm-scenario
COPY sink.js /usr/local/lib/weevil-sink.js

WORKDIR /work
USER 65534:65534
