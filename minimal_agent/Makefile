.PHONY: format lint lint-fix test test-postgres

# Format code using Ruff
format:
	uv run ruff format .

# Lint code using Ruff
lint:
	uv run ruff check .

# Automatically fix linting issues using Ruff
lint-fix:
	uv run ruff check --fix .

# Run the test suite
test:
	uv run pytest

# Run the Postgres tests on a database in Docker (compose.yaml). `make test`
# skips them unless MINIMAL_AGENT_TEST_DATABASE_URL is set.
test-postgres:
	docker compose up -d --wait postgres
	MINIMAL_AGENT_TEST_DATABASE_URL=postgresql://test:test@localhost:54329/agents uv run pytest tests/postgres
