"""Smoke tests: the project layout and config are wired correctly."""

import json

from agent import config


def test_supplied_data_present():
    docs = sorted(config.CORPUS_DIR.glob("POL-*.md"))
    assert len(docs) == 12
    accounts = json.loads(config.ACCOUNTS_PATH.read_text(encoding="utf-8"))
    assert len(accounts) == 10


def test_prompt_version_tag_tracks_content():
    text, tag = config.load_prompt("v1")
    assert text.strip()
    version, digest = tag.split("@")
    assert version == "v1" and len(digest) == 8


def test_pricing_covers_every_configured_model():
    for models in config.MODELS.values():
        assert set(models) <= config.PRICING.keys()


def test_queues_match_routing_policy():
    policy = (config.CORPUS_DIR / "POL-SVC-006_service_request_routing.md").read_text(encoding="utf-8")
    for queue in config.QUEUES:
        assert queue in policy
