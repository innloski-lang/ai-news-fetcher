"""Merge-rule regression tests for fetch_ai_news.py.

Covers the original 8 documented cases (from the 2026-12-04 12:47 run) plus the
Live-Evo vs JS$^2 false-merge regression (2026-12-04 evening run 205718):
both papers share only the generic buzzword "agentic" and must NOT merge.
Run with: python test_merge.py
"""
import importlib.util
import os
import sys

SPEC = importlib.util.spec_from_file_location(
    "fetch_ai_news",
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 "fetch_ai_news.py"))
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)

CFG = {"sources": [
    {"id": "deepmind-blog"}, {"id": "huggingface-blog"},
    {"id": "hackernews"}, {"id": "arxiv-cs-ai"},
]}


def item(title, summary, link, source="arxiv-cs-ai"):
    return {"title": title, "summary": summary, "link": link,
            "source": source, "source_name": source, "merged_from": []}


def merged(items):
    kept, merges = MOD.merge_same_event(items, CFG)
    return kept, merges


def check(name, cond):
    print(("PASS" if cond else "FAIL"), "-", name)
    if not cond:
        sys.exit(1)


# 1. Same normalized URL -> merge (rule 0)
k, m = merged([
    item("Welcome Qwen 4", "Qwen 4 release", "https://huggingface.co/blog/qwen4", "huggingface-blog"),
    item("Qwen4-35B-A3B", "Qwen 4 model page", "https://huggingface.co/blog/qwen4/", "hackernews"),
])
check("same normalized URL merges", len(k) == 1 and len(m) == 1)

# 2. CellGemma: model name only in the summary of one side -> merge
k, m = merged([
    item("CellGemma: Predicting cell responses to help accelerate cancer research",
         "DeepMind CellGemma model", "https://deepmind.google/blog/cellgemma/", "deepmind-blog"),
    item("DeepMind releases a cell response model",
         "CellGemma predicts how cells respond to drugs", "https://example.com/cell", "hackernews"),
])
check("CellGemma (name only in summary) merges", len(k) == 1)

# 3. EVA-Bench vs Voice Code Bench -> NO merge (shared words are stopwords)
k, m = merged([
    item("EVA-Bench Goes Multilingual: What English Scores Don't Tell You",
         "voice agent benchmark", "https://huggingface.co/blog/eva", "huggingface-blog"),
    item("Voice Code Bench joins the Open ASR Leaderboard",
         "speech transcription benchmark", "https://huggingface.co/blog/vcb", "huggingface-blog"),
])
check("EVA-Bench vs Voice Code Bench do not merge", len(k) == 2)

# 4. Molmo 3 vs arXiv health paper -> NO merge
k, m = merged([
    item("Molmo 3: Bringing 3D understanding to an open vision-language model",
         "AllenAI Molmo 3", "https://huggingface.co/blog/molmo3", "huggingface-blog"),
    item("Language models as blind estimators of real-world health data",
         "arXiv health paper", "https://arxiv.org/abs/2612.02538", "arxiv-cs-ai"),
])
check("Molmo 3 vs health paper do not merge", len(k) == 2)

# 5. DeepSeek R1 vs DeepSeek V4 -> NO merge (version guard)
k, m = merged([
    item("DeepSeek R1: Reinforcement learning", "DeepSeek R1 reasoning model",
         "https://example.com/r1", "hackernews"),
    item("DeepSeek V4: New flagship model", "DeepSeek V4 release",
         "https://example.com/v4", "hackernews"),
])
check("DeepSeek R1 vs V4 do not merge", len(k) == 2)

# 6. Qwen 4 vs Qwen 2.5 -> NO merge (version guard)
k, m = merged([
    item("Welcome Qwen 4", "Qwen 4 release", "https://example.com/q4", "huggingface-blog"),
    item("Qwen 2.5: Bigger and better", "Qwen 2.5 release", "https://example.com/q25", "huggingface-blog"),
])
check("Qwen 4 vs Qwen 2.5 do not merge", len(k) == 2)

# 7. DeepSeek deployment post vs DeepSeek paper -> NO merge
k, m = merged([
    item("Deploying DeepSeek models in production", "serving DeepSeek at scale",
         "https://example.com/deploy", "hackernews"),
    item("DeepSeekMath: Pushing the limits of mathematical reasoning",
         "DeepSeekMath paper", "https://arxiv.org/abs/2402.03300", "arxiv-cs-ai"),
])
check("DeepSeek deployment post vs paper do not merge", len(k) == 2)

# 8. REGRESSION (run 205718): Live-Evo vs JS$^2 -> NO merge.
#    Both titles share only the generic word "agentic".
k, m = merged([
    item("Live-Evo: Online Evolution of Agentic Memory from Continuous Feedback",
         "Meta online self-evolving memory system Live-Evo, Brier score improves 20.8%",
         "https://arxiv.org/abs/2602.02369", "arxiv-cs-ai"),
    item("JS$^2$: Joint Scheduling and Speculative Decoding for Efficient Agentic LLM Inference",
         "JS2 jointly optimizes speculative decoding and agent-level scheduling, 2.10x speedup",
         "https://arxiv.org/abs/2611.38629", "arxiv-cs-ai"),
])
check("Live-Evo vs JS$^2 do not merge (agentic is generic)", len(k) == 2 and len(m) == 0)

# 9. REGRESSION (run 081129): vibe-coding essay vs Dream-Folding-Bench -> NO merge.
#    Both titles share only the generic word "coding".
k, m = merged([
    item("The spectrum between coding and vibe coding",
         "Five levels from hand-written code to full vibe coding",
         "https://dmitryfrank.com/articles/ai_for_coding_in_2026", "hackernews"),
    item("Dream-Folding-Bench: Can Coding Agents Fold Proteins on Their Own?",
         "Benchmark: 12 coding agents predict protein structures, Fable 5.2 best",
         "https://arxiv.org/abs/2612.05675", "arxiv-cs-ai"),
])
check("vibe-coding essay vs Dream-Folding-Bench do not merge (coding is generic)",
      len(k) == 2 and len(m) == 0)

print("ALL PASS")
