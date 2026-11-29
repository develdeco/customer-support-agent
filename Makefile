# Targets from the brief: dev, test, eval, seed. Windows without make: see README "Run".
.PHONY: dev down seed test test-unit lint typecheck check-text eval redteam check web

dev:            ## build and start Postgres + API/web at http://localhost:8000
	docker compose up --build -d
	@echo "Open http://localhost:8000 (run 'make seed' once first)"

down:
	docker compose down

seed:           ## schema + commerce data + help-center index (inside the api container)
	docker compose run --rm api support-agent seed

test:           ## unit + integration tests (Testcontainers Postgres, fake chat model, no network)
	uv run pytest

test-unit:
	uv run pytest -m "not integration"

lint:
	uv run ruff check . && uv run ruff format --check .

typecheck:
	uv run pyright

eval:           ## full eval suite against the real models; needs ANTHROPIC_API_KEY in .env
	uv run python -m evals.run

redteam:        ## hostile-model safety run on every scripted safety case (no API key needed)
	uv run python -m evals.redteam

check-text:     ## no em dashes, home paths or real-looking emails in tracked files
	uv run python scripts/check_text.py

check: lint typecheck check-text test

web:
	cd web && npm ci && npm run build
