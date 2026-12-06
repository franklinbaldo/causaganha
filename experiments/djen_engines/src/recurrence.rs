use std::fs::File;
use std::io::{BufRead, BufReader};
use std::path::Path;
use std::sync::Arc;
use tantivy::index::InvertedIndexReader;
use tantivy::schema::*;
use tantivy::{doc, DocSet, Index, IndexWriter, TantivyDocument, Term, TERMINATED};

use crate::Result;

pub fn build(path: &Path, source: &Path) -> Result<()> {
    std::fs::create_dir_all(path)?;
    let mut schema = Schema::builder();
    // Keep the body field number aligned with the monthly indexes.
    schema.add_u64_field("gid", FAST);
    let body = schema.add_text_field(
        "body",
        TextOptions::default().set_indexing_options(
            TextFieldIndexing::default()
                .set_tokenizer("whitespace")
                .set_index_option(IndexRecordOption::Basic),
        ),
    );
    let mask = schema.add_u64_field("mask", FAST);
    let length = schema.add_u64_field("length", FAST);
    let index = Index::create_in_dir(path, schema.build())?;
    let mut writer: IndexWriter<TantivyDocument> = index.writer_with_num_threads(1, 100_000_000)?;
    for line in BufReader::new(File::open(source)?).lines() {
        let line = line?;
        let (membership, tokens) = line.split_once('\t').ok_or("invalid recurrence row")?;
        writer.add_document(doc!(mask => membership.parse::<u64>()?,
            length => tokens.split_whitespace().count() as u64, body => tokens))?;
    }
    writer.commit()?;
    writer.wait_merging_threads()?;
    Ok(())
}

type WeightedSegment = (Arc<InvertedIndexReader>, Vec<u8>);

pub struct Recurrence {
    pub docs: u64,
    pub tokens: u64,
    inverted: Vec<WeightedSegment>,
}

fn copies(membership: u64, selection: u64) -> u8 {
    (membership & selection).count_ones().saturating_sub(1) as u8
}

impl Recurrence {
    pub fn open(path: &Path, selection: u64) -> Result<Self> {
        let index = Index::open_in_dir(path)?;
        let searcher = index.reader()?.searcher();
        let body = index.schema().get_field("body")?;
        let mut out = Self {
            docs: 0,
            tokens: 0,
            inverted: Vec::new(),
        };
        for segment in searcher.segment_readers() {
            let masks = segment.fast_fields().u64("mask")?.first_or_default_col(0);
            let lengths = segment.fast_fields().u64("length")?.first_or_default_col(0);
            let weights = (0..segment.max_doc())
                .map(|id| {
                    let weight = copies(masks.get_val(id), selection);
                    out.docs += u64::from(weight);
                    out.tokens += u64::from(weight) * lengths.get_val(id);
                    weight
                })
                .collect();
            out.inverted.push((segment.inverted_index(body)?, weights));
        }
        Ok(out)
    }

    pub fn doc_freq(&self, term: &Term) -> tantivy::Result<u64> {
        let mut result = 0;
        for (inverted, weights) in &self.inverted {
            if let Some(mut postings) = inverted.read_postings(term, IndexRecordOption::Basic)? {
                while postings.doc() != TERMINATED {
                    result += u64::from(weights[postings.doc() as usize]);
                    postings.advance();
                }
            }
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::copies;

    #[test]
    fn subtracts_each_extra_copy_only_for_selected_months() {
        assert_eq!(copies(0b1011, 0b1111), 2);
        assert_eq!(copies(0b1011, 0b1010), 1);
        assert_eq!(copies(0b1011, 0b1100), 0);
        assert_eq!(copies(0b1011, 0), 0);
    }
}
