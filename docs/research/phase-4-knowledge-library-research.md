# Phase 4 Research: Multilingual Embeddings, Document Extraction & Streamlit UI

## 1. Multilingual Embedding Model Verification

### Primary: Google Gemini (`gemini-embedding-001`)
- **Source**: Official Google AI / Gemini API documentation (`ai.google.dev`)
- **Model Identifier**: `gemini-embedding-001`
- **Supported Languages**: Over 100 languages, including English (`en`) and French (`fr`).
- **Output Dimensions**: Flexible via Matryoshka Representation Learning (128 to 3,072). Recommended sizes: `3072`, `1536`, or `768`.
- **Selected Default Dimension**: `768` (officially recommended size, compact for pgvector storage, and compatible with pgvector HNSW index limits of <= 2,000 dimensions when indexing is added).
- **Input Token Limit**: `2,048` tokens per input text.
- **Distance Metric**: Cosine similarity (L2-normalized for 3072; cosine distance `<=>` in pgvector works across all dimensions).
- **LangChain Integration**: `langchain_google_genai.GoogleGenerativeAIEmbeddings(model="gemini-embedding-001", google_api_key=..., output_dimensionality=768)`.

### Secondary Reference: Cloudflare Workers AI (`@cf/baai/bge-m3`)
- **Source**: Cloudflare Workers AI documentation (`developers.cloudflare.com`)
- **Model Identifier**: `@cf/baai/bge-m3`
- **Output Dimensions**: `1024`
- **Languages**: Multilingual (100+ languages including English and French).

## 2. Document Extraction & Validation
- **`pypdf`**: Page-by-page extraction with 1-based physical page numbers, empty/low-text/likely-scanned page detection (no OCR per Phase 4 scope).
- **`python-docx`**: Paragraph and table text extraction for `.docx` files and `.docx` proposal template previews.
- **`openpyxl`**: Structured `.xlsx` sheet/row extraction for benchmark data (`answer_key` / `tech_lead_estimate`) without executing formulas/macros.
- **Standard library `csv`**: UTF-8/BOM CSV parsing for structured benchmark or tabular uploads.

## 3. Streamlit Architecture (`streamlit>=1.40.0`)
- Use `st.navigation` with `st.Page` and `app_pages/` (or `src/ui/pages/` registered via `st.Page`) rather than legacy `pages/`.
- Use `width="stretch"` / `width="content"` instead of deprecated `use_container_width`.
- Use `st.testing.v1.AppTest` for in-process UI smoke/behavior tests.
