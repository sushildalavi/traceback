"""Optional semantic clustering of log templates (sentence-transformers is an optional extra)."""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence


def embeddingsAvailable() -> bool:
    return importlib.util.find_spec("sentence_transformers") is not None


def clusterTemplates(
    templates: Sequence[str], distanceThreshold: float = 0.35, modelName: str = "all-MiniLM-L6-v2"
) -> list[list[int]] | None:
    """Group template indices by embedding similarity; None when the package is not installed
    or the model cannot be loaded, so callers fall back to exact Drain3 templates."""
    if len(templates) < 2 or not embeddingsAvailable():
        return None
    try:
        from sentence_transformers import SentenceTransformer
        from sklearn.cluster import AgglomerativeClustering

        vectors = SentenceTransformer(modelName).encode(list(templates), normalize_embeddings=True)
        labels = AgglomerativeClustering(
            n_clusters=None, metric="cosine", linkage="average", distance_threshold=distanceThreshold
        ).fit_predict(vectors)
    except Exception:  # model download/load failures must not break an investigation
        return None
    groups: dict[int, list[int]] = {}
    for i, label in enumerate(labels):
        groups.setdefault(int(label), []).append(i)
    return list(groups.values())
