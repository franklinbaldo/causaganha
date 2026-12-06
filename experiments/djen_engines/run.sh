#!/usr/bin/env bash
set -euo pipefail
repo=$(pwd)
exp="$repo/experiments/djen_engines"
work=$(realpath -m "${1:?supply an empty work directory}")
mkdir -p "$work"/{jars,results,packages}
export PYTHONPATH="$repo/src"
py=(uv run --no-project --python 3.12 --with duckdb==1.5.5 python)
export CARGO_TARGET_DIR="$work/target"
if [[ -n "${JAVA_HOME_21_X64:-}" ]]; then export PATH="$JAVA_HOME_21_X64/bin:$PATH"; fi
(java -version; rustc -V; cargo -V; uname -a; lscpu; df -h "$work") > "$work/results/env.txt" 2>&1

# Prepare data while the pinned engines compile. Wait for both before measuring.
(
  for jar in lucene-core lucene-analysis-common; do
    curl -fsSL --retry 3 "https://repo.maven.apache.org/maven2/org/apache/lucene/$jar/10.3.1/$jar-10.3.1.jar" -o "$work/jars/$jar.jar"
  done
  (cd "$work/jars" && sha512sum -c "$exp/jars.sha512")
  javac -cp "$work/jars/*" -d "$work/jars" "$exp/LuceneBench.java"
  cargo build --locked --release --manifest-path "$exp/Cargo.toml"
) &
compiler=$!
"${py[@]}" "$exp/prepare.py" "$work"
wait "$compiler"

for engine in lucene tantivy; do
  if [[ $engine == lucene ]]; then cmd=(java -Xmx2g -cp "$work/jars:$work/jars/*" LuceneBench)
  else cmd=("$work/target/release/djen-tantivy-bench"); fi
  for layout in 2026-10 2026-11 mono unique overlap; do
    inputs=("$work/$layout.tsv")
    if [[ $layout == mono ]]; then inputs=("$work/2026-10.tsv" "$work/2026-11.tsv"); fi
    dir="$work/$engine/$layout"
    mkdir -p "$dir"
    /usr/bin/time -f '%e' -o "$work/results/$engine-$layout.build" "${cmd[@]}" build "$dir" "${inputs[@]}"
  done
  for layout in mono pair unique; do
    dirs=("$work/$engine/$layout")
    if [[ $layout == pair ]]; then dirs=("$work/$engine/2026-10" "$work/$engine/2026-11"); fi
    "${cmd[@]}" search "$exp/queries.tsv" "${dirs[@]}" > "$work/results/$engine-$layout.tsv"
  done
  "${cmd[@]}" corrected "$exp/queries.tsv" "$work/$engine/overlap" "$work/$engine/2026-10" "$work/$engine/2026-11" > "$work/results/$engine-corrected.tsv"
  if [[ $engine == tantivy ]]; then
    "${cmd[@]}" independent "$exp/queries.tsv" "$work/$engine/2026-10" "$work/$engine/2026-11" > "$work/results/tantivy-independent.tsv"
  fi
done
"${py[@]}" "$exp/verify.py" "$work"

