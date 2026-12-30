APP_PORT=8000
PROMETHEUS_IMAGE=$(shell grep -oE 'prom/prometheus:[^ ]+' infra/docker-compose.yml)

help:
	@echo "Available targets: up, down, migrate, up-observability, run, test, lint, check-alerts, worker, images."

up:
	docker compose -f infra/docker-compose.yml up -d --wait
up-observability:
	docker compose -f infra/docker-compose.yml --profile observability up -d --wait
down:
	docker compose -f infra/docker-compose.yml --profile "*" down
migrate:
	docker compose -f infra/docker-compose.yml up postgres -d --wait
	uv run  --directory backend alembic upgrade head
run:
	uv run --directory backend uvicorn app.main:app --host 127.0.0.1 --port $(APP_PORT)
test:
	uv run --directory backend pytest -q tests --cov
lint:
	uv run --directory backend ruff check .
	uv run --directory backend ruff format --check
	uv run --directory backend mypy app tests scripts
check-alerts:
	docker run --rm --network none -v "$(CURDIR)/infra/prometheus:/etc/prometheus:ro" --entrypoint promtool $(PROMETHEUS_IMAGE) check config /etc/prometheus/prometheus.yml
	docker run --rm --network none -v "$(CURDIR)/infra/prometheus:/etc/prometheus:ro" --entrypoint promtool $(PROMETHEUS_IMAGE) test rules /etc/prometheus/rules.test.yml
worker:
	uv run --directory backend python -m app.workers.worker
images:
	docker compose -f infra/docker-compose.yml up --build images
.PHONY: up up-observability down migrate run test lint check-alerts worker images
