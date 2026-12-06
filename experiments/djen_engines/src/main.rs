use std::cmp::Reverse;
use std::collections::{HashMap, HashSet};
use std::error::Error;
use std::fs::{self, File};
use std::io::{BufRead, BufReader};
use std::path::Path;
use std::time::Instant;
use tantivy::collector::TopDocs;
use tantivy::query::{Bm25StatisticsProvider, BooleanQuery, Occur, PhraseQuery, Query, TermQuery};
use tantivy::schema::*;
use tantivy::{doc, DocId, Index, Score, Searcher, SegmentReader, TantivyDocument, Term};

mod recurrence;
use recurrence::Recurrence;

type Result<T> = std::result::Result<T, Box<dyn Error>>;
const K: usize = 20;

enum Correction {
    None,
    Pair(Searcher),
    Months(Recurrence),
}

struct Selected<'a>(&'a [Searcher], Correction);

impl Bm25StatisticsProvider for Selected<'_> {
    fn total_num_docs(&self) -> tantivy::Result<u64> {
        let total: u64 = self
            .0
            .iter()
            .map(|s| s.total_num_docs())
            .sum::<tantivy::Result<_>>()?;
        let duplicate = match &self.1 {
            Correction::None => 0,
            Correction::Pair(s) => s.total_num_docs()?,
            Correction::Months(s) => s.docs,
        };
        difference(total, duplicate)
    }
    fn total_num_tokens(&self, field: Field) -> tantivy::Result<u64> {
        let total: u64 = self
            .0
            .iter()
            .map(|s| s.total_num_tokens(field))
            .sum::<tantivy::Result<_>>()?;
        let duplicate = match &self.1 {
            Correction::None => 0,
            Correction::Pair(s) => s.total_num_tokens(field)?,
            Correction::Months(s) => s.tokens,
        };
        difference(total, duplicate)
    }
    fn doc_freq(&self, term: &Term) -> tantivy::Result<u64> {
        let total: u64 = self
            .0
            .iter()
            .map(|s| s.doc_freq(term))
            .sum::<tantivy::Result<_>>()?;
        let duplicate = match &self.1 {
            Correction::None => 0,
            Correction::Pair(s) => s.doc_freq(term)?,
            Correction::Months(s) => s.doc_freq(term)?,
        };
        difference(total, duplicate)
    }
}

fn difference(total: u64, duplicates: u64) -> tantivy::Result<u64> {
    total.checked_sub(duplicates).ok_or_else(|| {
        tantivy::TantivyError::InvalidArgument(
            "duplicate statistics exceed selected index statistics".into(),
        )
    })
}

struct QueryStats {
    docs: u64,
    tokens: u64,
    frequencies: HashMap<Term, u64>,
}

impl QueryStats {
    fn new(stats: &Selected<'_>, field: Field, query: &dyn Query) -> tantivy::Result<Self> {
        let mut terms = HashSet::new();
        query.query_terms(&mut |term, _| {
            terms.insert(term.clone());
        });
        let frequencies = terms
            .into_iter()
            .map(|term| stats.doc_freq(&term).map(|df| (term, df)))
            .collect::<tantivy::Result<_>>()?;
        Ok(Self {
            docs: stats.total_num_docs()?,
            tokens: stats.total_num_tokens(field)?,
            frequencies,
        })
    }
}

impl Bm25StatisticsProvider for QueryStats {
    fn total_num_docs(&self) -> tantivy::Result<u64> {
        Ok(self.docs)
    }
    fn total_num_tokens(&self, _field: Field) -> tantivy::Result<u64> {
        Ok(self.tokens)
    }
    fn doc_freq(&self, term: &Term) -> tantivy::Result<u64> {
        self.frequencies.get(term).copied().ok_or_else(|| {
            tantivy::TantivyError::InvalidArgument(
                "query term missing from collected statistics".into(),
            )
        })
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
        let reader: Box<dyn BufRead> = if path == "-" {
            Box::new(std::io::stdin().lock())
        } else {
            Box::new(BufReader::new(File::open(path)?))
        };
        for line in reader.lines() {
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
    selection: Option<u64>,
    k: usize,
) -> Result<()> {
    let start = Instant::now();
    let mut readers = Vec::new();
    for path in paths {
        readers.push(Index::open_in_dir(path)?.reader()?.searcher());
    }
    let body = readers[0].schema().get_field("body")?;
    let overlap = match (correction, selection) {
        (Some(path), Some(mask)) => Correction::Months(Recurrence::open(Path::new(path), mask)?),
        (Some(path), None) => Correction::Pair(Index::open_in_dir(path)?.reader()?.searcher()),
        (None, _) => Correction::None,
    };
    let selected = Selected(&readers, overlap);
    println!("open\t{}", start.elapsed().as_nanos());
    let queries = fs::read_to_string(spec)?;
    for rep in 0..=if once { 0 } else { 6 } {
        for line in queries.lines() {
            let (name, expr) = line.split_once('\t').ok_or("invalid query")?;
            let start = Instant::now();
            let q = query(body, expr);
            let query_stats = QueryStats::new(&selected, body, q.as_ref())?;
            let mut hits = Vec::new();
            for reader in &readers {
                let limit = if rep == 6 {
                    reader.num_docs() as usize
                } else {
                    k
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
                    if independent { reader } else { &query_stats };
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
                hits.truncate(k);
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
        Some("search") => search(&args[1], &args[2..], false, None, false, None, K),
        Some("independent") => search(&args[1], &args[2..], true, None, false, None, K),
        Some("recurrence") => recurrence::build(Path::new(&args[1]), Path::new(&args[2])),
        Some("months") => {
            let correction = (args[2] != "-").then_some(args[2].as_str());
            search(
                &args[1],
                &args[4..],
                false,
                correction,
                false,
                Some(args[3].parse()?),
                K,
            )
        }
        Some("lookup-months") => {
            let correction = (args[2] != "-").then_some(args[2].as_str());
            search(
                &args[1],
                &args[5..],
                false,
                correction,
                true,
                Some(args[3].parse()?),
                args[4].parse()?,
            )
        }
        Some("corrected" | "lookup") => {
            let correction = (args[2] != "-").then_some(args[2].as_str());
            search(
                &args[1],
                &args[3..],
                false,
                correction,
                args[0] == "lookup",
                None,
                K,
            )
        }
        _ => Err("expected build DIR files..., or search QUERIES directories...".into()),
    }
}
