"""Pre-computed product embedding cache for semantic SKU resolution.

Uses a local sentence-transformer model to embed product catalog entries
and find semantically similar products via cosine similarity.

Embeddings are cached to disk so re-computation only happens when the
product catalog or supplier aliases change (detected via content hash).

Passage text is enriched with known supplier SKU aliases so that
variations like "Milk 2L Blue Cap" match better when the alias
"Milk 2L Blue Cap" has been learned from a previous resolution.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import numpy as np

from po_processor.models.database import Product, SupplierProduct

logger = logging.getLogger(__name__)

# Default cache location (inside project, gitignored)
_DEFAULT_CACHE_DIR = Path(__file__).parent.parent.parent / ".embedding_cache"


def _catalog_hash(
    products: list[Product],
    supplier_products: list[SupplierProduct] | None = None,
) -> str:
    """Deterministic hash of catalog + aliases for cache invalidation.

    Changes when any product or supplier_sku alias changes.
    """
    parts = sorted(f"{p.id}:{p.sku}:{p.title}" for p in products)
    if supplier_products:
        alias_parts = sorted(
            f"sp:{sp.supplier_id}:{sp.product_id}:{sp.supplier_sku}"
            for sp in supplier_products
            if sp.supplier_sku
        )
        parts.extend(alias_parts)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _build_passage_texts(
    products: list[Product],
    supplier_products: list[SupplierProduct] | None = None,
) -> list[str]:
    """Build passage texts enriched with known supplier aliases."""
    # Group aliases by product_id
    aliases_by_product: dict[int, list[str]] = {}
    if supplier_products:
        for sp in supplier_products:
            if sp.supplier_sku:
                aliases_by_product.setdefault(sp.product_id, []).append(sp.supplier_sku)

    texts = []
    for p in products:
        text = f"passage: {p.sku} | {p.title}"
        aliases = aliases_by_product.get(p.id, [])
        if aliases:
            # Deduplicate and sort for determinism
            unique_aliases = sorted(set(aliases))
            text += f" | aliases: {', '.join(unique_aliases)}"
        texts.append(text)
    return texts


class ProductEmbeddingCache:
    """Pre-computes and caches product embeddings using a local model.

    On first call, embeds all products and saves to disk.
    On subsequent calls, loads from disk if the catalog hasn't changed.
    """

    def __init__(
        self,
        model_name: str = "intfloat/e5-base-v2",
        cache_dir: Path | None = None,
    ):
        from sentence_transformers import SentenceTransformer

        self._model = SentenceTransformer(model_name)
        self._model_name = model_name
        self._cache_dir = cache_dir or _DEFAULT_CACHE_DIR
        self._embeddings: np.ndarray | None = None
        self._product_ids: list[int] = []
        self._products_by_id: dict[int, Product] = {}

    def _cache_paths(self, catalog_hash: str) -> tuple[Path, Path]:
        """Return (embeddings_path, ids_path) for a given catalog hash."""
        base = self._cache_dir / catalog_hash
        return base.with_suffix(".npy"), base.with_suffix(".ids.npy")

    def _try_load(
        self,
        products: list[Product],
        supplier_products: list[SupplierProduct] | None = None,
    ) -> bool:
        """Try to load cached embeddings from disk. Returns True if successful."""
        h = _catalog_hash(products, supplier_products)
        emb_path, ids_path = self._cache_paths(h)

        if not emb_path.exists() or not ids_path.exists():
            return False

        try:
            self._embeddings = np.load(emb_path)
            self._product_ids = np.load(ids_path).tolist()

            if len(self._product_ids) != len(products):
                logger.warning("Cache size mismatch, will re-embed")
                return False

            self._products_by_id = {p.id: p for p in products}
            logger.info(
                "Loaded cached embeddings for %d products (hash=%s)",
                len(products), h,
            )
            return True
        except Exception as e:
            logger.warning("Failed to load cached embeddings: %s", e)
            return False

    def _save(self, catalog_hash: str) -> None:
        """Save current embeddings to disk."""
        self._cache_dir.mkdir(parents=True, exist_ok=True)

        # Clean old cache files (keep only current hash)
        for f in self._cache_dir.glob("*.npy"):
            if catalog_hash not in f.name:
                f.unlink(missing_ok=True)

        emb_path, ids_path = self._cache_paths(catalog_hash)
        np.save(emb_path, self._embeddings)
        np.save(ids_path, np.array(self._product_ids))
        logger.info("Saved embeddings to %s", emb_path)

    def build(
        self,
        products: list[Product],
        supplier_products: list[SupplierProduct] | None = None,
    ) -> None:
        """Build embeddings — loads from disk cache if available, else computes and saves.

        Args:
            products: All products in the catalog.
            supplier_products: Known supplier SKU aliases. If provided, aliases are
                baked into the passage text so embeddings capture known name variants.
        """
        if not products:
            logger.warning("No products to embed")
            return

        # Try disk cache first
        if self._try_load(products, supplier_products):
            return

        # Compute fresh embeddings
        h = _catalog_hash(products, supplier_products)
        texts = _build_passage_texts(products, supplier_products)
        self._product_ids = [p.id for p in products]
        self._products_by_id = {p.id: p for p in products}
        self._embeddings = self._model.encode(texts, normalize_embeddings=True)

        alias_count = sum(
            1 for sp in (supplier_products or []) if sp.supplier_sku
        )
        logger.info(
            "Computed embeddings for %d products (%d aliases enriched)",
            len(products), alias_count,
        )

        # Save to disk for next time
        try:
            self._save(h)
        except Exception as e:
            logger.warning("Failed to save embeddings to disk (non-fatal): %s", e)

    def find_similar(
        self,
        query_sku: str,
        query_title: str | None,
        top_n: int = 30,
    ) -> list[tuple[int, float]]:
        """Return top_n (product_id, cosine_similarity) pairs."""
        if self._embeddings is None or len(self._product_ids) == 0:
            return []

        # e5 models require "query: " prefix for queries
        query = f"query: {query_sku} | {query_title or ''}"
        query_vec = self._model.encode(query, normalize_embeddings=True)
        # Dot product = cosine similarity when vectors are normalized
        similarities = self._embeddings @ query_vec
        top_n = min(top_n, len(self._product_ids))
        top_indices = np.argsort(similarities)[::-1][:top_n]
        return [(self._product_ids[i], float(similarities[i])) for i in top_indices]

    def get_products(self, product_ids: list[int]) -> list[Product]:
        """Retrieve Product objects by IDs."""
        return [self._products_by_id[pid] for pid in product_ids if pid in self._products_by_id]
