# grounded-card-agent

A card-servicing agent that answers customer questions using only a governed policy corpus and the customer's own account state. Every claim it makes is cited, and it refuses and routes the question to a human when the corpus does not cover it.

> Work in progress. Run instructions and the full README will be added as features land.

## Setup
Requires Python 3.11+ (built on 3.12).
```bash
python -m venv .venv
.venv/Scripts/activate          # Windows; on macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
cp .env.example .env            # then: `ant auth login`, or set ANTHROPIC_API_KEY in .env
pytest -q                       # offline tests, no API key needed
```

## Supplied data
`data/` holds the synthetic data supplied with the brief, unchanged. See [data/README_DATA.md](data/README_DATA.md).
