.PHONY: test lint format docker-up docker-down

test:
	cd server && pytest tests/ -v --tb=short --cov=src --cov-report=term-missing

lint:
	cd server && ruff check src/ tests/
	cd server && black --check src/ tests/

format:
	cd server && ruff check --fix src/ tests/
	cd server && black src/ tests/

docker-up:
	docker compose up -d --build

# Preserve volumes by default. Volume deletion requires a separately reviewed command.
docker-down:
	docker compose down
