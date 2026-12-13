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
# NM_REGEN_KINDS (default: all five) limits the golden kinds written, e.g. NM_REGEN_KINDS=tokens
# writes only the lexer goldens. NM_REGEN_PARALLEL (default 6) sets how many inputs run at once.
#
# B5oBsA has compile-time errors; since the checkpoint-era diagnostic change its compile()
# returns diagnostics rather than raising, so dump-compile.mjs also writes B5oBsA.compile.json
# (check_compile includes it); expanded/graph still fail and leave no golden
# (the gates EXCLUDE/skip it); its tokens/ast goldens are still written (it lexes + parses fine).
set -eu
cd "$(dirname "$0")/.." || exit 1                       # repo root
ROOT="${NM_REFERENCE_ROOT:-../noisemaker}"
export NM_REFERENCE_ROOT="$ROOT"
if [ ! -d "$ROOT/shaders" ]; then
  echo "NM_REFERENCE_ROOT='$ROOT' is not the reference engine (no shaders/ dir). Set it and retry." >&2
  exit 1
fi
KINDS="${NM_REGEN_KINDS:-tokens ast compile expanded graph}"
export KINDS
mkdir -p parity/out
node tools/fixture-routing.mjs compiler parity/corpus parity/out/compiler-inputs

gen_input() {
  f="$1"
  name="$(basename "$f" .dsl)"
  case " $KINDS " in
  *" tokens "*)
    # tokens + ast: every program (incl. B5oBsA) lexes + parses.
    node tools/dump-tokens.mjs "$f" > "parity/out/$name.tokens.json" 2>/dev/null || rm -f "parity/out/$name.tokens.json"
    ;;
  esac
  case " $KINDS " in
  *" ast "*)
    node tools/dump-ast.mjs "$f" > "parity/out/$name.ast.json" 2>/dev/null || rm -f "parity/out/$name.ast.json"
    ;;
  esac
  case " $KINDS " in
  *" compile "*)
    # B5oBsA's compile() returns diagnostics since the checkpoint-era diagnostic change, so
    # dump-compile.mjs writes B5oBsA.compile.json (check_compile includes it).
    node tools/dump-compile.mjs "$f" > "parity/out/$name.compile.json" 2>/dev/null || rm -f "parity/out/$name.compile.json"
    ;;
  esac
  case " $KINDS " in
  *" expanded "*)
    # expanded/graph still fail for B5oBsA -> no golden, the gates exclude it.
    node tools/dump-expanded.mjs "$f" > "parity/out/$name.expanded.json" 2>/dev/null || rm -f "parity/out/$name.expanded.json"
    ;;
  esac
  case " $KINDS " in
  *" graph "*)
    node tools/export-graph.mjs --file "$f" "parity/out/$name.graph.json" >/dev/null 2>&1 || rm -f "parity/out/$name.graph.json"
    ;;
  esac
}
export -f gen_input

inputs=(parity/out/compiler-inputs/ir/*.dsl)
printf '%s\n' "${inputs[@]}" | xargs -P "${NM_REGEN_PARALLEL:-6}" -n 1 bash -c 'gen_input "$1"' _
for f in "${inputs[@]}"; do echo "  $(basename "$f" .dsl)"; done
echo "regenerated compiler goldens ($KINDS) for ${#inputs[@]} IR inputs -> parity/out/ (B5oBsA compile golden is written since the checkpoint-era diagnostic change; B5oBsA expanded/graph intentionally absent)"
