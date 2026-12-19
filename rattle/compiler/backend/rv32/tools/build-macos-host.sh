#!/bin/bash
# Cross-build the two AnTT command-line hosts on a Linux build machine.
set -euo pipefail
cd "$(dirname "$0")"/../../../../..
root=$PWD
host="$root/rattle/build/rv32/pack/host"
mkdir -p "$host/src"
cat > "$host/src/main.rs" <<'RS'
// Use the platform allocator for the portable macOS AnTT host.
fn main() -> std::process::ExitCode {
    antt_cli::run(None)
}
RS
cat > "$host/Cargo.toml" <<EOF
[package]
name = "antt"
version = "0.0.0"
edition = "2024"
publish = false
[dependencies]
antt-cli = { path = "$root/antt/crates/antt-cli" }
EOF
cp antt/Cargo.lock "$host/Cargo.lock"
cd antt
export MACOSX_DEPLOYMENT_TARGET=12.0 CARGO_TARGET_DIR="$root/antt/target"
cargo zigbuild --release --offline --target aarch64-apple-darwin \
    --target x86_64-apple-darwin --manifest-path "$host/Cargo.toml" \
    --config profile.release.lto=false --config profile.release.codegen-units=16
