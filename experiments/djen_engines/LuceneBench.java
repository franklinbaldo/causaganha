import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.stream.Collectors;
import org.apache.lucene.analysis.Analyzer;
import org.apache.lucene.analysis.core.WhitespaceTokenizer;
import org.apache.lucene.document.*;
import org.apache.lucene.index.*;
import org.apache.lucene.search.*;
import org.apache.lucene.store.*;

public class LuceneBench {
    static final Sort ORDER = new Sort(SortField.FIELD_SCORE, new SortField("gid", SortField.Type.LONG));
    static final int K = 20;
    record Hit(long gid, float score) {}

    static void build(String output, String[] inputs) throws Exception {
        try (var directory = FSDirectory.open(Path.of(output));
             var analyzer = new Analyzer() {
                 protected TokenStreamComponents createComponents(String field) {
                     return new TokenStreamComponents(new WhitespaceTokenizer(32766));
                 }
             };
             var writer = new IndexWriter(directory, new IndexWriterConfig(analyzer)
                     .setOpenMode(IndexWriterConfig.OpenMode.CREATE))) {
            for (var input : inputs) {
                try (var rows = Files.newBufferedReader(Path.of(input))) {
                    for (String line; (line = rows.readLine()) != null;) {
                        int sep = line.indexOf('\t');
                        var doc = new Document();
                        doc.add(new NumericDocValuesField("gid", Long.parseLong(line.substring(0, sep))));
                        doc.add(new TextField("body", line.substring(sep + 1), Field.Store.NO));
                        writer.addDocument(doc);
                    }
                }
            }
            writer.forceMerge(1);
        }
    }

    static Query query(String expr) {
        var combined = new BooleanQuery.Builder();
        for (var clause : expr.split("\\|")) {
            var terms = clause.split(" ");
            Query part = terms.length == 1 ? new TermQuery(new Term("body", terms[0]))
                                           : new PhraseQuery("body", terms);
            combined.add(part, BooleanClause.Occur.MUST);
        }
        return combined.build();
    }

    static IndexSearcher searcher(IndexReader reader, IndexReader overlap) {
        if (overlap == null) return new IndexSearcher(reader);
        return new IndexSearcher(reader) {
            @Override
            public TermStatistics termStatistics(Term term, int df, long tf) throws IOException {
                return new TermStatistics(term.bytes(), df - overlap.docFreq(term),
                        tf - overlap.totalTermFreq(term));
            }
            @Override
            public CollectionStatistics collectionStatistics(String field) throws IOException {
                var s = super.collectionStatistics(field);
                if (s == null || !field.equals("body")) return s;
                return new CollectionStatistics(field, s.maxDoc() - overlap.maxDoc(),
                        s.docCount() - overlap.getDocCount(field),
                        s.sumTotalTermFreq() - overlap.getSumTotalTermFreq(field),
                        s.sumDocFreq() - overlap.getSumDocFreq(field));
            }
        };
    }

    static void search(String queries, String[] dirs, String correction, boolean once) throws Exception {
        long start = System.nanoTime();
        var directories = new ArrayList<Directory>();
        var readers = new ArrayList<IndexReader>();
        try {
            for (var path : dirs) {
                var dir = FSDirectory.open(Path.of(path));
                directories.add(dir);
                readers.add(DirectoryReader.open(dir));
            }
            try (var reader = new MultiReader(readers.toArray(IndexReader[]::new), false);
                 var extra = correction == null ? null : FSDirectory.open(Path.of(correction));
                 var overlap = extra == null ? null : DirectoryReader.open(extra)) {
                var searcher = searcher(reader, overlap);
                System.out.println("open\t" + (System.nanoTime() - start));
                for (int rep = 0; rep <= (once ? 0 : 6); rep++) {
                    for (var spec : Files.readAllLines(Path.of(queries))) {
                        var pair = spec.split("\t");
                        start = System.nanoTime();
                        // At most two physical records per group in this experiment.
                        int limit = rep == 6 ? reader.maxDoc() : K * 2;
                        var top = searcher.search(query(pair[1]), limit, ORDER);
                        var hits = new ArrayList<Hit>();
                        var seen = new HashSet<Long>();
                        for (var doc : top.scoreDocs) {
                            var fields = ((FieldDoc)doc).fields;
                            long gid = (Long)fields[1];
                            if (seen.add(gid)) hits.add(new Hit(gid, (Float)fields[0]));
                            if (rep != 6 && hits.size() == K) break;
                        }
                        long elapsed = System.nanoTime() - start;
                        var data = hits.stream().map(h -> h.gid + ":" + Float.floatToRawIntBits(h.score))
                            .collect(Collectors.joining(","));
                        System.out.println(rep + "\t" + pair[0] + "\t" + elapsed + "\t" + data);
                    }
                }
            }
        } finally {
            for (var reader : readers) reader.close();
            for (var dir : directories) dir.close();
        }
    }

    public static void main(String[] args) throws Exception {
        var paths = Arrays.copyOfRange(args, 2, args.length);
        switch (args[0]) {
            case "build" -> build(args[1], paths);
            case "search" -> search(args[1], paths, null, false);
            case "corrected", "lookup" -> search(args[1], Arrays.copyOfRange(paths, 1, paths.length),
                    paths[0].equals("-") ? null : paths[0], args[0].equals("lookup"));
            default -> throw new IllegalArgumentException(args[0]);
        }
    }
}

