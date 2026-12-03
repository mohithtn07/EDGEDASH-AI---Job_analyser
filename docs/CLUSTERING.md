# EdgeDash — Job Clustering

## Overview

The Job Clusters tab groups scored job listings into semantic clusters using
unsupervised learning.  It runs entirely in the Streamlit dashboard — the daily
GitHub Actions pipeline is not affected.

---

## Method

### 1. Embeddings

Each listing is represented as a single text string:

```
"{title}  {required_skills joined by space}  {nice_to_have joined by space}"
```

This is embedded with **sentence-transformers `all-MiniLM-L6-v2`** (384-dimensional
L2-normalised vectors).  The model runs locally; no API key is needed.

Embeddings are cached to `.embedding_cache.pkl` so the model only runs once per
new listing.  The cache file is excluded from git (`.gitignore`).

### 2. Cluster count selection

KMeans is run for every k in {3, 4, 5, 6, 7, 8, 9, 10}.  For each k the
**silhouette score** is computed (using sklearn if available, otherwise a
pure-numpy cosine-distance approximation).  The k with the highest silhouette
score is used for the final clustering.

> **Important:** silhouette scores on job posting data are typically low
> (0.05 – 0.20) because the listings overlap significantly in vocabulary.
> This is expected and does not indicate a bug.  The score is reported honestly
> even when it is low.

### 3. 2D visualisation

Embeddings are reduced to 2 dimensions with **UMAP** (`umap-learn`) if
installed, or **PCA** (via NumPy SVD) as a fallback.  UMAP produces tighter,
more separated clusters; PCA is always available without extra installation.

### 4. Cluster naming

Each cluster is named automatically from:
- The 3 most frequent `required_skills` across listings in the cluster
- The most frequent meaningful words from listing titles

Format: `"python · sql · data analyst"`

### 5. Closest cluster to your skills

Your skills from `config.yaml` are embedded with the same model and compared to
each cluster centroid using cosine similarity.  The closest centroid is the
cluster most likely to contain roles you can apply to now.

---

## Results

> This section is populated after running clustering in the dashboard.
> Click **"Run clustering"** in the Job Clusters tab.

| Property | Value |
|---|---|
| n (listings clustered) | — |
| Best k | — |
| Silhouette score (best k) | — |
| Reduction method | — |
| Closest cluster to your skills | — |

**Silhouette scores by k:**

| k | silhouette |
|---|---|
| 3 | — |
| 4 | — |
| 5 | — |
| 6 | — |
| 7 | — |
| 8 | — |
| 9 | — |
| 10 | — |

**Cluster summary:**

| Cluster | Name | Size |
|---|---|---|
| — | — | — |

*Update this table by running the dashboard and copying the numbers from the cluster summary.*

---

## Installation

Clustering requires two packages not in the base requirements:

```bash
pip install sentence-transformers    # required
pip install umap-learn               # optional — better 2D projection than PCA
```

These are **not** added to `requirements.txt` because:
1. `sentence-transformers` pulls in PyTorch (~2 GB), which would break the
   lightweight GitHub Actions runner.
2. Clustering only runs in the dashboard, never in the daily pipeline.

---

## Architecture decisions

| Decision | Reason |
|---|---|
| `all-MiniLM-L6-v2` | Small (80 MB), fast, good quality for short texts |
| Embedding on title + skills, not full description | Descriptions are noisy; structured skills are more discriminative |
| Silhouette for k selection | Standard, interpretable, no held-out set needed |
| UMAP → PCA fallback | UMAP produces better visualisations but is an optional dependency |
| Cache embeddings to disk | The model takes ~5s to load; re-encoding 100 listings takes ~2s.  Caching means subsequent runs are instant |
| Heavy model load outside GitHub Actions | PyTorch is too large for the free-tier runner |
| Report silhouette even if low | Honest reporting — do not hide a poor score |

---

## Limitations

- Silhouette scores on job listings are typically low (0.05–0.20) due to high
  vocabulary overlap between roles.
- KMeans assumes spherical clusters; UMAP/PCA projections may not reflect true
  cluster geometry in high-dimensional space.
- Cluster names are generated heuristically from skill frequencies; they may
  be misleading when skills are uniformly distributed across clusters.
- The closest-cluster calculation uses cosine similarity of a single embedding
  of your skills joined by spaces.  It is a rough proxy, not a precise match.
