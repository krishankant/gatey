"""Chapter 09: how often does each similarity threshold hit, and how often is the hit wrong?

Paraphrase pairs should hit (same answer). Near-miss pairs must not (different answer):
a near-miss at or above the threshold is a cache hit that serves a wrong answer.
Run: uv run python examples/ch09/threshold_sweep.py
"""

import json
from pathlib import Path

from gatey.embed import FastEmbedder, cosine

pairs = [json.loads(line) for line in (Path(__file__).parent / "pairs.jsonl").open()]
embedder = FastEmbedder()
for p in pairs:
    a, b = embedder.embed([p["a"], p["b"]])
    p["similarity"] = cosine(a, b)

paraphrases = [p for p in pairs if p["same_answer"]]
near_misses = [p for p in pairs if not p["same_answer"]]
print(f"{len(paraphrases)} paraphrase pairs, {len(near_misses)} near-miss pairs\n")
print(f"{'threshold':>9}  {'paraphrases that hit':>21}  {'near-misses that hit (wrong answer)':>36}")
for t in (0.80, 0.85, 0.90, 0.95, 0.98):
    hits = sum(p["similarity"] >= t for p in paraphrases)
    wrong = sum(p["similarity"] >= t for p in near_misses)
    print(f"{t:>9.2f}  {hits:>3}/{len(paraphrases)} = {hits / len(paraphrases):>4.0%}  {wrong:>16}/{len(near_misses)} = {wrong / len(near_misses):>4.0%}")

print("\nThe five most similar near-misses (each one a wrong answer at a threshold below its score):")
for p in sorted(near_misses, key=lambda p: -p["similarity"])[:5]:
    print(f"  {p['similarity']:.3f}  {p['a']!r} vs {p['b']!r}")
