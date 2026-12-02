"""How well does candidate search find mappings a publisher has already made?

For every requirement of a source that has published mappings, search for
candidates from its words alone and count how many of the published controls
appear in the top few. This is the measure STACK 12 asks for before deciding
whether the small embedding model is enough.

    uv run python scripts/eval_candidates.py src_nist_csf_2.0 [--top 10]

Uses PALLAS_DATABASE_URL and PALLAS_EMBEDDER. Reads only, apart from bringing
the search index up to date."""

from __future__ import annotations

import argparse
import os

from pallas.service import Service
from pallas.store import Store


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_id")
    parser.add_argument("--top", type=int, default=10)
    args = parser.parse_args()

    service = Service(Store(os.environ["PALLAS_DATABASE_URL"]))
    service.refresh_index()
    embedder = service.embedder
    hits = {"words": 0, "similarity": 0, "both": 0}
    total = requirements = 0
    with service.store.reader() as r:
        for rid, q in r.list("requirement", where={"source_id": args.source_id}):
            truth = {
                m["common_control_id"]
                for _, m in r.list("mapping", where={"from": {"requirement_id": rid}})
                if m["origin"]["kind"] == "published"
            }
            text = " ".join(x for x in (q["title"], q["text"]) if x)
            if not truth or not q["text"]:
                continue
            requirements += 1
            total += len(truth)
            wide = max(args.top * 3, 30)
            words = [c for c, _ in r.search_words("common_control", text, wide)]
            [vec] = embedder.embed([text])
            near = [c for c, _ in r.search_similar("common_control", vec, embedder.name, wide)]
            score: dict[str, float] = {}
            for ids in (words, near):
                for rank, cid in enumerate(ids):
                    score[cid] = score.get(cid, 0.0) + 1.0 / (60 + rank)
            both = sorted(score, key=lambda c: (-score[c], c))
            hits["words"] += len(truth & set(words[: args.top]))
            hits["similarity"] += len(truth & set(near[: args.top]))
            hits["both"] += len(truth & set(both[: args.top]))

    print(f"{requirements} requirements, {total} published mappings, model {embedder.name}")
    for method, n in hits.items():
        print(f"  {method:<11} found {n:>4} in the top {args.top}  ({n / total:.0%})")


if __name__ == "__main__":
    main()
