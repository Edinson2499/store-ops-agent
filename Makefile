.PHONY: install seed chat eval test lint

install:
	pip install -e ".[dev]"

seed:
	opsagent seed

chat:
	opsagent chat

eval:
	opsagent eval --repeats 3

test:
	pytest -q

lint:
	ruff check .
