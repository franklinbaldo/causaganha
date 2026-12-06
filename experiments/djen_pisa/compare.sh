#!/usr/bin/env bash
set -euo pipefail

cat > queries.txt <<'QUERIES'
q1:prescricao intercorrente execucao fiscal
q2:prescricao intercorrente
q3:penhora sisbajud
q4:extincao cumprimento sentenca
q5:honorarios sucumbenciais
q6:alienacao fiduciaria
q7:antecedentes criminais
q8:guarda alimentos
q9:desapropriacao utilidade publica
q10:art 487 cpc
QUERIES

parse_collection -f jsonl --tokenizer whitespace -j 2 -o ./fwd < corpus.jsonl
[[ -f fwd.doclex ]] || lexicon build ./fwd.documents ./fwd.doclex
[[ -f fwd.termlex ]] || lexicon build ./fwd.terms ./fwd.termlex
invert -i ./fwd -o ./chronological -j 2
reorder-docids --bp -c ./chronological -o ./bp --documents ./fwd.doclex --reordered-documents ./bp.doclex

for layout in chronological bp; do
  doclex=fwd.doclex
  if [[ "$layout" == bp ]]; then
    doclex=bp.doclex
  fi
  compress_inverted_index --check -c "./$layout" -o "./$layout.index" -e block_simdbp
  create_wand_data -c "./$layout" -o "./$layout.wand" -b 64 -s bm25 --bm25-k1 1.2 --bm25-b 0.75
  args=(-e block_simdbp -i "$layout.index" -w "$layout.wand" --terms fwd.termlex
        --tokenizer whitespace -q queries.txt -k 20 -a ranked_and -s bm25 --bm25-k1 1.2 --bm25-b 0.75)
  evaluate_queries "${args[@]}" --documents "$doclex" > "$layout.trec"
  queries "${args[@]}" --runs 25 > "$layout.timing"
  stat --format='%n %s' "$layout.index" "$layout.wand" "$doclex" fwd.termlex "$layout.docs" "$layout.freqs" | tee "$layout.sizes"
done
