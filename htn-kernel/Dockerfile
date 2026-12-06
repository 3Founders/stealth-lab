# The Open Polsia Cloud Canvas server — one binary, the same kernel the browser builds to
# wasm32 and the desktop app links natively.
#
# Build context is the REPO ROOT, because the workspace's path dependencies all live under
# htn-kernel/ and Cargo needs the whole workspace to resolve them:
#
#   railway up --service polsia-kernel            # from the repo root
#   RAILWAY_DOCKERFILE_PATH=htn-kernel/Dockerfile
#
# or locally:  docker build -f htn-kernel/Dockerfile -t polsia-kernel .
#
# The runtime image needs no compiler, no OpenSSL and no libsqlite3: sqlx links SQLite statically
# and reqwest uses rustls. It needs CA roots, because a step may call an HTTPS endpoint — without
# them every outbound TLS call fails with an error that reads like a bad certificate.

FROM rust:1.97-bookworm AS build

WORKDIR /src/htn-kernel

# `htn-runtime-native`'s build script compiles the two capability-zero verifiers
# (verifiers/pii-tokenizer, verifiers/tds-gst-math-lint) for wasm32 and copies the bytes into
# OUT_DIR, because the integration tests need real modules rather than mocks. The host target alone
# is not enough: without this, the build dies with "can't find crate for `core`" while compiling the
# verifier's dependency tree.
RUN rustup target add wasm32-unknown-unknown

# The whole workspace, then one package. `-p htn-server` keeps `htn-tauri` out of the build: it is
# behind `--features desktop` and would drag in a GUI toolchain this image has no use for.
# `--locked` fails the build rather than silently resolving a different dependency graph than the
# one the tests ran against.
COPY htn-kernel/ ./
RUN cargo build --release --locked -p htn-server

FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=build /src/htn-kernel/target/release/htn-server /usr/local/bin/htn-server

# The room store is a SQLite file, and it is the state: a restart resumes from the last persisted
# workspace.html. A host that wants a room to survive the container being replaced has to attach a
# Railway volume at /data. Without one the server still works, and every room is gone on redeploy —
# which is the right default for a test host and the wrong one for anything a buyer paid for.
#
# There is deliberately no `VOLUME ["/data"]` here: Railway's builder refuses it ("docker VOLUME is
# not supported, use Railway Volumes"), and the mount is the platform's job, not the image's.
#
# One replica only. Two processes on one SQLite file is a locking problem, and the worker pool is
# in-process: a second replica would not add capacity, it would add contention.
ENV HTN_DATABASE=/data/htn.sqlite
RUN mkdir -p /data

EXPOSE 8080
ENV PORT=8080

ENTRYPOINT ["/usr/local/bin/htn-server"]
