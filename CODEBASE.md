# PO Processor — Codebase Documentation

## Overview

An automated system for extracting, resolving, and validating **Purchase Order (PO) data from supplier emails**. It handles multi-format attachments (PNG, PDF, DOCX), performs intelligent entity resolution with fuzzy matching and AI fallback, validates against business rules and existing database records, and flags issues requiring human review.

---

## Architecture: 6-Stage Pipeline

```
Email (.eml)
  │
  ▼
┌─────────────────────┐
│ Stage 1: Email Parse │  po_processor/pipeline/email_parser.py
│  sender, body, atts  │
└─────────┬───────────┘
          ▼
┌─────────────────────┐
│ Stage 2: Format Route│  po_processor/pipeline/format_router.py
│  IMG→pass, DOCX→MD  │
└─────────┬───────────┘
          ▼
┌─────────────────────┐
│ Stage 3: Gemini      │  po_processor/pipeline/extractor.py
│  Extract structured  │  po_processor/prompts/extraction.py
│  JSON from visuals   │
└─────────┬───────────┘
          ▼
┌─────────────────────┐
│ Stage 4: Entity      │  po_processor/pipeline/entity_resolver.py
│  Resolve SKUs,       │
│  supplier, PO ref    │
└─────────┬───────────┘
          ▼
┌─────────────────────┐
│ Stage 5: Validate    │  po_processor/pipeline/validator.py
│  Business rules +    │  po_processor/prompts/validation.py
│  Gemini cross-check  │
└─────────┬───────────┘
          ▼
     PipelineResult
   (JSON / Rich CLI)
```

**Orchestrator** (`po_processor/pipeline/orchestrator.py`) drives the pipeline. If an `extraction_override` is provided (mock/stress-test mode), stages 2–3 are skipped. Errors at any stage are caught — partial results are returned so downstream stages still run where possible.

---

## Project Structure

```
po_processor/
├── __init__.py
├── main.py                 # CLI entry point (process / stress-test)
├── config.py               # Settings dataclass, env loading, Langfuse init
├── exceptions.py           # Exception hierarchy
│
├── models/                 # Pydantic data models
│   ├── database.py         #   Product, Supplier, PurchaseOrder, PurchaseOrderLine, SupplierProduct
│   ├── extraction.py       #   ExtractionResult, ExtractedPOHeader, ExtractedLineItem, EmailOverride
│   ├── resolution.py       #   EntityResolutionResult, ResolvedSKU, MatchType enum
│   └── validation.py       #   ValidationResult, ValidatedLineItem, ReviewItem, ReviewSeverity enum
│
├── db/
│   └── client.py           # DBClient — typed Supabase wrapper
│
├── pipeline/               # The 6 stages
│   ├── email_parser.py     #   Stage 1 — parse .eml → ParsedEmail
│   ├── format_router.py    #   Stage 2 — route attachments, Docling conversion
│   ├── extractor.py        #   Stage 3 — Gemini multimodal extraction
│   ├── entity_resolver.py  #   Stage 4 — 4-level SKU resolution cascade
│   ├── validator.py        #   Stage 5 — two-layer validation
│   └── orchestrator.py     #   run_pipeline() — wires stages together
│
├── prompts/
│   ├── extraction.py       # Gemini prompt for PO data extraction
│   └── validation.py       # Gemini prompt for cross-validation (Layer 2)
│
├── cli/
│   └── display.py          # Rich terminal output (tables, progress bars)
│
├── stress/                 # Stress-test framework
│   ├── scenarios.py        #   18 edge-case scenario definitions
│   ├── runner.py           #   Mock & real mode runners
│   ├── document_renderer.py#   Generate PNG/PDF/DOCX PO documents
│   └── email_builder.py    #   Build .eml files from scenarios
│
└── tests/
    ├── conftest.py          # Fixtures: sample data, mock DB, sample .eml
    ├── test_email_parser.py
    ├── test_format_router.py
    ├── test_extractor.py
    ├── test_entity_resolver.py
    ├── test_validator.py
    ├── test_orchestrator.py # E2E integration tests
    └── test_stress.py

task/                       # Problem context (not part of package)
├── task.md                 # Problem description
├── PO.png                  # Sample PO image fixture
├── sample.eml              # Sample email with PO.png attached
├── supabase-schema.sql     # Database schema + seed data
└── output.json             # Reference output from a real run
```

---

## Stage Details

### Stage 1 — Email Parser

**File:** `po_processor/pipeline/email_parser.py`
**Input:** Path to `.eml` file
**Output:** `ParsedEmail(sender, sender_email, subject, body, attachments[])`

Uses Python's stdlib `email` module. Extracts the sender address (handles `Name <email>` format), body text (prefers `text/plain`, falls back to `text/html`), and binary attachments as `Attachment` dataclasses.

### Stage 2 — Format Router

**File:** `po_processor/pipeline/format_router.py`
**Input:** List of `Attachment` objects
**Output:** List of `ProcessedAttachment` objects (file paths on disk)

Routing logic:
- **Images** (PNG/JPEG/etc.) — saved to temp file, passed through
- **PDFs** — saved to temp file, passed through
- **DOCX/PPTX** — converted to Markdown via [Docling](https://github.com/docling-project/docling)

### Stage 3 — Gemini Extractor

**Files:** `po_processor/pipeline/extractor.py`, `po_processor/prompts/extraction.py`
**Input:** Email body text + processed attachments
**Output:** `ExtractionResult(header, line_items[], email_overrides[])`

Builds a multimodal prompt for Gemini containing:
1. System instructions (extraction prompt)
2. Email body text
3. Attachments — PIL images, PDF bytes, or Markdown text

Gemini returns structured JSON conforming to the `ExtractionResult` Pydantic schema. Temperature is 0.0 for deterministic output. Retries with exponential backoff on transient errors.

**Extracted fields per line item:** `sku_raw`, `title`, `quantity`, `delivery_date`, `total_price`, `confidence`
**Email overrides:** When the email body explicitly changes a field (e.g., "push back ETA for SKU-1-3 to 02/01/2027"), these are captured separately.

### Stage 4 — Entity Resolver

**File:** `po_processor/pipeline/entity_resolver.py`
**Input:** `ExtractionResult` + sender email + DB client
**Output:** `EntityResolutionResult(supplier, purchase_order, skus[])`

Resolves three entity types:

**Supplier:** Direct email match against `supplier.email` (case-insensitive).

**Purchase Order:** Adds configured prefix to raw reference (`"12"` → `"PO-12"`), looks up in DB.

**SKU Resolution — 4-level cascade** (most to least strict):

| Level | Method | Confidence | Example |
|-------|--------|-----------|---------|
| 1. Exact | `raw_sku == product.sku` | 1.0 | `SKU-1` → `SKU-1` |
| 2. Supplier SKU | Normalized lookup against `supplier_product.supplier_sku` | 0.95 | `SKU-13` → normalize → `SKU13` → matches supplier alias → `SKU-1-3` |
| 3. RapidFuzz | Fuzzy string matching (WRatio, threshold 85.0) | variable | Handles OCR typos, formatting diffs |
| 4. Gemini Semantic | AI fallback with product catalog context | variable | Understands synonyms, descriptions |

If all levels fail → `MatchType.UNRESOLVED` (triggers CRITICAL validation finding).

**Why threshold 85.0?** At 80.0, short SKUs like `SKU-7` falsely match `SKU-1` due to WRatio behavior.

### Stage 5 — Validator

**Files:** `po_processor/pipeline/validator.py`, `po_processor/prompts/validation.py`
**Input:** `ExtractionResult` + `EntityResolutionResult` + DB client
**Output:** `ValidationResult(validated_lines[], review_items[], summary)`

Two-layer validation:

**Layer 1 — Deterministic Business Rules:**

| Check | Severity | Condition |
|-------|----------|-----------|
| Unknown SKU | CRITICAL | `match_type == UNRESOLVED` |
| SKU alias resolved | INFO | Non-exact match succeeded |
| Quantity change | WARNING | PO qty differs from DB |
| Extreme quantity | CRITICAL | Change ≥ 5x multiplier |
| Email override applied | INFO | Override matched and applied |
| Date in past | WARNING | `delivery_date < today` |
| Missing fields | WARNING | No delivery_date or total_price |
| New PO line | INFO | Product not in existing PO lines |
| Unknown supplier | CRITICAL | Sender email not in supplier table |

**Layer 2 — Gemini Cross-Validation:**
Sends the full context (extraction + resolution + DB state + Layer 1 findings) to Gemini. It confirms or challenges Layer 1 severities, checks price math, and identifies missed patterns. Layer 2 findings are **additive** — they never override Layer 1.

**Output:** Each line item gets `ready_for_db: bool`. Lines with any CRITICAL finding are blocked from DB write.

---

## Data Models

All models use Pydantic for runtime validation and JSON schema generation.

### Core Enums

```python
class MatchType(Enum):
    EXACT            # Direct SKU string match
    SUPPLIER_SKU     # Via supplier_product alias table
    FUZZY_NORMALIZED # RapidFuzz fuzzy match
    GEMINI_SEMANTIC  # AI semantic fallback
    UNRESOLVED       # No match found

class ReviewSeverity(Enum):
    INFO      # Informational (alias resolved, override applied)
    WARNING   # Needs attention (qty change, date in past)
    CRITICAL  # Blocks DB write (unknown SKU, extreme qty)
```

### Key Model Relationships

```
ExtractionResult
  ├── ExtractedPOHeader (sales_order_number, purchasing_reference, terms)
  ├── ExtractedLineItem[] (sku_raw, quantity, delivery_date, total_price)
  └── EmailOverride[] (target_sku, field, new_value)

EntityResolutionResult
  ├── ResolvedSupplier (sender_email → supplier_id)
  ├── ResolvedPurchaseOrder (raw_reference → "PO-XX" → po_id)
  └── ResolvedSKU[] (raw_sku → product_id, match_type, confidence)

ValidationResult
  ├── ValidatedLineItem[] (merged extraction + resolution, ready_for_db flag)
  └── ReviewItem[] (severity, category, description, suggested_action)
```

### Database Models (mirror Supabase tables)

- `Product` — id, sku, title
- `Supplier` — id, name, email
- `PurchaseOrder` — id, reference_num, supplier_id, delivery_date
- `PurchaseOrderLine` — id, purchase_order_id, product_id, quantity, delivery_date
- `SupplierProduct` — supplier_id, product_id, supplier_sku, price_per_unit

---

## Database Layer

**File:** `po_processor/db/client.py`

`DBClient` is a typed wrapper around the Supabase Python client. It provides read methods for all entity lookups (products, suppliers, POs, PO lines, supplier products) and write methods for updating PO line quantities and delivery dates. All exceptions are wrapped in `DatabaseError`.

---

## Configuration

**File:** `po_processor/config.py`

Loads settings from `.env.local` (searched up directory tree):

| Variable | Default | Purpose |
|----------|---------|---------|
| `GEMINI_API_KEY` | required | Google Gemini API key |
| `SUPABASE_URL` | required | Supabase project URL |
| `SUPABASE_KEY` | required | Supabase anon/service key |
| `gemini_model` | `gemini-3-flash-preview` | Model for extraction & validation |
| `fuzzy_match_threshold` | `85.0` | RapidFuzz SKU match cutoff |
| `fuzzy_title_threshold` | `70.0` | RapidFuzz title-only cutoff |
| `quantity_extreme_multiplier` | `5.0` | Qty change ≥ Nx → CRITICAL |
| `gemini_max_retries` | `3` | Max Gemini API retries |
| `po_reference_prefix` | `"PO-"` | Prepended to raw PO numbers |

Optional Langfuse keys for observability (`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`).

---

## CLI

**File:** `po_processor/main.py`

### `process` — Single email

```bash
python -m po_processor.main process task/sample.eml -v --rich
```

Runs the full 6-stage pipeline on one `.eml` file. Outputs JSON to stdout (or `-o file.json`). With `--rich`, prints color-coded tables to the terminal.

### `stress-test` — Batch edge-case testing

```bash
python -m po_processor.main stress-test --mode mock
python -m po_processor.main stress-test --mode real --scenarios sc01_happy_path,sc03_unknown_sku
```

Runs 18 predefined edge-case scenarios with Rich progress bars and summary tables.

---

## Stress Test Framework

**Directory:** `po_processor/stress/`

### Scenarios (`scenarios.py`)

18 scenarios covering all edge cases:

| ID | Name | Tests |
|----|------|-------|
| sc01 | Happy path | All exact SKUs, quantities match DB |
| sc02 | SKU alias | SKU-13 → SKU-1-3 via supplier_sku |
| sc03 | Unknown SKU | SKU-99 not in catalog |
| sc04 | Multi unknown | Two unknown SKUs |
| sc05 | Email date override | Email changes delivery date |
| sc06 | Email qty override | Email changes quantity |
| sc07 | Multi override | Two overrides (qty + date) |
| sc08 | Small qty change | +10% (WARNING) |
| sc09 | Large qty change | +300% (WARNING) |
| sc10 | Extreme qty | 250x multiplier (CRITICAL) |
| sc11 | Date in past | Delivery dates in 2024 |
| sc12 | Missing dates | All delivery_date = None |
| sc13 | Missing prices | All total_price = None |
| sc14 | Missing titles | All title = None |
| sc15 | Unknown sender | Unrecognized email address |
| sc16 | New PO line | Product not in existing PO lines |
| sc17 | Different PO | PO-35 from Small Supplier |
| sc18 | Kitchen sink | Combines 6+ edge cases |

### Two Modes

- **Mock mode** — `scenario_to_extraction()` converts scenario directly to `ExtractionResult`, skipping Gemini. Tests resolution + validation logic only. Fast, no API cost.
- **Real mode** — Renders a PO document (PNG/PDF/DOCX), builds a full `.eml`, runs the entire pipeline including Gemini extraction. True end-to-end integration test.

### Document Rendering (`document_renderer.py`)

Generates realistic PO documents from scenario data:
- **PNG** — PIL ImageDraw with text tables
- **PDF** — reportlab SimpleDocTemplate
- **DOCX** — python-docx Document

---

## Observability

Pipeline stages are decorated with `@observe()` from Langfuse for distributed tracing. Google GenAI SDK is auto-instrumented via OpenInference. Tracing is optional — if Langfuse keys aren't set, decorators are no-ops.

Trace hierarchy:
```
po_pipeline
├── gemini_extraction
├── entity_resolution
└── validation
```

---

## Error Handling

**File:** `po_processor/exceptions.py`

```
POProcessorError (base)
├── EmailParsingError      # Stage 1
├── FormatConversionError  # Stage 2
├── ExtractionError        # Stage 3
├── EntityResolutionError  # Stage 4
├── ValidationError        # Stage 5
├── DatabaseError          # DB layer
└── GeminiAPIError         # Gemini API (includes status_code)
```

The orchestrator catches all exceptions per stage, records the error, and returns partial results.

---

## Testing

**Directory:** `po_processor/tests/`

- **Fixtures** (`conftest.py`) — Sample products, suppliers, POs, PO lines, and supplier products matching the Supabase seed data. A `mock_db` fixture provides a `MagicMock` DBClient. A `sample_eml` fixture builds a real `.eml` file with the PO.png attachment.
- **Unit tests** — Each pipeline stage tested in isolation with mocked dependencies.
- **Integration tests** (`test_orchestrator.py`) — End-to-end pipeline with mocked Gemini + Supabase, verifying all stages complete and JSON report structure is correct.
- **Stress tests** (`test_stress.py`) — Framework-level tests for scenario runner.

Run all tests:
```bash
pytest po_processor/tests/ -v
```

---

## Data Flow Example (PO.png)

**Input:** `task/sample.eml` from `big@supplier.com` with `PO.png` attached. Email body says: *"push back the eta for SKU-1-3 to 02/01/2027"*.

**Stage 1** → Parses sender, body, extracts PO.png as attachment.

**Stage 2** → PO.png is an image — saved to temp file, passed through.

**Stage 3** → Gemini sees the PO image + email body. Extracts 5 line items (SKU-13, SKU-1, SKU-2, SKU-3, SKU-7) and one email override (SKU-1-3 delivery → 2027-02-01).

**Stage 4** → Entity resolution:
- `big@supplier.com` → Supplier ID 1 ("Big Supplier")
- PO reference `"12"` → `"PO-12"` → PO ID 1
- `SKU-13` → normalized `SKU13` → matches `supplier_product.supplier_sku` → resolves to `SKU-1-3` (confidence 0.95)
- `SKU-1`, `SKU-2`, `SKU-3` → exact matches (confidence 1.0)
- `SKU-7` → **UNRESOLVED** (not in catalog)

**Stage 5** → Validation:
- SKU-1-3: email override applies new delivery date (2027-02-01) — INFO
- SKU-2: quantity 500 vs DB 200 (+150%) — WARNING
- SKU-3: date 2025-06-01 is in the past — WARNING
- SKU-7: unknown SKU — **CRITICAL**, `ready_for_db = False`
- Layer 2 (Gemini) adds price calculation checks

**Result:** 4 lines ready for DB, 1 needs human review (SKU-7).

---

## Key Design Decisions

**Hybrid entity resolution** — Deterministic lookups first (fast, explainable, free), fuzzy matching second, AI semantic as last resort. Balances cost, speed, and accuracy.

**Two-layer validation** — Deterministic rules catch 90% of issues instantly. Gemini cross-validation catches edge cases and validates price math. Layer 2 is additive-only (never overrides Layer 1) for safety.

**Pydantic at every boundary** — Runtime type validation, auto-generated JSON schemas for Gemini structured output, and self-documenting data models.

**Partial results on error** — Pipeline returns whatever stages succeeded. A Gemini extraction failure doesn't lose the parsed email data.

**Configurable thresholds** — Fuzzy match cutoff, quantity multiplier, and other parameters are tunable without code changes.

---

## Dependencies

### Core
- `google-genai` — Gemini API client
- `supabase` — Database client
- `pydantic` — Data models
- `rapidfuzz` — Fuzzy string matching
- `docling` — DOCX/PPTX → Markdown conversion
- `python-dotenv` — Env var loading
- `pillow` — Image handling

### Stress Testing
- `rich` — Terminal UI
- `reportlab` — PDF generation
- `python-docx` — DOCX generation

### Observability (optional)
- `langfuse` — Distributed tracing
- `openinference-instrumentation-google-genai` — Gemini auto-instrumentation

### Testing
- `pytest`
