"""Verify & publish: sorting and filtering the mapped list, and a term's mapping details."""

from datetime import datetime

from sqlalchemy import text

from app.core.db import session_scope
from tests.conftest import import_source_csv

VID = 241
URL = f"/api/source-vocabularies/{VID}/mapped"


def _setup(client, admin_headers, user_headers, vid: int = VID) -> dict[str, int]:
    # A comes mapped with the import file (no audit record), B is mapped by hand, C by Review
    import_source_csv(
        client,
        admin_headers,
        vid,
        content=b"source_value,source_concept_name,freq,concept_id\n"
        b"A,alpha,5,201\nB,beta,50,\nC,gamma,500,\n",
    )
    with session_scope() as session:
        ids = dict(
            session.execute(
                text(
                    "SELECT source_value, source_id FROM source_concepts "
                    "WHERE source_vocabulary_id = :v"
                ),
                {"v": vid},
            ).all()
        )
        pick = session.execute(
            text(
                """
                INSERT INTO mapping_suggestion
                    (source_id, concept_id, confidence, method, pipeline, rationale, decision_path)
                VALUES (:s, 203, 9, 'auto_standard', 'standard', 'Same meaning', 'AI pick 9')
                RETURNING id
                """
            ),
            {"s": ids["C"]},
        ).scalar_one()
        session.commit()
    mapped = client.post(
        "/api/mappings", json={"source_id": ids["B"], "concept_ids": [202]}, headers=admin_headers
    )
    assert mapped.status_code == 200, mapped.text
    accepted = client.post("/api/suggestions/accept", json={"ids": [pick]}, headers=user_headers)
    assert accepted.json()["count"] == 1
    return ids


def _values(client, headers, **params) -> list[str]:
    resp = client.get(URL, params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return [r["source_value"] for r in resp.json()["items"]]


def test_mapped_list_sorts_and_filters(client, admin_headers, user_headers, loaded_vocabulary):
    _setup(client, admin_headers, user_headers)
    h = user_headers
    assert _values(client, h) == ["C", "B", "A"]  # by frequency, highest first
    assert _values(client, h, sort="source_value", order="asc") == ["A", "B", "C"]
    assert _values(client, h, sort="source_value", order="desc") == ["C", "B", "A"]
    # Rows without a value come last in both directions
    assert _values(client, h, sort="method", order="asc") == ["C", "B", "A"]
    # Neither A nor B has a confidence: they keep the term order
    assert _values(client, h, sort="confidence", order="desc") == ["C", "A", "B"]

    rows = {r["source_value"]: r for r in client.get(URL, headers=h).json()["items"]}
    assert (rows["A"]["method"], rows["A"]["confidence"]) == (None, None)
    assert (rows["B"]["method"], rows["B"]["mapped_by"]) == ("manual", "admin")
    assert (rows["C"]["method"], rows["C"]["confidence"], rows["C"]["mapped_by"]) == (
        "auto_standard",
        9.0,
        "mapper",
    )

    assert _values(client, h, method="__none__") == ["A"]
    assert _values(client, h, method="manual") == ["B"]
    assert _values(client, h, mapped_by="mapper") == ["C"]
    assert _values(client, h, match_type="exact", method="auto_standard") == []
    assert _values(client, h, domain=rows["C"]["domain_id"], method="auto_standard") == ["C"]
    assert client.get(URL, params={"sort": "concept_id; DROP"}, headers=h).status_code == 422

    facets = client.get(f"{URL}/facets", headers=h).json()
    assert {f["value"]: f["count"] for f in facets["methods"]} == {
        "auto_standard": 1,
        "manual": 1,
        None: 1,
    }
    assert {f["value"] for f in facets["mapped_by"]} == {"admin", "mapper"}


def test_mapping_details_show_how_a_term_was_mapped(
    client, admin_headers, user_headers, loaded_vocabulary
):
    ids = _setup(client, admin_headers, user_headers, vid=242)
    url = "/api/source-concepts/{}/mapping-details"
    details = client.get(url.format(ids["C"]), headers=user_headers).json()
    assert details["term"]["source_value"] == "C"
    assert [c["concept_id"] for c in details["concepts"]] == [203]
    assert details["concepts"][0]["mapped_by"] == "mapper"
    [pick] = details["suggestions"]
    assert (pick["status"], pick["confidence"], pick["decision_path"], pick["decided_by"]) == (
        "accepted",
        9,
        "AI pick 9",
        "mapper",
    )
    [audit] = details["history"]
    # The audit time comes with its zone, and the decision and the mapping it made share it
    written, decided = (
        datetime.fromisoformat(audit["created_at"]),
        datetime.fromisoformat(pick["decided_at"]),
    )
    assert written.tzinfo is not None and written == decided
    assert (audit["method"], audit["confidence"], audit["created_by"]) == (
        "auto_standard",
        9.0,
        "mapper",
    )

    imported = client.get(url.format(ids["A"]), headers=user_headers).json()
    assert imported["history"] == [] and imported["suggestions"] == []
    assert client.get(url.format(999_999_999), headers=user_headers).status_code == 404


def test_unmapping_shows_in_the_history(client, admin_headers, user_headers, loaded_vocabulary):
    vid = 243
    ids = _setup(client, admin_headers, user_headers, vid=vid)
    b = ids["B"]
    unmapped = client.post("/api/mappings/unmap", json={"source_ids": [b]}, headers=admin_headers)
    assert unmapped.json()["count"] == 1
    again = client.post(
        "/api/mappings", json={"source_id": b, "concept_ids": [201]}, headers=admin_headers
    )
    assert again.status_code == 200, again.text

    details = client.get(f"/api/source-concepts/{b}/mapping-details", headers=user_headers).json()
    steps = [(h["method"], h["concept_id"], h["created_by"]) for h in details["history"]]
    assert steps == [("manual", 202, "admin"), ("unmapped", 202, "admin"), ("manual", 201, "admin")]
    # Re-mapping to other concepts records the one it drops
    replaced = client.post(
        "/api/mappings",
        json={"source_id": b, "concept_ids": [203], "replace": True},
        headers=admin_headers,
    )
    assert replaced.status_code == 200, replaced.text
    details = client.get(f"/api/source-concepts/{b}/mapping-details", headers=user_headers).json()
    assert [(h["method"], h["concept_id"]) for h in details["history"][3:]] == [
        ("unmapped", 201),
        ("manual", 203),
    ]
    # The How column names what made the current mapping, not the unmapping
    rows = client.get(f"/api/source-vocabularies/{vid}/mapped", headers=user_headers).json()
    assert {r["source_value"]: r["method"] for r in rows["items"]}["B"] == "manual"
