"""A vocabulary keeps its target filters (set in the Auto-map settings); locked, they apply to the
AI suggest of mappers but not of admins."""

import pytest

from app.api.routes import mapping as mapping_routes
from tests.conftest import import_source_csv


def _vocab(client, headers, vid):
    return next(
        v for v in client.get("/api/source-vocabularies", headers=headers).json() if v["id"] == vid
    )


def test_filters_are_stored_and_only_admins_change_them(client, admin_headers, user_headers):
    client.post("/api/source-vocabularies", json={"id": 281, "name": "x"}, headers=admin_headers)
    v = _vocab(client, user_headers, 281)
    assert (v["target_domains"], v["target_vocabularies"]) == ([], [])
    assert (v["domain_mode"], v["filters_locked"]) == ("prefer", False)

    url = "/api/source-vocabularies/281"
    resp = client.patch(
        url,
        json={
            "target_domains": [" Procedure ", "Procedure", ""],
            "target_vocabularies": ["SNOMED"],
            "domain_mode": "restrict",
            "filters_locked": True,
        },
        headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    v = resp.json()
    assert v["target_domains"] == ["Procedure"] and v["target_vocabularies"] == ["SNOMED"]
    assert (v["domain_mode"], v["filters_locked"]) == ("restrict", True)
    # Seen by every user; a null leaves the setting as it is
    assert _vocab(client, user_headers, 281)["target_domains"] == ["Procedure"]
    kept = client.patch(
        url, json={"domain_mode": None, "target_domains": None}, headers=admin_headers
    )
    assert kept.json()["domain_mode"] == "restrict" and kept.json()["target_domains"] == [
        "Procedure"
    ]

    assert client.patch(url, json={"domain_mode": "some"}, headers=admin_headers).status_code == 422
    too_long = client.patch(url, json={"target_domains": ["x" * 21]}, headers=admin_headers)
    assert too_long.status_code == 422
    assert (
        client.patch(url, json={"filters_locked": False}, headers=user_headers).status_code == 403
    )
    client.delete(url, headers=admin_headers)


@pytest.fixture
def captured_state(monkeypatch):
    """The filters AI suggest hands to the pipeline."""
    seen: dict = {}
    real = mapping_routes.initial_state

    def spy(**kwargs):
        seen.update(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(mapping_routes, "initial_state", spy)
    return seen


def test_locked_filters_apply_to_mappers_ai_suggest(
    client,
    admin_headers,
    user_headers,
    embedded,
    fake_reranker,
    no_name_match,
    captured_state,
):
    import_source_csv(client, admin_headers, 282)
    url = "/api/source-vocabularies/282"
    client.patch(
        url,
        json={
            "target_domains": ["Drug"],
            "target_vocabularies": ["RxNorm"],
            "domain_mode": "restrict",
        },
        headers=admin_headers,
    )
    item = client.get(f"{url}/unmapped", headers=user_headers).json()["items"][0]
    body = {"domains": ["Condition"], "vocabularies": [], "domain_mode": "all"}

    def suggest(headers):
        captured_state.clear()
        resp = client.post(
            f"/api/source-concepts/{item['source_id']}/suggest", json=body, headers=headers
        )
        assert resp.status_code == 200, resp.text
        return (
            captured_state["domains"],
            captured_state["vocabularies"],
            captured_state["domain_mode"],
        )

    # Not locked: the request's filters ("all" drops the vocabularies)
    assert suggest(user_headers) == (["Condition"], [], "all")
    # Locked: the vocabulary's for a mapper, the request's for an admin
    client.patch(url, json={"filters_locked": True}, headers=admin_headers)
    assert suggest(user_headers) == (["Drug"], ["RxNorm"], "restrict")
    assert suggest(admin_headers) == (["Condition"], [], "all")
    client.delete(url, headers=admin_headers)
