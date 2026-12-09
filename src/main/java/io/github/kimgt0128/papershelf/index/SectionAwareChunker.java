package io.github.kimgt0128.papershelf.index;

import ai.djl.huggingface.tokenizers.HuggingFaceTokenizer;
import io.github.kimgt0128.papershelf.logging.LogStage;
import java.util.ArrayList;
import java.util.List;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class SectionAwareChunker {
    public enum Strategy { AUTO, BISECT, WINDOW }
    public record Chunk(int paragraphId, int startOffset, String text, int tokenCount) {}
    private final HuggingFaceTokenizer tokenizer;
    private final int maxTokens;
    private final int overlap;
    private final Strategy strategy;
    private final int specialTokens;

    public SectionAwareChunker(HuggingFaceTokenizer tokenizer) {
        this(tokenizer, 256, 0, Strategy.AUTO);
    }

    @Autowired
    public SectionAwareChunker(HuggingFaceTokenizer tokenizer,
            @Value("${papershelf.chunk.max-tokens:256}") int maxTokens,
            @Value("${papershelf.chunk.overlap-tokens:0}") int overlap,
            @Value("${papershelf.chunk.strategy:AUTO}") Strategy strategy) {
        if (maxTokens < 16 || maxTokens > 256 || overlap < 0 || overlap >= maxTokens - 2)
            throw new IllegalArgumentException("Require 16..256 model tokens and 0 <= overlap < maxTokens - 2");
        if (strategy == Strategy.BISECT && overlap != 0)
            throw new IllegalArgumentException("BISECT requires zero overlap");
        this.tokenizer = tokenizer;
        this.maxTokens = maxTokens;
        this.overlap = overlap;
        this.strategy = strategy == Strategy.AUTO ? (overlap == 0 ? Strategy.BISECT : Strategy.WINDOW) : strategy;
        this.specialTokens = tokenizer.encode("", true, false).getIds().length
                - tokenizer.encode("", false, false).getIds().length;
    }

    String profile() { return strategy + "/" + maxTokens + "/" + overlap; }

    @LogStage("chunk")
    public List<Chunk> split(List<PaperParagraph> paragraphs) {
        var chunks = new ArrayList<Chunk>();
        for (var paragraph : paragraphs) {
            if (strategy == Strategy.WINDOW) window(paragraph, chunks);
            else split(paragraph.paragraphId(), 0, paragraph.text(), chunks);
        }
        return List.copyOf(chunks);
    }

    private void split(int id, int offset, String text, List<Chunk> chunks) {
        if (text.isBlank()) return;
        int tokenCount = tokenizer.encode(text, true, false).getIds().length;
        if (tokenCount <= maxTokens) {
            chunks.add(new Chunk(id, offset, text, tokenCount));
            return;
        }
        int middle = text.length() / 2;
        int boundary = middle;
        while (boundary < text.length() && !Character.isWhitespace(text.charAt(boundary))) boundary++;
        if (boundary == text.length()) {
            boundary = middle;
            if (Character.isLowSurrogate(text.charAt(boundary))) boundary++;
        }
        split(id, offset, text.substring(0, boundary), chunks);
        split(id, offset + boundary, text.substring(boundary), chunks);
    }

    private void window(PaperParagraph paragraph, List<Chunk> chunks) {
        String text = paragraph.text();
        if (text.isBlank()) return;
        var spans = tokenizer.encode(text, false, false).getCharTokenSpans();
        if (spans.length <= maxTokens - 2) {
            chunks.add(new Chunk(paragraph.paragraphId(), 0, text, spans.length + specialTokens));
            return;
        }
        // DJL offsets are Unicode code points; source IDs use Java UTF-16 offsets.
        int[] offsets = new int[spans.length + 1];
        int previous = 0;
        int utf16 = 0;
        for (int i = 0; i < spans.length; i++) {
            int point = spans[i].getStart();
            utf16 = text.offsetByCodePoints(utf16, point - previous);
            offsets[i] = utf16;
            previous = point;
        }
        offsets[0] = 0;
        offsets[spans.length] = text.length();
        int start = 0;
        while (start < spans.length) {
            int end = Math.min(spans.length, start + maxTokens - 2);
            String part = text.substring(offsets[start], offsets[end]);
            // A WordPiece fragment can tokenize differently in isolation.
            int tokenCount = tokenizer.encode(part, true, false).getIds().length;
            while (end > start && tokenCount > maxTokens) {
                end--;
                part = text.substring(offsets[start], offsets[end]);
                tokenCount = tokenizer.encode(part, true, false).getIds().length;
            }
            if (part.isEmpty()) throw new IllegalStateException("No valid token window at " + offsets[start]);
            chunks.add(new Chunk(paragraph.paragraphId(), offsets[start], part, tokenCount));
            if (end == spans.length) break;
            int next = Math.max(start + 1, end - overlap);
            while (offsets[next] == offsets[start]) next++;
            start = next;
        }
    }
}
