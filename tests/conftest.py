"""Tests marked `network` need public APIs; they run only with DISPROT_CURATION_NETWORK_TESTS=1."""

import os

import pytest


def pytest_collection_modifyitems(config, items):
    if os.environ.get("DISPROT_CURATION_NETWORK_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="needs the network; set DISPROT_CURATION_NETWORK_TESTS=1")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)
