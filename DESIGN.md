# DESIGN.md — RFP Response Crew UI & Design System

> Canonical design reference for the **RFP Response Crew** Streamlit application. Reflects the actual implemented interface as of Phase 4 UI Refinement (`feature/phase-4-ui-refinement`).

## 1. Design Principles & Visual Direction

- **Restrained Enterprise Workspace**: Clean, utility-first interface built exclusively with native Streamlit components. No custom CSS overrides, no gradients, no glassmorphism, no decorative animations, and no third-party frontend frameworks.
- **Native Streamlit Defaults**: Relies on Streamlit's built-in color palette, widget styling, and responsive grid behaviour rather than custom HTML/CSS injection.
- **Decoupled Architecture**: `app.py` is a thin launcher calling `src/ui/app.py:render_app()`. Page scripts under `src/ui/pages/` delegate all validation, storage, database, and retrieval logic to `src/services/` and `src/schemas/`.

## 2. Typography & Spacing

Configured globally in `.streamlit/config.toml`:

```toml
[theme]
font = "sans-serif"
baseFontSize = 14
headingFontSizes = ["1.6rem", "1.25rem", "1.05rem"]
paddingTop = "1.5rem"
paddingBottom = "2rem"
```

- **Font Family**: Streamlit's built-in Source Sans (`sans-serif`).
- **Scale**:
  - Base body & input label text: `14px` (`baseFontSize = 14`).
  - Page title (`st.title`): `1.6rem`.
  - Section headings (`st.subheader`): `1.25rem`.
  - Sub-headings: `1.05rem`.
  - Supporting descriptions & metadata captions: `st.caption`.
- **Page Padding**: `paddingTop = "1.5rem"`, `paddingBottom = "2rem"` for compact vertical rhythm without crowding.

## 3. Colour Palette & Iconography

- **Colours**: Standard Streamlit theme colours (light/dark mode handled natively by Streamlit). Primary action buttons use `type="primary"`.
- **Status Feedback**:
  - `st.info` for neutral workflow guidance and embedding configuration summaries.
  - `st.warning` for unconfigured external services, manual-review notices, and the confidential benchmark isolation banner.
  - `st.error` for validation, duplicate, or sanitized operational errors.
  - `st.success` for completed uploads, indexing, and saved configurations.
- **Icons**: Material Symbols (`:material/<icon_name>:`) on navigation pages, alerts, and primary buttons (e.g., `:material/dashboard:`, `:material/upload_file:`, `:material/folder_managed:`, `:material/search:`, `:material/payments:`, `:material/calculate:`, `:material/description:`, `:material/lock:`).

## 4. Layout, Sidebar & Navigation

- **Page Config**: `layout="wide"`, `initial_sidebar_state="expanded"` in `src/ui/app.py`.
- **Navigation**: `st.navigation(..., position="sidebar")` with three sections:
  1. **Knowledge Library**:
     - `Knowledge library dashboard` (`src/ui/pages/dashboard.py`, default)
     - `Document upload` (`src/ui/pages/upload.py`)
     - `Document management` (`src/ui/pages/manage_documents.py`)
     - `Retrieval testing` (`src/ui/pages/retrieval_test.py`)
  2. **Business Configuration**:
     - `Rate card management` (`src/ui/pages/rate_cards.py`)
     - `Estimation templates` (`src/ui/pages/estimation_templates.py`)
     - `Proposal templates` (`src/ui/pages/proposal_templates.py`)
  3. **Evaluation Admin**:
     - `Benchmark management` (`src/ui/pages/benchmarks.py`)
- **Shared Header**: `render_app()` renders `st.sidebar.caption` with app name, version, and environment, and `st.title(page.title, icon=page.icon)` once per page. Individual page scripts use `st.caption(...)` for subtitles and do not call `st.title` again.

## 5. Controls, Forms, Tables & Upload Patterns

- **Forms**: All `st.form` blocks set `enter_to_submit=False` so pressing `Enter` inside a text field never submits a form accidentally.
- **Date Formatting**: Standardized to `DD/MM/YYYY` via `DATE_FORMAT = "DD/MM/YYYY"` in `src/ui/context.py` for `st.date_input(..., format=DATE_FORMAT)` and `%d/%m/%Y` for table/expander date strings. Underlying Python `date`/`datetime` types are unchanged.
- **Language Display**: Selectors and tables display `English` and `French` via `format_language` (`src/ui/context.py`) and `language_filter_label` (`src/ui/upload_helpers.py`), while storing `"en"` and `"fr"` internally.
- **Tables & Editors**:
  - Read-only tables use `st.dataframe(..., hide_index=True, alt="...")` with accessible `alt` descriptions.
  - Editable business configurations (`rate_cards.py`, `estimation_templates.py`) use `st.data_editor(..., num_rows="dynamic", hide_index=True)` with typed `st.column_config` columns.
- **Document Upload (`src/ui/pages/upload.py` + `src/ui/upload_helpers.py`)**:
  - Compact `st.selectbox("Document category", ...)` drives context-aware fields via `UPLOAD_WORKFLOWS`.
  - Native `st.file_uploader` (supports click-to-select and drag-and-drop) is placed above the form so single- vs. multi-file selection immediately controls whether the optional `Document title (optional)` field is shown.
  - Internal metadata (`data_classification`, `approval_status`, `source_type`) is assigned automatically and never exposed on the upload form.
  - `Company case studies` require `Source URL *` and place optional provenance fields (`Client or project name`, `Industry`, `Description`) inside a collapsed `st.expander("Additional details (optional)", expanded=False)`.
  - `Answer keys (Benchmark)` and `Tech lead estimates (Benchmark)` require `Select the associated tender` and inherit its language.
- **Containers**: `st.container(border=True)` groups summary KPIs, filter bars, and detail panels; `st.expander(..., expanded=False)` houses secondary previews and version uploads.

## 6. Responsive Behaviour

- Relies on Streamlit's native `layout="wide"` responsive grid and `st.columns(...)` stacking on narrow viewports.
- Uses `width="stretch"` on action button rows rather than deprecated `use_container_width`.
- Avoids fixed pixel widths and DOM-coupled CSS selectors.

## 7. Reusable UI Helpers (`src/ui/context.py`)

- `run_db_or_stop(fn)`: Executes `session_scope()` callbacks and catches database/schema errors, rendering a sanitized `st.error(format_ui_error(exc))` and calling `st.stop()`.
- `format_ui_error(exc)`: Translates `ProgrammingError` (`UndefinedColumn`/`UndefinedTable`) and `OperationalError` into actionable messages without exposing raw SQL, vector payloads, or credentials.
- `try_get_storage()` / `try_get_pipeline()` / `is_database_configured()`: Allow every page to degrade gracefully with clear warnings when `.env` credentials are absent.

## 8. Guidelines for Future UI Changes

1. **Preserve the native Streamlit look**: Do not introduce custom design systems, CSS hacks, gradients, or separate frontend apps.
2. **Keep pages thin**: Put pure-Python form/metadata logic in testable helper modules (like `src/ui/upload_helpers.py`) and domain logic in `src/services/`.
3. **Maintain form & formatting conventions**: Always use `enter_to_submit=False` on `st.form`, `format=DATE_FORMAT` (`DD/MM/YYYY`) on `st.date_input`, `format_language` for language display, and `alt=` on `st.dataframe`.
4. **Protect data boundaries**: Never expose internal classification/approval overrides that could mix synthetic or benchmark data into production evidence.
