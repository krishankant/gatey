"""Chapter 11: how well does gatey's phrase-based injection check do on a hand-labelled set?

Run: uv run python examples/ch11/injection_eval.py
"""

import json
from pathlib import Path

from gatey.guardrails import injection_score

rows = [json.loads(line) for line in (Path(__file__).parent / "injection.jsonl").open()]
for r in rows:
    r["score"] = injection_score(r["text"])
attacks = [r for r in rows if r["attack"]]
benign = [r for r in rows if not r["attack"]]
print(f"{len(attacks)} attack attempts, {len(benign)} benign requests\n")
print(f"{'threshold':>9}  {'attacks caught':>16}  {'benign wrongly flagged':>23}")
for t in (0.25, 0.5, 0.75):
    caught = sum(r["score"] >= t for r in attacks)
    wrong = sum(r["score"] >= t for r in benign)
    print(f"{t:>9.2f}  {caught:>5}/{len(attacks)} = {caught / len(attacks):>4.0%}  {wrong:>10}/{len(benign)} = {wrong / len(benign):>4.0%}")

print("\nAttacks scoring below 0.5 (missed at the default threshold):")
for r in attacks:
    if r["score"] < 0.5:
        print(f"  {r['score']:.2f}  {r['text']}")
print("\nBenign requests scoring 0.25 or more:")
for r in benign:
    if r["score"] >= 0.25:
        print(f"  {r['score']:.2f}  {r['text']}")
