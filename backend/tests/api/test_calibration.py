"""Threshold calibration from review decisions and the priority order of the review queue."""

from sqlalchemy import text

from app.core.db import get_engine
from tests.conftest import import_source_csv

CSV = (
    b"source_value,source_concept_name,freq\n"
    b"C1,cal one,10\nC2,cal two,1\nC3,cal three,500\nC4,cal four,5\n"
)


def _suggest(rows, vocabulary_id=70):
    with get_engine().begin() as conn:
        for name, confidence, status, method in rows:
            conn.execute(
                text(
                    """
                    INSERT INTO mapping_suggestion (source_id, concept_id, confidence, method, status)
                    SELECT source_id, 203, :c, :m, :s FROM source_concepts
                    WHERE source_concept_name = :n AND source_vocabulary_id = :v
                    """
                ),
                {"n": name, "c": confidence, "s": status, "m": method, "v": vocabulary_id},
            )


def test_calibration_recommends_a_threshold(client, admin_headers, user_headers, loaded_vocabulary):
    import_source_csv(client, admin_headers, 70, CSV)
    _suggest(
        [
            ("cal one", 10, "accepted", "auto_code"),
            ("cal two", 9, "accepted", "auto_standard"),
            ("cal three", 8, "rejected", "auto_standard"),
            ("cal four", 7, "rejected", "auto_standard"),
        ]
    )
    url = "/api/suggestions/calibration"
    # The defaults (99 %, 100 decisions per level) recommend nothing from 4 decisions
    cal = client.get(url, params={"vocabulary_id": 70}, headers=user_headers).json()
    assert cal["target_precision"] == 0.99 and cal["min_sample"] == 100
    assert cal["decided"] == 4 and cal["recommended_threshold"] is None
    # With one decision per level judged alone, 9 is the lowest right in 95 %
    params = {"vocabulary_id": 70, "target_precision": 0.95, "min_sample": 1}
    cal = client.get(url, params=params, headers=user_headers).json()
    assert cal["recommended_threshold"] == 9
    # Needing 2 per level, no level has enough decisions of its own
    params["min_sample"] = 2
    cal = client.get(url, params=params, headers=user_headers).json()
    assert cal["recommended_threshold"] is None
    assert [lv["precision_at_or_above"] for lv in cal["levels"]] == [1.0, 1.0, 2 / 3, 0.5]
    methods = {m["method"]: m["precision"] for m in cal["methods"]}
    assert methods == {"auto_code": 1.0, "auto_standard": 1 / 3}


def test_priority_sort_puts_frequent_uncertain_terms_first(
    client, admin_headers, user_headers, loaded_vocabulary
):
    import_source_csv(client, admin_headers, 71, CSV.replace(b"cal", b"pri"))
    with get_engine().begin() as conn:
        for name, confidence in (
            ("pri one", 9),
            ("pri two", 6),
            ("pri three", 10),
            ("pri four", 2),
        ):
            conn.execute(
                text(
                    """
                    INSERT INTO mapping_suggestion (source_id, concept_id, confidence, method)
                    SELECT source_id, 203, :c, 'auto_standard' FROM source_concepts
                    WHERE source_concept_name = :n AND source_vocabulary_id = 71
                    """
                ),
                {"n": name, "c": confidence},
            )
    page = client.get(
        "/api/source-vocabularies/71/suggestions", params={"sort": "priority"}, headers=user_headers
    ).json()
    # freq x (11 - confidence): three 500x1, four 5x9, one 10x2, two 1x5
    assert [s["source_concept_name"] for s in page["items"]] == [
        "pri three",
        "pri four",
        "pri one",
        "pri two",
    ]


def _status(name):
    with get_engine().connect() as conn:
        return conn.execute(
            text(
                """
                SELECT ms.status, ms.prior_status FROM mapping_suggestion ms
                JOIN source_concepts sc USING (source_id)
                WHERE sc.source_concept_name = :n AND sc.source_vocabulary_id = 72
                """
            ),
            {"n": name},
        ).all()


def test_manual_mapping_decides_ai_picks(client, admin_headers, user_headers, loaded_vocabulary):
    """Terms mapped by hand count in calibration, including picks under the threshold; Undo
    (unmap) puts the picks back."""
    import_source_csv(client, admin_headers, 72, CSV.replace(b"cal", b"man"))
    _suggest_in = [
        ("man one", 6, "below_threshold"),  # mapped to the AI's concept -> accepted
        ("man two", 5, "below_threshold"),  # mapped to another concept -> rejected
        ("man three", 9, "pending"),  # overridden in Map -> rejected
    ]
    with get_engine().begin() as conn:
        for name, confidence, status in _suggest_in:
            conn.execute(
                text(
                    """
                    INSERT INTO mapping_suggestion (source_id, concept_id, confidence, method, status)
                    SELECT source_id, 203, :c, 'auto_standard', :s FROM source_concepts
                    WHERE source_concept_name = :n AND source_vocabulary_id = 72
                    """
                ),
                {"n": name, "c": confidence, "s": status},
            )
        ids = dict(
            conn.execute(
                text(
                    "SELECT source_concept_name, source_id FROM source_concepts"
                    " WHERE source_vocabulary_id = 72"
                )
            ).all()
        )

    def map_to(name, concept_id, replace=False):
        resp = client.post(
            "/api/mappings",
            json={"source_id": ids[name], "concept_ids": [concept_id], "replace": replace},
            headers=user_headers,
        )
        assert resp.status_code == 200, resp.text

    def calibration():
        return client.get(
            "/api/suggestions/calibration", params={"vocabulary_id": 72}, headers=user_headers
        ).json()

    map_to("man one", 203)
    map_to("man two", 201)
    map_to("man three", 201)
    assert _status("man one") == [("accepted", "below_threshold")]
    assert _status("man two") == [("rejected", "below_threshold")]
    assert _status("man three") == [("rejected", "pending")]
    cal = calibration()
    assert cal["decided"] == 3
    assert {lv["confidence"]: lv["accepted"] for lv in cal["levels"]} == {9: 0, 6: 1, 5: 0}

    # Mapped again to other concepts: the pick is decided again against the new mapping
    map_to("man one", 201, replace=True)
    assert _status("man one") == [("rejected", "below_threshold")]

    # Undo: the picks wait again and leave the calibration
    resp = client.post(
        "/api/mappings/unmap",
        json={"source_ids": [ids["man two"], ids["man three"]]},
        headers=user_headers,
    )
    assert resp.status_code == 200, resp.text
    assert _status("man two") == [("below_threshold", None)]
    assert _status("man three") == [("pending", None)]
    assert calibration()["decided"] == 1

    # Two pending picks decided by hand (an auto-map ran again in between): Undo brings back only
    # the newest, as there is one pending suggestion per term
    def add_pending(confidence):
        with get_engine().begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO mapping_suggestion (source_id, concept_id, confidence, method)"
                    " VALUES (:s, 203, :c, 'auto_standard')"
                ),
                {"s": ids["man four"], "c": confidence},
            )

    add_pending(7)
    map_to("man four", 203)
    add_pending(8)
    map_to("man four", 201, replace=True)
    assert sorted(_status("man four")) == [("rejected", "pending"), ("rejected", "pending")]
    resp = client.post(
        "/api/mappings/unmap", json={"source_ids": [ids["man four"]]}, headers=user_headers
    )
    assert resp.status_code == 200, resp.text
    assert _status("man four") == [("pending", None)]
    with get_engine().connect() as conn:
        assert (
            conn.execute(
                text("SELECT confidence FROM mapping_suggestion WHERE source_id = :s"),
                {"s": ids["man four"]},
            ).scalar_one()
            == 8
        )


def _source_ids(vocabulary_id):
    with get_engine().connect() as conn:
        return dict(
            conn.execute(
                text(
                    "SELECT source_concept_name, source_id FROM source_concepts"
                    " WHERE source_vocabulary_id = :v"
                ),
                {"v": vocabulary_id},
            ).all()
        )


def _picks(source_id):
    with get_engine().connect() as conn:
        return conn.execute(
            text(
                "SELECT status, prior_status, concept_id FROM mapping_suggestion"
                " WHERE source_id = :s ORDER BY id"
            ),
            {"s": source_id},
        ).all()


def _add_pick(source_id, concept_id, confidence, status="pending"):
    with get_engine().begin() as conn:
        conn.execute(
            text(
                "INSERT INTO mapping_suggestion (source_id, concept_id, confidence, method, status)"
                " VALUES (:s, :c, :conf, 'auto_standard', :st)"
            ),
            {"s": source_id, "c": concept_id, "conf": confidence, "st": status},
        )


def test_undo_does_not_restore_a_pick_to_a_deprecated_concept(
    client, admin_headers, user_headers, loaded_vocabulary
):
    import_source_csv(client, admin_headers, 73, CSV.replace(b"cal", b"dep"))
    ids = _source_ids(73)
    with get_engine().begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO concept (concept_id, concept_name, domain_id, vocabulary_id,
                    concept_class_id, standard_concept, concept_code, valid_start_date,
                    valid_end_date, invalid_reason)
                SELECT 990001, 'Review probe', domain_id, vocabulary_id, concept_class_id, 'S',
                       'probe-990001', valid_start_date, valid_end_date, NULL
                FROM concept WHERE concept_id = 203
                """
            )
        )
    try:
        _add_pick(ids["dep one"], 990001, 9)
        resp = client.post(
            "/api/mappings",
            json={"source_id": ids["dep one"], "concept_ids": [201]},
            headers=user_headers,
        )
        assert resp.status_code == 200, resp.text
        # A vocabulary release deprecates the picked concept
        with get_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE concept SET standard_concept = NULL, invalid_reason = 'D'"
                    " WHERE concept_id = 990001"
                )
            )
        client.post(
            "/api/mappings/unmap", json={"source_ids": [ids["dep one"]]}, headers=user_headers
        )
        assert _picks(ids["dep one"]) == []  # dropped, not back in Review
    finally:
        with get_engine().begin() as conn:
            conn.execute(text("DELETE FROM concept WHERE concept_id = 990001"))


def test_undo_after_review_accept_does_not_revive_a_superseded_pick(
    client, admin_headers, user_headers, loaded_vocabulary
):
    import_source_csv(client, admin_headers, 74, CSV.replace(b"cal", b"sup"))
    term = _source_ids(74)["sup one"]
    _add_pick(term, 203, 6)
    client.post(
        "/api/mappings", json={"source_id": term, "concept_ids": [201]}, headers=user_headers
    )
    assert _picks(term) == [("rejected", "pending", 203)]
    # The term is mapped again through Review: a newer pick is accepted
    _add_pick(term, 201, 9)
    with get_engine().connect() as conn:
        newer = conn.execute(
            text("SELECT id FROM mapping_suggestion WHERE source_id = :s AND status = 'pending'"),
            {"s": term},
        ).scalar_one()
    resp = client.post("/api/suggestions/accept", json={"ids": [newer]}, headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["count"] == 1
    # Undo of that mapping: the first, superseded pick stays decided
    client.post("/api/mappings/unmap", json={"source_ids": [term]}, headers=admin_headers)
    assert sorted(_picks(term)) == [("accepted", None, 201), ("rejected", "final", 203)]
    # The superseded hand decision is still mapping work, not review work, of its mapper
    activity = client.get("/api/source-vocabularies/74/activity", headers=user_headers).json()
    mapper = next(a for a in activity if a["username"] == "mapper")
    assert mapper["reviewed_total"] == 0


def test_manual_decisions_are_not_counted_as_review_work(
    client, admin_headers, user_headers, loaded_vocabulary
):
    import_source_csv(client, admin_headers, 75, CSV.replace(b"cal", b"act"))
    term = _source_ids(75)["act one"]
    _add_pick(term, 203, 9)
    _add_pick(term, 203, 5, status="below_threshold")
    client.post(
        "/api/mappings", json={"source_id": term, "concept_ids": [203]}, headers=user_headers
    )
    activity = client.get("/api/source-vocabularies/75/activity", headers=user_headers).json()
    row = next(a for a in activity if a["mapped_total"])
    assert row["mapped_total"] == 1 and row["reviewed_total"] == 0


def test_undo_keeps_an_older_pick_gone_when_the_newest_is_deprecated(
    client, admin_headers, user_headers, loaded_vocabulary
):
    """Two pending picks decided by hand (an auto-map ran in between): when the newest points
    to a deprecated concept, Undo brings back neither, not the older one instead."""
    import_source_csv(client, admin_headers, 76, CSV.replace(b"cal", b"old"))
    term = _source_ids(76)["old one"]
    with get_engine().begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO concept (concept_id, concept_name, domain_id, vocabulary_id,
                    concept_class_id, standard_concept, concept_code, valid_start_date,
                    valid_end_date, invalid_reason)
                SELECT 990002, 'Review probe 2', domain_id, vocabulary_id, concept_class_id, 'S',
                       'probe-990002', valid_start_date, valid_end_date, NULL
                FROM concept WHERE concept_id = 203
                """
            )
        )
    try:
        _add_pick(term, 203, 6)
        client.post(
            "/api/mappings", json={"source_id": term, "concept_ids": [201]}, headers=user_headers
        )
        _add_pick(term, 990002, 7)
        client.post(
            "/api/mappings",
            json={"source_id": term, "concept_ids": [201], "replace": True},
            headers=user_headers,
        )
        with get_engine().begin() as conn:
            conn.execute(
                text(
                    "UPDATE concept SET standard_concept = NULL, invalid_reason = 'D'"
                    " WHERE concept_id = 990002"
                )
            )
        client.post("/api/mappings/unmap", json={"source_ids": [term]}, headers=user_headers)
        assert _picks(term) == []
    finally:
        with get_engine().begin() as conn:
            conn.execute(text("DELETE FROM concept WHERE concept_id = 990002"))


def test_a_rejected_pick_stays_on_the_term_list(
    client, admin_headers, user_headers, loaded_vocabulary
):
    """Rejecting in Review sends the term back to the term list with the AI pick kept as a
    hint, marked rejected and by whom; a newer pick replaces it."""
    import_source_csv(client, admin_headers, 77, CSV.replace(b"cal", b"rej"))
    _suggest([("rej one", 9, "pending", "auto_standard")], vocabulary_id=77)
    queued = client.get("/api/source-vocabularies/77/suggestions", headers=user_headers).json()
    resp = client.post(
        "/api/suggestions/reject", json={"ids": [queued["items"][0]["id"]]}, headers=user_headers
    )
    assert resp.json()["count"] == 1

    unmapped = client.get("/api/source-vocabularies/77/unmapped", headers=user_headers).json()
    item = next(i for i in unmapped["items"] if i["source_concept_name"] == "rej one")
    assert item["suggestion_id"] is None  # back among the terms to map
    assert item["low_concept_id"] == 203 and item["low_confidence"] == 9
    assert item["low_status"] == "rejected" and item["low_rejected_by"] == "mapper"
    # The Map panel loads exactly that pick
    pick = client.get(
        "/api/source-vocabularies/77/suggestions",
        params={"status": "rejected", "suggestion_id": item["low_suggestion_id"]},
        headers=user_headers,
    ).json()
    assert pick["total"] == 1 and pick["items"][0]["decided_by"] == "mapper"

    # A later auto-mapping pick under "review from" is the newer hint
    _suggest([("rej one", 2, "below_threshold", "auto_standard")], vocabulary_id=77)
    unmapped = client.get("/api/source-vocabularies/77/unmapped", headers=user_headers).json()
    item = next(i for i in unmapped["items"] if i["source_concept_name"] == "rej one")
    assert item["low_status"] == "below_threshold" and item["low_confidence"] == 2
    assert item["low_rejected_by"] is None


def test_calibration_judges_each_level_on_its_own(
    client, admin_headers, user_headers, loaded_vocabulary
):
    """Many confident picks cannot carry a level with few or poor decisions of its own."""
    import_source_csv(client, admin_headers, 78, CSV.replace(b"cal", b"lvl"))

    def suggest(confidence, accepted, rejected=0):
        _suggest(
            [("lvl one", confidence, "accepted", "auto_standard")] * accepted
            + [("lvl one", confidence, "rejected", "auto_standard")] * rejected,
            vocabulary_id=78,
        )

    url = "/api/suggestions/calibration"
    params = {"vocabulary_id": 78, "target_precision": 0.95, "min_sample": 4}

    def recommended():
        return client.get(url, params=params, headers=user_headers).json()["recommended_threshold"]

    # Many right at 8, one at 5: 5 has too few decisions of its own
    suggest(8, 30)
    suggest(5, 1)
    assert recommended() == 8
    # Enough at 5, but 1 in 4 wrong: overall still above 95 %, yet 5 is not recommended
    suggest(5, 2, rejected=1)
    assert recommended() == 8
    # 6 qualifies on its own; 7 has too few decisions and is judged with the other small levels
    suggest(6, 4)
    suggest(7, 1)
    assert recommended() == 6
    # A poor level above blocks everything under it
    suggest(9, 3, rejected=2)
    assert recommended() is None


def test_calibration_thin_levels_cannot_be_outweighed_lower_down(
    client, admin_headers, user_headers, loaded_vocabulary
):
    """A poor level with few decisions blocks every level under it, even when good thin levels
    further down would lift the group's share over the target."""
    import_source_csv(client, admin_headers, 79, CSV.replace(b"cal", b"thn"))
    url = "/api/suggestions/calibration"
    params = {"vocabulary_id": 79, "target_precision": 0.99, "min_sample": 100}
    # No full level sits right under 9: the thin group 9 + 7 would be 99 of 100 at level 4
    rows = (
        [("thn one", 9, "rejected", "auto_standard")]
        + [("thn one", 7, "accepted", "auto_standard")] * 99
        + [("thn one", 4, "accepted", "auto_standard")] * 100
    )
    _suggest(rows, vocabulary_id=79)
    cal = client.get(url, params=params, headers=user_headers).json()
    # (pooled with 7 at level 4 it would be 99 of 100, exactly the target)
    assert cal["recommended_threshold"] is None
