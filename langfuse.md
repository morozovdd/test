# Langfuse Observability

## What It Does

Langfuse traces every pipeline run, giving you a web dashboard with:

- **Per-stage timing** — how long email parsing, Gemini extraction, entity resolution, and validation each take
- **Gemini call details** — exact prompts sent, responses received, token usage, latency, cost
- **Nested trace tree** — `po_pipeline` parent span with child spans for each `@observe()` stage
- **Batch comparison** — compare traces across stress test scenarios side-by-side

## Setup

### 1. Get API Keys

Sign up at [langfuse.com](https://langfuse.com) (free tier, no credit card). Create a project, then go to **Settings > API Keys** and copy your keys.

### 2. Add to `.env.local`

```
LANGFUSE_PUBLIC_KEY=pk-lf-xxxxxxxx
LANGFUSE_SECRET_KEY=sk-lf-xxxxxxxx
LANGFUSE_BASE_URL=https://cloud.langfuse.com
```

That's it. The pipeline auto-detects these keys on startup. If they're missing, tracing is silently disabled — everything still works.

### 3. Verify

Run any pipeline command and check the debug output for:
```
POST /api/public/otel/v1/traces HTTP/1.1" 200
```

Then visit your Langfuse project dashboard to see traces.

## How It's Wired

### `@observe()` Decorators

Four pipeline functions are decorated with `@observe()` from the Langfuse SDK:

| Function | Decorator | File |
|---|---|---|
| `run_pipeline()` | `@observe(name="po_pipeline")` | `pipeline/orchestrator.py` |
| `extract()` | `@observe(name="gemini_extraction")` | `pipeline/extractor.py` |
| `resolve_entities()` | `@observe(name="entity_resolution")` | `pipeline/entity_resolver.py` |
| `validate()` | `@observe(name="validation")` | `pipeline/validator.py` |

These create a nested trace tree:
```
po_pipeline
├── gemini_extraction      (Gemini API call for PO data extraction)
├── entity_resolution      (SKU/supplier/PO matching)
└── validation             (business rules + Gemini cross-check)
```

### Gemini Auto-Instrumentation

`GoogleGenAIInstrumentor` (from `openinference-instrumentation-google-genai`) automatically captures every `client.models.generate_content()` call inside the traced functions. This gives you:

- Full prompt text sent to Gemini
- Complete response text
- Token counts (input/output)
- Model name and parameters
- Latency per call

This is initialized in `config.py` via `init_langfuse()`, called once at startup.

### Graceful Fallback

All imports use `try/except Exception` so if Langfuse can't load (e.g. wrong Python version), the `@observe()` decorators become no-ops. The pipeline runs identically with or without Langfuse.

## Usage

### Single email processing
```bash
.venv/bin/python -m po_processor.main process task/sample.eml -v
```
Creates one trace in Langfuse with the full pipeline tree.

### Stress test (mock mode)
```bash
.venv/bin/python -m po_processor.main stress-test --mode mock
```
Creates 18 traces (one per scenario). Only stages 4-5 are traced since mock mode skips Gemini extraction.

### Stress test (real mode)
```bash
.venv/bin/python -m po_processor.main stress-test --mode real --scenarios sc01,sc02,sc03
```
Creates traces with full Gemini calls. Start with a few scenarios to avoid API costs.

## Dashboard Tips

- **Traces view** — see all pipeline runs, sorted by time. Click any trace to see the nested span tree.
- **Filter by name** — use `po_pipeline` to find pipeline runs, `gemini_extraction` to find extraction calls.
- **Latency tab** — spot slow Gemini calls or resolution bottlenecks.
- **Cost tab** — track Gemini API spend across runs.
- **Sessions** — group related traces (e.g. all scenarios from one stress test run).

## Disabling

Remove or leave empty the `LANGFUSE_*` keys in `.env.local`. The pipeline will run without any tracing overhead.
