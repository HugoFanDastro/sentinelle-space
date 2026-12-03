"""Tests for the LL2 launch client."""

from unittest.mock import Mock

import pytest

from .ll2_client import fetch_launches, parse_launches


def test_parse_launches_normalizes_nested_ll2_record():
    payload = {
        "results": [{
            "id": "launch-1",
            "name": "Demo Flight",
            "net": "2026-10-01T12:00:00Z",
            "status": {"name": "Go"},
            "launch_service_provider": {"name": "Example Provider"},
            "rocket": {"configuration": {"full_name": "Example Rocket"}},
            "pad": {"name": "Pad 1", "location": {"name": "Spaceport"}},
            "mission": {"description": "A demo mission"},
            "url": "https://example.test/launch-1",
        }]
    }
    assert parse_launches(payload) == [{
        "id": "launch-1", "name": "Demo Flight", "net": "2026-10-01T12:00:00Z",
        "status": "Go", "provider": "Example Provider", "rocket": "Example Rocket",
        "pad": "Pad 1", "location": "Spaceport", "image": None,
        "url": "https://example.test/launch-1", "description": "A demo mission",
    }]


def test_fetch_launches_requests_json_and_passes_query():
    session = Mock()
    response = Mock()
    response.json.return_value = {"results": [{"id": "x", "name": "Launch X"}]}
    session.get.return_value = response

    launches = fetch_launches(limit=3, ordering="net", session=session)

    session.get.assert_called_once_with(
        "https://lldev.thespacedevs.com/api/2.0.0/launches/",
        params={"limit": 3, "ordering": "net"},
        timeout=15,
    )
    response.raise_for_status.assert_called_once_with()
    assert launches[0]["id"] == "x"


def test_parse_launches_rejects_invalid_results():
    with pytest.raises(ValueError, match="results.*list"):
        parse_launches({"results": {}})
