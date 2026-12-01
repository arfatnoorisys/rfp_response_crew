# Phase 1 Foundation Research

This document captures primary-source research conducted before configuring the Python environment, dependency management, and Render deployment readiness for **RFP Response Crew**.

## 1. Python Version Pinning & `uv` Configuration

- **Python Target**: Python `3.12`
- **Pinning Mechanism**: `uv python pin 3.12` creates and maintains a `.python-version` file at the repository root containing `3.12`.
  - *Source*: Astral `uv` Documentation — Managing Python versions (`https://docs.astral.sh/uv/concepts/python-versions/`).
- **Project Metadata & Dependency Groups**:
  - `pyproject.toml` is the single source of truth for project metadata, `requires-python = ">=3.12,<3.13"` (or `">=3.12"`), runtime `dependencies`, and development dependencies under `[dependency-groups]` (`dev = [...]`, per PEP 735).
  - By default, `uv sync` and `uv run` install both runtime dependencies and the `dev` dependency group into `.venv/`.
  - *Source*: Astral `uv` Documentation — Projects & Dependencies (`https://docs.astral.sh/uv/concepts/projects/dependencies/`).
- **Lockfile & Reproducibility**:
  - `uv.lock` is a cross-platform lockfile managed exclusively by `uv` (never edited manually).
  - `uv sync --frozen` (or `uv sync --locked`) installs exact locked versions without modifying `uv.lock`, making it suitable for CI/CD and production builds.
  - *Source*: Astral `uv` Documentation — Syncing the environment (`https://docs.astral.sh/uv/concepts/projects/sync/`).
- **`src/` Layout Package Resolution**:
  - Using a standard `[build-system]` (e.g., `hatchling`) with `[tool.hatch.build.targets.wheel] packages = ["src/rfp_crew"]` ensures `uv sync` installs `rfp-response-crew` in editable mode into `.venv/`, allowing `uv run pytest` and `uv run streamlit run app.py` to resolve `rfp_crew` cleanly without `PYTHONPATH` workarounds.

## 2. Render Python Runtime & `uv` Deployment Readiness

- **Python Version Configuration on Render**:
  - Render supports `.python-version` in the repository root (as well as the `PYTHON_VERSION` environment variable, which takes precedence if set).
  - `.python-version` is the modern, standard approach and aligns directly with `uv python pin 3.12`. An outdated `runtime.txt` is unnecessary.
  - *Source*: Render Documentation — Setting your Python Version (`https://render.com/docs/python-version`).
- **Native `uv` Support on Render**:
  - Render automatically detects and enables `uv` when `uv.lock` and `pyproject.toml` are present at the repository root.
  - Optional `UV_VERSION` environment variable can pin the `uv` binary version on Render.
  - *Recommended Build Command*: `uv sync --locked` (or `uv sync --frozen --no-dev` for production-only installs).
  - *Source*: Render Documentation — Deploying Python with `uv` (`https://render.com/docs/python-uv`).
- **Streamlit Hosting Requirements on Render**:
  - Render routes external HTTP traffic to the port specified by the `$PORT` environment variable and expects the web process to bind to `0.0.0.0`.
  - Streamlit must be started in headless mode so it does not attempt to open a browser or prompt for email input.
  - *Recommended Start Command*:
    ```bash
    uv run --no-sync streamlit run app.py --server.address 0.0.0.0 --server.port $PORT --server.headless true
    ```
  - *Source*: Streamlit Documentation — Configuration & CLI flags (`https://docs.streamlit.io/develop/api-reference/cli/run`).
- **Environment Variables**:
  - Production secrets (`GOOGLE_API_KEY`, `CLOUDFLARE_API_TOKEN`, `DATABASE_URL`, `S3_*`, `LANGFUSE_*`, `SECRET_KEY`) will be configured in the Render dashboard environment settings and never committed to Git.

## 3. Code Quality & Testing Tooling

- **Ruff**: Configured directly in `pyproject.toml` under `[tool.ruff]` (`target-version = "py312"`, `line-length = 100`, lint rules `E`, `F`, `I`, `UP`, `B`).
- **pytest**: Configured in `pyproject.toml` under `[tool.pytest.ini_options]` (`testpaths = ["tests"]`).
- **GitHub Actions CI**: Uses `astral-sh/setup-uv` with `uv sync --frozen`, followed by `uv run ruff check .`, `uv run ruff format --check .`, and `uv run pytest`.
