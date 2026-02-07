### Description
- @task/ folder contains the description of the problem this project is solving with all extra files for the context.

### Requirements
- the solution has to be robust and battle tested on every edge-case
- it has to be implemented in 2 days

### Tools
1. Python `email` module (stdlib) - parse .eml files, extract MIME parts, headers, attachments
2. Docling (https://github.com/docling-project/docling) - convert DOCX/PPTX attachments to PDF/images for Gemini processing
3. Gemini 3.0 Flash API (google-genai) - agentic vision for PO extraction from images/PDFs, email body parsing, structured JSON output, validation cross-check
4. RapidFuzz (https://github.com/rapidfuzz/RapidFuzz) - fuzzy SKU and product title matching in entity resolution cascade
5. Supabase (supabase-py) - database client for reading product catalog and writing validated PO data
6. Pydantic - structured data models and validation at every pipeline boundary

### Architecture
- 6-stage pipeline: Email Parser → Format Router → Gemini Extractor → Entity Resolver → Validation Agent → Output
- Hybrid entity resolution: deterministic DB lookups (exact → supplier_sku → RapidFuzz fuzzy) → Gemini semantic fallback
- Two-layer validation: deterministic business rules + Gemini cross-validation
- Agent-in-the-loop with human escalation for unresolvable items

### Project-specific rules
- ignore @archive/ folder
