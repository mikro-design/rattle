#!/bin/bash
# Only the AnTT host and reference frontend are needed for this backend.
set -euo pipefail
cd "$(dirname "$0")"/../../../..
(cd antt && cargo build --release --locked -p antt \
    --config profile.release.lto=false --config profile.release.codegen-units=16)
antt/target/release/antt check --no-cache rattle/compiler/backend/rv32/src
