# Contributing to CampusBridge

Thank you for contributing. Follow the workflow and verification steps below.

## Local Setup

1. Create a virtual environment and install dependencies:
   ```bash
   python -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Keep `requirements.txt` encoded as **UTF-8 without BOM** so Linux tooling and Docker builds work reliably.
3. Copy `.env.example` to `.env` and configure `SECRET_KEY` and MySQL settings.

## Docker Compose

```bash
docker compose up --build
```

All required secrets (`SECRET_KEY`, `DB_PASSWORD`) must be provided via your environment or `.env` file.

## Testing

- Unit tests (no MySQL required):
  ```bash
  python -m unittest discover -s tests -v
  ```
- Integration tests (creates disposable MySQL schemas):
  ```bash
  CAMPUSCONNECT_RUN_INTEGRATION=1 python -m unittest discover -s tests -v
  ```
- Syntax check:
  ```bash
  python -m compileall -q .
  ```

## Security & Accessibility

- Preserve CSRF tokens, rate limits, upload path validation, and default browser security headers.
- Keep semantic landmarks, form labels, `aria-current="page"`, and the skip-to-content link intact in templates.
