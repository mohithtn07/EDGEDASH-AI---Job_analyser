"""
edgedash/clustering.py

Unsupervised job clustering.

Steps:
  1. Embed each listing (title + extracted skills) with
     sentence-transformers all-MiniLM-L6-v2.
  2. Cache embeddings by listing id so they are only computed once.
  3. Choose k with silhouette score over k = 3 to 10.
  4. Cluster with KMeans.
  5. Reduce to 2D with UMAP (falls back to PCA if umap-learn is absent).
  6. Name each cluster from its top skills and most frequent titles.

This module is import-only — no side effects on import.
Heavy models (sentence-transformers) are loaded lazily, never at import time.
The GitHub Actions daily run should NOT call anything from this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import numpy as np

# ---------------------------------------------------------------------------
# Cache file — lives next to the database, never committed to git
# ---------------------------------------------------------------------------

_CACHE_DIR = Path(".")
_EMBED_CACHE_FILE = _CACHE_DIR / ".embedding_cache.pkl"


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------

@dataclass
class ClusterResult:
    """Everything the Streamlit page needs."""
    # Parallel arrays — one entry per listing
    listing_ids:   list[str]
    titles:        list[str]
    coords_2d:     np.ndarray      # shape (n, 2)
    cluster_labels: list[int]       # 0-indexed cluster assignments

    # Per-cluster summaries
    cluster_names:  list[str]       # human-readable: "python · sql · data analyst"
    cluster_sizes:  list[int]

    # Diagnostics
    k:              int
    silhouette_scores: dict[int, float]   # k -> score for every k tried
    best_k:         int
    best_silhouette: float
    reduction_method: str           # "UMAP" or "PCA"

    # Optional: index of the cluster closest to the user's skills
    closest_cluster: Optional[int] = None


# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------

def _listing_text(listing: dict, facts: Optional[dict]) -> str:
    """
    Combine title + extracted skills into a single text string for embedding.
    Falls back gracefully when facts are absent.
    """
    parts: list[str] = []
    title = (listing.get("title") or "").strip()
    if title:
        parts.append(title)

    if facts:
        required = facts.get("required_skills") or []
        nice     = facts.get("nice_to_have") or []
        all_skills = required + nice
        if all_skills:
            parts.append(" ".join(all_skills))

    return " ".join(parts) if parts else (listing.get("description") or "")[:200]


def _embed_texts(texts: list[str]) -> np.ndarray:
    """Load the model and embed. Called once per session (model is cached by st.cache_resource)."""
    from sentence_transformers import SentenceTransformer  # type: ignore
    model = SentenceTransformer("all-MiniLM-L6-v2")
    return model.encode(texts, show_progress_bar=False, normalize_embeddings=True)


def _load_embedding_cache() -> dict[str, list[float]]:
    if _EMBED_CACHE_FILE.exists():
        try:
            with _EMBED_CACHE_FILE.open("rb") as fh:
                return pickle.load(fh)
        except Exception:
            pass
    return {}


def _save_embedding_cache(cache: dict[str, list[float]]) -> None:
    try:
        with _EMBED_CACHE_FILE.open("wb") as fh:
            pickle.dump(cache, fh)
    except Exception:
        pass   # cache write failure is non-fatal


def embed_listings(
    listings: list[dict],
    facts_by_id: dict[str, dict],
) -> tuple[list[str], np.ndarray]:
    """
    Embed each listing. Hits disk cache for already-computed embeddings.

    Returns:
        ids:        list of listing ids (same order as embeddings)
        embeddings: np.ndarray shape (n, 384)
    """
    cache = _load_embedding_cache()

    ids:   list[str] = []
    texts: list[str] = []

    for listing in listings:
        lid   = listing.get("id", "")
        facts = facts_by_id.get(lid)
        text  = _listing_text(listing, facts)
        ids.append(lid)
        texts.append(text)

    # Split into cached and new
    new_indices = [i for i, lid in enumerate(ids) if lid not in cache]
    if new_indices:
        new_texts = [texts[i] for i in new_indices]
        new_vecs  = _embed_texts(new_texts)
        for i, vec in zip(new_indices, new_vecs):
            cache[ids[i]] = vec.tolist()
        _save_embedding_cache(cache)

    # Assemble in original order
    vectors = np.array([cache[lid] for lid in ids], dtype=np.float32)
    return ids, vectors


# ---------------------------------------------------------------------------
# Clustering — KMeans with silhouette selection
# ---------------------------------------------------------------------------

def _silhouette(X: np.ndarray, labels: np.ndarray) -> float:
    """
    Compute mean silhouette score. Uses sklearn if available, otherwise
    falls back to a pure-numpy approximation.
    """
    try:
        from sklearn.metrics import silhouette_score  # type: ignore
        return float(silhouette_score(X, labels, metric="cosine"))
    except ImportError:
        pass

    # Fallback: Euclidean-distance approximation (embeddings are L2-normalised,
    # so Euclidean and cosine rank-order similarly).
    n = len(X)
    if n < 2:
        return 0.0
    unique_labels = np.unique(labels)
    if len(unique_labels) < 2:
        return 0.0

    scores = []
    for i in range(n):
        same_cluster = X[labels == labels[i]]
        if len(same_cluster) > 1:
            a_i = np.mean(np.linalg.norm(same_cluster - X[i], axis=1))
        else:
            a_i = 0.0

        b_i = float("inf")
        for lbl in unique_labels:
            if lbl == labels[i]:
                continue
            other = X[labels == lbl]
            dist = np.mean(np.linalg.norm(other - X[i], axis=1))
            b_i = min(b_i, dist)

        denom = max(a_i, b_i)
        s_i = (b_i - a_i) / denom if denom > 0 else 0.0
        scores.append(s_i)

    return float(np.mean(scores))


def choose_k_and_cluster(
    embeddings: np.ndarray,
    k_range: range = range(3, 11),
    seed: int = 42,
) -> tuple[np.ndarray, int, dict[int, float]]:
    """
    Try each k in k_range, compute silhouette, return labels for best k.

    Returns:
        labels:            cluster assignments, length n
        best_k:            the k with the highest silhouette score
        silhouette_scores: dict mapping k -> score
    """
    from sklearn.cluster import KMeans  # type: ignore

    n = len(embeddings)
    # Clamp k_range so we never ask for more clusters than data points
    valid_ks = [k for k in k_range if 2 <= k < n]
    if not valid_ks:
        # Degenerate: not enough listings to cluster
        return np.zeros(n, dtype=int), 1, {}

    sil_scores: dict[int, float] = {}
    best_labels = np.zeros(n, dtype=int)
    best_k = valid_ks[0]
    best_sil = -2.0

    for k in valid_ks:
        km = KMeans(n_clusters=k, random_state=seed, n_init="auto")
        labels = km.fit_predict(embeddings)
        sil = _silhouette(embeddings, labels)
        sil_scores[k] = round(sil, 4)
        if sil > best_sil:
            best_sil = sil
            best_k   = k
            best_labels = labels

    return best_labels, best_k, sil_scores


# ---------------------------------------------------------------------------
# Dimensionality reduction
# ---------------------------------------------------------------------------

def reduce_to_2d(embeddings: np.ndarray, seed: int = 42) -> tuple[np.ndarray, str]:
    """
    Reduce embeddings to 2D. Tries UMAP first, falls back to PCA.

    Returns:
        coords:  np.ndarray shape (n, 2)
        method:  "UMAP" or "PCA"
    """
    try:
        import umap  # type: ignore
        reducer = umap.UMAP(n_components=2, random_state=seed, metric="cosine")
        coords = reducer.fit_transform(embeddings)
        return coords.astype(np.float32), "UMAP"
    except ImportError:
        pass

    # PCA fallback — always available via numpy
    # Center the data
    X = embeddings - embeddings.mean(axis=0)
    _, _, Vt = np.linalg.svd(X, full_matrices=False)
    coords = X @ Vt[:2].T
    return coords.astype(np.float32), "PCA"


# ---------------------------------------------------------------------------
# Cluster naming
# ---------------------------------------------------------------------------

def _top_skills_in_cluster(
    listing_ids: list[str],
    cluster_indices: list[int],
    facts_by_id: dict[str, dict],
    top_n: int = 5,
) -> list[str]:
    """Most common required_skills among listings in this cluster."""
    from collections import Counter
    skill_counter: Counter = Counter()
    for idx in cluster_indices:
        lid   = listing_ids[idx]
        facts = facts_by_id.get(lid) or {}
        for skill in (facts.get("required_skills") or []):
            if skill.strip():
                skill_counter[skill.strip().lower()] += 1
    return [skill for skill, _ in skill_counter.most_common(top_n)]


def _top_titles_in_cluster(
    titles: list[str],
    cluster_indices: list[int],
    top_n: int = 2,
) -> list[str]:
    """Most common (by word overlap) title words in this cluster."""
    from collections import Counter
    word_counter: Counter = Counter()
    for idx in cluster_indices:
        for word in titles[idx].lower().split():
            if len(word) > 3:   # skip short words
                word_counter[word] += 1
    return [w for w, _ in word_counter.most_common(top_n)]


def name_clusters(
    listing_ids: list[str],
    titles: list[str],
    cluster_labels: list[int],
    facts_by_id: dict[str, dict],
) -> list[str]:
    """
    Generate a short human-readable name for each cluster.
    Format: "top_skill · top_skill · top_title"
    """
    unique_labels = sorted(set(cluster_labels))
    names: list[str] = []
    for lbl in unique_labels:
        indices = [i for i, l in enumerate(cluster_labels) if l == lbl]
        skills = _top_skills_in_cluster(listing_ids, indices, facts_by_id, top_n=3)
        title_words = _top_titles_in_cluster(titles, indices, top_n=1)
        parts = skills[:3] + [w for w in title_words if w not in skills]
        name = " · ".join(parts[:4]) if parts else f"cluster {lbl}"
        names.append(name)
    return names


# ---------------------------------------------------------------------------
# Closest cluster to user's skills
# ---------------------------------------------------------------------------

def find_closest_cluster(
    my_skills: list[str],
    embeddings: np.ndarray,
    cluster_labels: list[int],
    seed: int = 42,
) -> Optional[int]:
    """
    Embed the user's skill list and find the cluster whose centroid is closest.
    Returns the cluster label (integer), or None on failure.
    """
    if not my_skills:
        return None
    try:
        my_text = " ".join(my_skills)
        my_vec  = _embed_texts([my_text])[0]  # shape (384,)

        unique_labels = sorted(set(cluster_labels))
        label_arr     = np.array(cluster_labels)
        best_lbl      = None
        best_dist     = float("inf")

        for lbl in unique_labels:
            indices = np.where(label_arr == lbl)[0]
            centroid = embeddings[indices].mean(axis=0)
            # Cosine distance = 1 - cosine_similarity (both are L2-normalised)
            dot  = float(np.dot(my_vec, centroid))
            dist = 1.0 - dot
            if dist < best_dist:
                best_dist = dist
                best_lbl  = lbl

        return best_lbl
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Top-level: run the full clustering pipeline
# ---------------------------------------------------------------------------

def run_clustering(
    listings: list[dict],
    facts_by_id: dict[str, dict],
    my_skills: list[str],
    k_range: range = range(3, 11),
    seed: int = 42,
) -> ClusterResult:
    """
    Run the full unsupervised clustering pipeline on a list of scored listings.

    Args:
        listings:     list of listing dicts (must have 'id' and 'title')
        facts_by_id:  extraction facts keyed by listing_id
        my_skills:    user's skill list from config
        k_range:      range of k values to try for silhouette selection
        seed:         random seed for reproducibility

    Returns:
        ClusterResult with everything the dashboard needs
    """
    if not listings:
        raise ValueError("No listings provided for clustering.")

    ids, embeddings = embed_listings(listings, facts_by_id)
    titles = [l.get("title") or "" for l in listings]

    cluster_labels_arr, best_k, sil_scores = choose_k_and_cluster(
        embeddings, k_range=k_range, seed=seed
    )
    cluster_labels = cluster_labels_arr.tolist()

    coords_2d, reduction_method = reduce_to_2d(embeddings, seed=seed)

    cluster_names = name_clusters(ids, titles, cluster_labels, facts_by_id)
    unique_labels = sorted(set(cluster_labels))
    cluster_sizes = [
        sum(1 for l in cluster_labels if l == lbl)
        for lbl in unique_labels
    ]

    best_sil = sil_scores.get(best_k, 0.0)

    closest_cluster = find_closest_cluster(my_skills, embeddings, cluster_labels, seed=seed)

    print(f"[clustering] k={best_k}, silhouette={best_sil:.3f}, "
          f"reduction={reduction_method}, n={len(listings)}")
    for lbl, name, size in zip(unique_labels, cluster_names, cluster_sizes):
        print(f"  cluster {lbl}: {size:>3} listings  — {name}")

    return ClusterResult(
        listing_ids=ids,
        titles=titles,
        coords_2d=coords_2d,
        cluster_labels=cluster_labels,
        cluster_names=cluster_names,
        cluster_sizes=cluster_sizes,
        k=best_k,
        silhouette_scores=sil_scores,
        best_k=best_k,
        best_silhouette=best_sil,
        reduction_method=reduction_method,
        closest_cluster=closest_cluster,
    )
