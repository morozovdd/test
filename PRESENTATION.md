# PO Processor: Technical Overview

## Project Concept
PO Processor automates purchase-order handling from supplier emails.

Input:
- `.eml` email files
- Attachments in image/PDF/DOCX/PPTX formats

Output:
- Structured PO data
- Resolved entities against the catalog/database
- Validation findings by severity
- Per-line `ready_for_db` decision
- `proposed_actions` for downstream DB operations

Core goal: maximize safe automation while blocking risky or ambiguous updates.

---

## Problem This Solves
Supplier POs are inconsistent and noisy:
- Supplier SKU aliases differ from internal SKUs.
- Important corrections are often buried in email body text.
- Attachments vary by format and quality.
- PO revisions introduce quantity/date mismatches.
- Unknown SKUs/suppliers can cause bad writes if not gated.

The system combines deterministic rules with LLM reasoning to handle this safely.

---

## System Architecture
### parse -> extract -> resolve -> validate -> human review/actions

Pipeline orchestration is implemented in `po_processor/pipeline/orchestrator.py`.

### Workflow Diagram
```mermaid
flowchart TD
    A["'.eml' Email Input"] --> B["Stage 1: Email Parsing"]
    B --> C["Stage 2: Format Routing / Conversion"]
    C --> D["Stage 3: Multimodal Extraction"]
    D --> E["Stage 4: Entity Resolution"]

    subgraph R["Resolution Cascade (Per SKU)"]
        R1["1) Exact match: 'product.sku'"]
        R2["2) Supplier alias: 'supplier_product.supplier_sku' (normalized)"]
        R3["3) Fuzzy match: RapidFuzz"]
        R4["4) Semantic fallback: Embedding pre-filter -> Gemini"]
        R5["Unresolved SKU"]
        R6["Resolved SKU"]
    end

    E --> R1
    R1 -- "No match" --> R2
    R2 -- "No match" --> R3
    R3 -- "No match" --> R4
    R1 -- "Match" --> R6
    R2 -- "Match" --> R6
    R3 -- "Match" --> R6
    R4 -- "Confidence >= 0.9" --> R6
    R4 -- "No match or confidence < 0.9" --> R5

    R6 --> W["Optional alias write-back (semantic only, confidence >= 0.7)"]
    R6 --> V["Stage 5: Validation"]
    R5 --> V

    V --> V1["Layer 1: deterministic checks"]
    V --> V2["Layer 2: Gemini cross-validation"]
    V --> O1["'ready_for_db = true' (auto-apply candidate)"]
    V --> O2["'ready_for_db = false' (human review required)"]
    V --> O3["Proposed actions: create/update/review"]
```

### Stage 1: Email Parsing
File: `po_processor/pipeline/email_parser.py`
- Parses sender metadata, plain-text body, and binary attachments using Python stdlib email APIs.
- Normalizes sender email extraction for supplier matching.

### Stage 2: Conversion (file to md)
File: `po_processor/pipeline/format_router.py`
- Images and PDFs are passed directly to extraction.
- DOCX/PPTX are converted using Docling to markdown (`text/markdown`) before extraction.

### Stage 3: Multimodal Extraction
File: `po_processor/pipeline/extractor.py`
- Uses Gemini to extract structured fields into `ExtractionResult`.
- Extracts:
  - PO header (reference, terms, currency, etc.)
  - line items (SKU, title, quantity, delivery date, total price, UOM)
  - email overrides (e.g., date/quantity updates mentioned in email body)
- Prompt hardens against instruction injection by treating email/doc content as untrusted data.

### Stage 4: Entity Resolution
File: `po_processor/pipeline/entity_resolver.py`

Resolution cascade for each SKU:
1. Exact match (`product.sku`)
2. Supplier alias match (`supplier_product.supplier_sku`, including normalized comparisons)
3. Fuzzy match (RapidFuzz)
4. Gemini semantic fallback

Supporting logic:
- Embedding pre-filter (`po_processor/pipeline/embedding_cache.py`) narrows candidates before semantic fallback.
- Supplier resolution supports exact email match, then single-domain fallback.
- High-confidence Gemini semantic matches can be written back as learned supplier aliases.

### Stage 5: Validation
File: `po_processor/pipeline/validator.py`

Two layers:
- Layer 1 deterministic checks (always runs)
- Layer 2 Gemini cross-validation (additive checks)

Examples of checks:
- `unknown_sku`, `unknown_supplier` (critical)
- quantity mismatch with extreme-ratio threshold
- missing date/price/UOM
- past delivery dates
- email override application trace
- new line detection for existing POs

Final validation output includes:
- `validated_lines`
- `review_items`
- `lines_ready`, `lines_need_review`
- `proposed_actions` (`create_po`, `create_line`, `update_qty`, `update_date`, `review`, etc.)

### Self-improvement logic: Once the PO is resolved we can write the new alias in the DB to bypass the whole cascade trigger later.

---

## Configuration
File: `po_processor/config.py`

Important behavior thresholds:
- `fuzzy_match_threshold = 85.0`
- `auto_resolve_confidence = 0.9`
- `gemini_writeback_min_confidence = 0.7`
- `quantity_extreme_multiplier = 5.0`

---

## Testing and Robustness
Test suite location: `po_processor/tests`

Current coverage in repository:
- 97 pytest tests
- 22 stress scenarios (`po_processor/stress/scenarios.py`)
- Adversarial red-team framework (`po_processor/redteam`) with multi-round scenario generation and judging across attack categories

This combines deterministic regression testing with adversarial evaluation.

---

## CLI Usage
Main entrypoint: `po_processor/main.py`

From project root:

```bash
uv run python -m po_processor.main process task/sample.eml -o task/output.json
uv run python -m po_processor.main process task/sample_new_po.eml -o task/result_new_po.json
uv run python -m po_processor.main stress-test --mode mock
uv run python -m po_processor.main red-team --rounds 3 --scenarios 5
```

---

## Key Engineering Decisions
1. Deterministic-first, LLM-second pipeline
- Resolution starts with exact, supplier-alias, and fuzzy matching; Gemini semantic matching is fallback only for unresolved cases.
- This keeps common paths predictable and minimizes unnecessary AI calls.

2. Embeddings are a pre-filter
- Embeddings (`intfloat/e5-base-v2`) reduce candidate set before semantic resolution.
- Final ambiguous SKU decisions still require Gemini reasoning and confidence checks.

3. Hard confidence gating for semantic actions
- Semantic auto-resolution requires `auto_resolve_confidence = 0.9`.
- Alias write-back requires `gemini_writeback_min_confidence = 0.7`.
- Low-confidence semantic matches are rejected and flow into manual review.

4. Canonical DB truth over model output
- If Gemini returns a product ID, it is validated against catalog IDs.
- Canonical SKU values come from DB entities, not raw LLM strings.

5. Traceable overrides before comparison checks
- Email overrides are applied before quantity/date mismatch checks.
- Every applied override is surfaced as a review item for auditability.

6. Conservative validation policy
- Layer 1 deterministic findings always run.
- Layer 2 Gemini findings are additive; critical findings can block line readiness.
- Global critical findings block all lines.

7. Controlled self-learning
- Learned supplier aliases are written back only when confidence thresholds pass.
- Write-back is disabled in red-team runs to avoid poisoning mappings with adversarial data.

---

## Edge Cases We Explicitly Designed For
1. SKU matching complexity
- Exact SKU, supplier alias, normalized alias variants, fuzzy near-matches, semantic-only matches.
- Includes low lexical-overlap aliases and embedding-assisted semantic candidate narrowing.

2. Unknown products
- Single and multi-line unknown SKUs.
- Unknown SKU produces critical findings and blocks auto-apply for affected lines.

3. Override-heavy emails
- Date overrides, quantity overrides, multiple overrides in one email, and override-target mapping correctness.

4. Quantity anomalies
- Small revisions, large revisions, and extreme jumps (critical threshold via `quantity_extreme_multiplier = 5.0`).

5. Date/data completeness issues
- Past dates, invalid dates, missing dates, missing prices, missing titles, missing UOM.
- Cross-line UOM mismatch checks.

6. Supplier identity ambiguity
- Exact sender match, domain fallback, unknown sender, and ambiguous domain risks.

7. PO lifecycle variants
- Existing PO updates vs net-new PO creation.
- New product line in existing PO vs line updates.

8. Adversarial robustness
- Prompt injection, unicode/format SKU attacks, near-collision SKUs, buried/contradictory overrides, and supplier spoofing.
- Multi-round red-team attacker/judge loop stress-tests these beyond static scripts.

---

## Limitations and Improvements
- Extraction quality depends on source document quality and model behavior -> better OCR (e.g https://github.com/deepseek-ai/DeepSeek-OCR)
- Entity resolution is based on the mock data (domain-based supplier fallback, supplier's vs catalogue's SKUs format, etc) -> need real data to adjust thresholds and cascade's logic
- DB has to be vectorized, vector search and re-ranking added as a pre-filter for AI (makes sense with large catalogues)

Future work: build a production eval loop from real emails + human-reviewed outcomes, then incrementally train decision modules (and only later RL for scoped policies) to improve resolution accuracy
