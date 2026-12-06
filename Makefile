.PHONY: install deps migrate dev lint fmt test eval eval-quick docker up down tf-validate ci

install:      ## install deps
	uv sync
deps:         ## start Postgres, Redis and local S3 for local dev
	docker compose up -d postgres redis s3 s3-init
migrate:      ## apply database migrations
	uv run alembic upgrade head
dev:          ## run locally with reload
	uv run uvicorn app.main:app --reload --port 8000
lint:
	uv run ruff check . && uv run ruff format --check .
fmt:
	uv run ruff format . && uv run ruff check . --fix
test:
	uv run pytest
eval:         ## full eval suite with quality gates (needs an API key)
	uv run python -m evals.run
eval-quick:   ## 6-case smoke eval
	uv run python -m evals.run --limit 6 --no-gate
docker:
	docker build -t seniorops-ai:local .
up:
	docker compose up --build
down:
	docker compose down
tf-validate:
	cd infra/terraform && terraform fmt -check -recursive && terraform init -backend=false -input=false && terraform validate
ci: lint test
