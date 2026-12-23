# Demo

From a checkout:

```bash
uv sync --locked --all-extras
uv run uvicorn api.main:app --reload
```

| What | Where |
| --- | --- |
| Health | http://localhost:8000/health |
| Interactive API document | http://localhost:8000/docs |
| OpenAPI document | http://localhost:8000/openapi.json |

`GET /health` returns `{"status":"ok","version":"<installed>"}`. That version is the installed `ferroguard` distribution. Maturin reads it from `Cargo.toml`. It is not hard-coded in `api/main.py`. FastAPI builds the OpenAPI document from the route functions. The demo does not call an LLM. `POST /guard/full` uses `simulated_llm_response` when you send one, and otherwise echoes a stub that quotes the sanitised prompt.

This demo has no authentication. Do not expose it as a public service. Per-caller store limits use the direct socket client IP. `X-Forwarded-For` is ignored unless the socket peer is an explicitly configured trusted proxy.

```bash
curl -s -X POST http://localhost:8000/guard/input \
  -H 'Content-Type: application/json' \
  -d '{"text": "Mail a@b.co about the notes."}'
```

The image in `Dockerfile` builds a wheel on `python:3.14-slim`, installs that wheel plus FastAPI and `uvicorn[standard]>=0.54.0,<1.0`, and serves `api.main:app` on port 8000 as the non-root user `appuser`. The Python and uv image references include a digest. Dependabot's weekly `docker` group opens a pull request when those digests move, and it ignores Python image tags `3.15` and newer. The Rust channel stays `stable`. The image downloads rustup-init `1.29.3` and checks its SHA256 before running it. Refreshing that installer means changing `RUSTUP_VERSION` and both architecture checksums in the same edit. Dependabot does not change those checksums. The image does not load `.env-template`.

```bash
docker build -t llm-guardrails .
docker run --rm -p 8000:8000 llm-guardrails
curl -s http://localhost:8000/health
```

`/guard/input` stores a non-empty placeholder map in this process: at most 1024 maps, 262144 UTF-8 bytes in total, 65536 bytes for one map, and 64 maps for one caller. Expired maps are dropped first. A caller over that per-caller cap loses that caller's oldest map. Other callers stay put. A map that still does not fit is `503`. A missing or evicted id is `404`. PyPI publishing stays in the release workflow. It is not a separate tag workflow.

Source and packages:

- [GitHub repository](https://github.com/melroyanthony/llm-guardrails)
- [ferroguard on PyPI](https://pypi.org/project/ferroguard/)
- [Guards](guides/guards.md)
- [Limits](guides/limits.md)
