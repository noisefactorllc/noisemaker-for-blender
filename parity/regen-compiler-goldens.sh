#!/usr/bin/env bash
# Regenerate the compiler-parity goldens that the in-Blender DSL compiler is checked against:
#   parity/out/<name>.{tokens,ast,compile,expanded,graph}.json
# for every parity/corpus/*.dsl, produced by the REFERENCE JS compiler (tools/dump-*.mjs +
# export-graph.mjs). parity/out/ is git-ignored, so on a fresh clone you MUST run this once before
# the compiler gates (parity/compiler/check_{lex,parse,compile,expanded,graph}.py) — otherwise they
# find no goldens and pass vacuously.
#
#   NM_REFERENCE_ROOT=../noisemaker bash parity/regen-compiler-goldens.sh
#
# B5oBsA has compile-time errors; since the checkpoint-era diagnostic change its compile()
# returns diagnostics rather than raising, so dump-compile.mjs also writes B5oBsA.compile.json
# (check_compile includes it); expanded/graph still fail and leave no golden
# (the gates EXCLUDE/skip it); its tokens/ast goldens are still written (it lexes + parses fine).
set -u
cd "$(dirname "$0")/.." || exit 1                       # repo root
ROOT="${NM_REFERENCE_ROOT:-../noisemaker}"
export NM_REFERENCE_ROOT="$ROOT"
# Optional stage arguments (tokens ast compile expanded graph): when given,
# regenerate only those stages' goldens — a shard runs only the gates it owns.
# With no arguments every stage regenerates exactly as before.
STAGES=("$@")
want_stage() {
  local s
  if (( ${#STAGES[@]} == 0 )); then return 0; fi
  for s in "${STAGES[@]}"; do
    [[ "$s" == "$1" ]] && return 0
  done
  return 1
}
if [ ! -d "$ROOT/shaders" ]; then
  echo "NM_REFERENCE_ROOT='$ROOT' is not the reference engine (no shaders/ dir). Set it and retry." >&2
  exit 1
fi
mkdir -p parity/out
n=0
for f in parity/corpus/*.dsl; do
  name="$(basename "$f" .dsl)"; n=$((n + 1))
  # tokens + ast: every program (incl. B5oBsA) lexes + parses.
  if want_stage tokens; then
    node tools/dump-tokens.mjs "$f"   > "parity/out/$name.tokens.json"   2>/dev/null || rm -f "parity/out/$name.tokens.json"
  fi
  if want_stage ast; then
    node tools/dump-ast.mjs    "$f"   > "parity/out/$name.ast.json"      2>/dev/null || rm -f "parity/out/$name.ast.json"
  fi
  # compile/expanded/graph: B5oBsA's compile() returns diagnostics since the checkpoint-era
  # diagnostic change, so dump-compile.mjs writes B5oBsA.compile.json (check_compile includes
  # it); expanded/graph still fail -> no golden, gates exclude it.
  if want_stage compile; then
    node tools/dump-compile.mjs  "$f" > "parity/out/$name.compile.json"  2>/dev/null || rm -f "parity/out/$name.compile.json"
  fi
  if want_stage expanded; then
    node tools/dump-expanded.mjs "$f" > "parity/out/$name.expanded.json" 2>/dev/null || rm -f "parity/out/$name.expanded.json"
  fi
  if want_stage graph; then
    node tools/export-graph.mjs --file "$f" "parity/out/$name.graph.json" >/dev/null 2>&1 || rm -f "parity/out/$name.graph.json"
  fi
  echo "  $name"
done
echo "regenerated compiler goldens for $n corpus programs -> parity/out/ (B5oBsA compile golden is written since the checkpoint-era diagnostic change; B5oBsA expanded/graph intentionally absent)"
