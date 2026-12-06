use std::cmp::Reverse;
use std::collections::HashSet;
use std::error::Error;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::time::Instant;
use tantivy::collector::TopDocs;
use tantivy::query::{Bm25StatisticsProvider, BooleanQuery, Occur, PhraseQuery, Query, TermQuery};
use tantivy::schema::*;
use tantivy::{doc, DocId, Index, Score, Searcher, SegmentReader, TantivyDocument, Term};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
const K: usize = 20;

struct Selected<'a>(&'a [Searcher], Option<Searcher>);

impl Bm25StatisticsProvider for Selected<'_> {
    fn total_num_docs(&self) -> tantivy::Result<u64> {
        let total: u64 = self
            .0
            .iter()
            .map(|s| s.total_num_docs())
            .sum::<tantivy::Result<_>>()?;
        Ok(total
            - self
                .1
                .as_ref()
                .map(|s| s.total_num_docs())
                .transpose()?
                .unwrap_or(0))
    }
    fn total_num_tokens(&self, field: Field) -> tantivy::Result<u64> {
        let total: u64 = self
            .0
            .iter()
            .map(|s| s.total_num_tokens(field))
            .sum::<tantivy::Result<_>>()?;
        Ok(total
            - self
                .1
                .as_ref()
                .map(|s| s.total_num_tokens(field))
                .transpose()?
                .unwrap_or(0))
    }
    fn doc_freq(&self, term: &Term) -> tantivy::Result<u64> {
        let total: u64 = self
            .0
            .iter()
            .map(|s| s.doc_freq(term))
            .sum::<tantivy::Result<_>>()?;
        Ok(total
            - self
                .1
                .as_ref()
                .map(|s| s.doc_freq(term))
                .transpose()?
                .unwrap_or(0))
    }
}

fn build(out: &str, inputs: &[String]) -> Result<()> {
    fs::create_dir_all(out)?;
    let mut builder = Schema::builder();
    let gid = builder.add_u64_field("gid", FAST);
    let options = TextFieldIndexing::default()
        .set_tokenizer("whitespace")
        .set_index_option(IndexRecordOption::WithFreqsAndPositions);
    let body = builder.add_text_field("body", TextOptions::default().set_indexing_options(options));
    let index = Index::create_in_dir(out, builder.build())?;
    let mut writer = index.writer_with_num_threads::<TantivyDocument>(1, 100_000_000)?;
    writer.set_merge_policy(Box::new(tantivy::merge_policy::NoMergePolicy));
    for path in inputs {
        for line in BufReader::new(File::open(path)?).lines() {
            let line = line?;
            let (id, text) = line.split_once('\t').ok_or("invalid corpus row")?;
            writer.add_document(doc!(gid => id.parse::<u64>()?, body => text))?;
        }
    }
    writer.commit()?;
    let segments = index.searchable_segment_ids()?;
    if segments.len() > 1 {
        writer.merge(&segments).wait()?;
    }
    writer.wait_merging_threads()?;
    Ok(())
}

fn query(body: Field, expr: &str) -> Box<dyn Query> {
    let clauses = expr
        .split('|')
        .map(|clause| {
            let terms: Vec<_> = clause
                .split_whitespace()
                .map(|term| Term::from_field_text(body, term))
                .collect();
            let part: Box<dyn Query> = if terms.len() == 1 {
                Box::new(TermQuery::new(
                    terms[0].clone(),
                    IndexRecordOption::WithFreqs,
                ))
            } else {
                Box::new(PhraseQuery::new(terms))
            };
            (Occur::Must, part)
        })
        .collect();
    Box::new(BooleanQuery::new(clauses))
}

fn search(
    spec: &str,
    paths: &[String],
    independent: bool,
    correction: Option<&str>,
    once: bool,
) -> Result<()> {
    let start = Instant::now();
    let mut readers = Vec::new();
    for path in paths {
        readers.push(Index::open_in_dir(path)?.reader()?.searcher());
    }
    let body = readers[0].schema().get_field("body")?;
    let overlap = match correction {
        Some(path) => Some(Index::open_in_dir(path)?.reader()?.searcher()),
        None => None,
    };
    let selected = Selected(&readers, overlap);
    println!("open\t{}", start.elapsed().as_nanos());
    let queries = fs::read_to_string(spec)?;
    for rep in 0..=if once { 0 } else { 6 } {
        for line in queries.lines() {
            let (name, expr) = line.split_once('\t').ok_or("invalid query")?;
            let start = Instant::now();
            let q = query(body, expr);
            let mut hits = Vec::new();
            for reader in &readers {
                let limit = if rep == 6 {
                    reader.num_docs() as usize
                } else {
                    2 * K
                };
                let collector =
                    TopDocs::with_limit(limit).tweak_score(|segment: &SegmentReader| {
                        let ids = segment
                            .fast_fields()
                            .u64("gid")
                            .unwrap()
                            .first_or_default_col(0);
                        move |doc: DocId, score: Score| (score, Reverse(ids.get_val(doc)))
                    });
                let stats: &dyn Bm25StatisticsProvider =
                    if independent { reader } else { &selected };
                let part = reader.search_with_statistics_provider(q.as_ref(), &collector, stats)?;
                hits.extend(
                    part.into_iter()
                        .map(|((score, Reverse(gid)), _)| (score, gid)),
                );
            }
            hits.sort_unstable_by(|a, b| b.0.total_cmp(&a.0).then(a.1.cmp(&b.1)));
            let mut seen = HashSet::new();
            hits.retain(|(_, gid)| seen.insert(*gid));
            if rep != 6 {
                hits.truncate(K);
            }
            let elapsed = start.elapsed().as_nanos();
            let data = hits
                .iter()
                .map(|(score, gid)| format!("{gid}:{}", score.to_bits()))
                .collect::<Vec<_>>()
                .join(",");
            println!("{rep}\t{name}\t{elapsed}\t{data}");
        }
    }
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("build") => build(&args[1], &args[2..]),
        Some("search") => search(&args[1], &args[2..], false, None, false),
        Some("independent") => search(&args[1], &args[2..], true, None, false),
        Some("corrected" | "lookup") => {
            let correction = (args[2] != "-").then_some(args[2].as_str());
            search(&args[1], &args[3..], false, correction, args[0] == "lookup")
        }
        _ => Err("expected build DIR files..., or search QUERIES directories...".into()),
    }
}
