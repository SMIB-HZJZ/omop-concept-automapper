"""A vocabulary has two thresholds: the confidence threshold ("accept from"), which auto-map and AI
suggest judge by, and "review from": a pick under the threshold waits in Review once "review from"
is at or under its confidence, and goes back when it is raised again."""

from app.api.routes import mapping as mapping_routes
from app.worker.tasks.automap import persist_outcome
from tests.conftest import import_source_csv

VID = 283
URL = f"/api/source-vocabularies/{VID}"


def _automap(client, headers, **body):
    payload = {"domains": ["Drug", "Condition"], "drug_specific": True, **body}
    resp = client.post(f"{URL}/automap", json=payload, headers=headers)
    assert resp.status_code == 202, resp.text
    return client.get(f"/api/tasks/{resp.json()['task_id']}", headers=headers).json()


def _review_from(client, headers, value):
    resp = client.patch(URL, json={"review_from": value}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp


def _waiting(client, headers):
    """(stats count, Review items, To do terms, In review terms, below-threshold items)."""
    stats = client.get(f"{URL}/stats", headers=headers).json()["pending_suggestions"]
    review = client.get(f"{URL}/suggestions", headers=headers).json()["items"]
    below = client.get(
        f"{URL}/suggestions", params={"status": "below_threshold"}, headers=headers
    ).json()["items"]
    todo = client.get(f"{URL}/unmapped", params={"view": "todo"}, headers=headers).json()["items"]
    suggested = client.get(f"{URL}/unmapped", params={"view": "suggested"}, headers=headers).json()[
        "items"
    ]
    return stats, review, todo, suggested, below


def test_threshold_is_stored_on_the_vocabulary(client, admin_headers, user_headers):
    client.post("/api/source-vocabularies", json={"id": 284, "name": "t"}, headers=admin_headers)
    url = "/api/source-vocabularies/284"
    vocab = next(
        v
        for v in client.get("/api/source-vocabularies", headers=user_headers).json()
        if v["id"] == 284
    )
    assert (vocab["confidence_threshold"], vocab["review_from"]) == (8, 5)
    resp = client.patch(url, json={"confidence_threshold": 6}, headers=admin_headers)
    assert resp.json()["confidence_threshold"] == 6
    for bad in (0, 11):
        assert (
            client.patch(url, json={"confidence_threshold": bad}, headers=admin_headers).status_code
            == 422
        )
    assert (
        client.patch(url, json={"confidence_threshold": 7}, headers=user_headers).status_code == 403
    )
    # "Review from" at most the threshold, also when only one of them changes
    assert client.patch(url, json={"review_from": 6}, headers=admin_headers).status_code == 200
    assert client.patch(url, json={"review_from": 7}, headers=admin_headers).status_code == 422
    assert (
        client.patch(url, json={"confidence_threshold": 5}, headers=admin_headers).status_code
        == 422
    )
    both = client.patch(
        url, json={"confidence_threshold": 5, "review_from": 4}, headers=admin_headers
    )
    assert (both.json()["confidence_threshold"], both.json()["review_from"]) == (5, 4)
    client.delete(url, headers=admin_headers)


def test_review_follows_the_threshold(
    client, admin_headers, user_headers, embedded, fake_reranker, no_name_match
):
    import_source_csv(client, admin_headers, VID)
    # Only accepted picks wait in Review at first
    _review_from(client, admin_headers, 8)
    fake_reranker.overrides = {"headache": 5, "essential hypertension": None}
    # Without a threshold in the request the run uses the vocabulary's (8)
    result = _automap(client, admin_headers)["result"]
    assert result["queued"] == 2 and result["below_threshold"] == 1

    stats, review, todo, suggested, below = _waiting(client, user_headers)
    assert stats == 2 and len(review) == 2 and len(suggested) == 2
    assert [b["confidence"] for b in below] == [5]
    headache = below[0]["source_id"]
    assert headache in {t["source_id"] for t in todo}

    # Lowered to its confidence: the headache pick waits in Review like the others
    _review_from(client, admin_headers, 5)
    stats, review, todo, suggested, below = _waiting(client, user_headers)
    assert stats == 3 and below == []
    item = next(r for r in review if r["source_id"] == headache)
    assert item["status"] == "pending" and item["confidence"] == 5
    assert headache not in {t["source_id"] for t in todo}
    assert headache in {t["source_id"] for t in suggested}
    # A new run leaves it alone (it waits in Review); only the term without a match is tried again
    assert _automap(client, admin_headers)["result"]["processed"] == 1
    assert _waiting(client, user_headers)[0] == 3

    # A run that selected the term before the threshold was lowered does not touch the pick a
    # reviewer may have open: neither replaced by a new below-threshold pick nor by a queued one
    # (a new below-threshold pick, a queued one, or no pick at all)
    cases = [
        (4, "rejected"),
        (9, "accepted"),
        (None, "no_match"),
    ]
    for confidence, outcome in cases:
        stored = persist_outcome(
            {
                "source_id": headache,
                "selected": {"concept_id": 2} if confidence else None,
                "confidence": confidence,
                "outcome": outcome,
            },
            pipeline="automap",
            domains=[],
            task_id=None,
            user_id=None,
        )
        assert stored == "skipped"
    again = next(
        r
        for r in client.get(f"{URL}/suggestions", headers=user_headers).json()["items"]
        if r["source_id"] == headache
    )
    assert (again["id"], again["concept_id"], again["confidence"]) == (
        item["id"],
        item["concept_id"],
        5,
    )

    # Raised again: back under the threshold, nothing was moved
    _review_from(client, admin_headers, 6)
    stats, review, todo, suggested, below = _waiting(client, user_headers)
    assert stats == 2 and [b["source_id"] for b in below] == [headache]
    assert headache in {t["source_id"] for t in todo}

    # Accepting it while it waits maps the term and records the decision for calibration
    _review_from(client, admin_headers, 5)
    resp = client.post("/api/suggestions/accept", json={"ids": [item["id"]]}, headers=user_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["count"] == 1
    stats, review, todo, suggested, below = _waiting(client, user_headers)
    assert stats == 2 and below == []
    accepted = client.get(
        f"{URL}/suggestions", params={"status": "accepted"}, headers=user_headers
    ).json()["items"]
    assert [a["source_id"] for a in accepted] == [headache]

    # Bulk reject by confidence takes only what waits at that level
    resp = client.post(
        "/api/suggestions/reject",
        json={"vocabulary_id": VID, "min_confidence": 9},
        headers=user_headers,
    )
    assert resp.json()["count"] == 2
    assert _waiting(client, user_headers)[0] == 0
    client.delete(URL, headers=admin_headers)


def test_ai_suggest_uses_the_vocabulary_threshold(
    client, admin_headers, user_headers, embedded, fake_reranker, no_name_match, monkeypatch
):
    import_source_csv(client, admin_headers, 285)
    url = "/api/source-vocabularies/285"
    client.patch(url, json={"confidence_threshold": 6}, headers=admin_headers)
    seen: dict = {}
    real = mapping_routes.initial_state

    def spy(**kwargs):
        seen.update(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(mapping_routes, "initial_state", spy)
    item = client.get(f"{url}/unmapped", headers=user_headers).json()["items"][0]

    def threshold(headers, **body):
        resp = client.post(
            f"/api/source-concepts/{item['source_id']}/suggest",
            json={"domains": ["Drug"], **body},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        return seen["threshold"]

    assert threshold(user_headers) == 6
    assert threshold(user_headers, threshold=9) == 6  # a mapper cannot ask for another
    assert threshold(admin_headers, threshold=9) == 9
    assert threshold(admin_headers) == 6
    client.delete(url, headers=admin_headers)


def test_a_new_below_threshold_pick_gets_a_new_id(
    client, admin_headers, user_headers, embedded, fake_reranker, no_name_match
):
    """A Review page still showing the earlier pick (from a lower threshold) cannot accept the
    new one by the old id."""
    import_source_csv(client, admin_headers, 286)
    url = "/api/source-vocabularies/286"
    client.patch(url, json={"review_from": 8}, headers=admin_headers)

    def below():
        return client.get(
            f"{url}/suggestions", params={"status": "below_threshold"}, headers=user_headers
        ).json()["items"]

    def run():
        resp = client.post(
            f"{url}/automap",
            json={"domains": ["Drug", "Condition"], "drug_specific": True},
            headers=admin_headers,
        )
        assert resp.status_code == 202, resp.text

    fake_reranker.overrides = {"headache": 5, "essential hypertension": None}
    run()
    [first] = below()
    fake_reranker.overrides = {"headache": 4, "essential hypertension": None}
    run()
    [second] = below()
    assert second["confidence"] == 4 and second["id"] != first["id"]
    client.patch(url, json={"review_from": 4}, headers=admin_headers)
    stale = client.post(
        "/api/suggestions/accept", json={"ids": [first["id"]]}, headers=user_headers
    )
    assert stale.json()["count"] == 0
    client.delete(url, headers=admin_headers)


def test_rerun_replaces_picks_waiting_in_review(
    client, admin_headers, user_headers, embedded, fake_reranker, no_name_match
):
    """A re-run of the terms in Review replaces their picks without rejecting them; a term the
    run finds nothing for keeps its pick."""
    import_source_csv(client, admin_headers, 287)
    url = "/api/source-vocabularies/287"

    def run(**body):
        resp = client.post(
            f"{url}/automap",
            json={"domains": ["Drug", "Condition"], "drug_specific": True, **body},
            headers=admin_headers,
        )
        assert resp.status_code == 202, resp.text
        return client.get(f"/api/tasks/{resp.json()['task_id']}", headers=admin_headers).json()

    def waiting():
        items = client.get(f"{url}/suggestions", headers=user_headers).json()["items"]
        return {i["source_concept_name"]: (i["id"], i["confidence"]) for i in items}

    fake_reranker.overrides = {"headache": 5, "essential hypertension": None}
    run()
    before = waiting()  # review from 5: the headache pick waits too
    assert set(before) == {"metformin 500 mg tableta", "type 2 diabetes", "headache"}

    # Without the option the waiting terms are left alone
    assert run()["result"]["processed"] == 1  # only the term without a match

    fake_reranker.overrides = {
        "headache": 6,
        "type 2 diabetes": None,  # nothing this time: keeps its pick
        "essential hypertension": None,
    }
    result = run(rerun_review=True)["result"]
    assert result["rerun_review"] is True and result["processed"] == 4
    after = waiting()
    assert after["headache"][1] == 6 and after["headache"][0] != before["headache"][0]
    assert after["metformin 500 mg tableta"][0] != before["metformin 500 mg tableta"][0]
    assert after["type 2 diabetes"] == before["type 2 diabetes"]
    # The new judgement wins, also when weaker: a waiting pick replaced by one under "review
    # from" leaves Review and is a hint in the term list
    fake_reranker.overrides = {"metformin 500 mg tableta": 3, "type 2 diabetes": None}
    run(rerun_review=True)
    assert "metformin 500 mg tableta" not in waiting()
    hints = client.get(
        f"{url}/suggestions", params={"status": "below_threshold"}, headers=user_headers
    ).json()["items"]
    assert [(h["source_concept_name"], h["confidence"]) for h in hints] == [
        ("metformin 500 mg tableta", 3)
    ]
    # Replaced picks were dropped, not rejected: calibration does not count them
    rejected = client.get(
        f"{url}/suggestions", params={"status": "rejected"}, headers=user_headers
    ).json()
    assert rejected["total"] == 0
    client.delete(url, headers=admin_headers)
