"""Review queue (I2): pending auto-map suggestions that a user accepts or rejects."""

import math

from sqlalchemy import text
from sqlmodel import Session

from app.services import mapping

SORTS = {
    "confidence_desc": "ms.confidence DESC, sc.freq DESC NULLS LAST",
    "confidence_asc": "ms.confidence ASC, sc.freq DESC NULLS LAST",
    "freq_desc": "sc.freq DESC NULLS LAST, ms.confidence DESC",
    "newest": "ms.created_at DESC, ms.id DESC",
    # Most patient records affected by the least certain decisions first
    "priority": "COALESCE(sc.freq, 1) * (11 - ms.confidence) DESC, sc.freq DESC NULLS LAST",
}


def list_suggestions(
    session: Session,
    vocabulary_id: int,
    *,
    status: str = "pending",
    min_confidence: int | None = None,
    page: int = 1,
    per_page: int = 50,
    sort: str = "confidence_desc",
    source_id: int | None = None,
    suggestion_id: int | None = None,
) -> dict:
    # Waiting in Review and below the threshold follow the vocabulary's current threshold
    if status == "pending":
        where = f"sc.source_vocabulary_id = :v AND {mapping.in_review()}"
    elif status == "below_threshold":
        where = (
            "sc.source_vocabulary_id = :v AND ms.status = 'below_threshold'"
            f" AND NOT {mapping.in_review()}"
        )
    else:
        where = "sc.source_vocabulary_id = :v AND ms.status = :status"
    params: dict = {"v": vocabulary_id, "status": status}
    if source_id is not None:
        where += " AND ms.source_id = :sid"
        params["sid"] = source_id
    if suggestion_id is not None:
        where += " AND ms.id = :mid"
        params["mid"] = suggestion_id
    if min_confidence is not None:
        where += " AND ms.confidence >= :minc"
        params["minc"] = min_confidence
    total = session.execute(
        text(
            f"SELECT COUNT(*) FROM mapping_suggestion ms "
            f"JOIN source_concepts sc ON sc.source_id = ms.source_id WHERE {where}"
        ),
        params,
    ).scalar_one()
    pages = max(1, math.ceil(total / per_page))
    page = min(max(page, 1), pages)
    order = SORTS.get(sort, SORTS["confidence_desc"])
    rows = session.execute(
        text(
            f"""
            SELECT ms.id, ms.source_id, sc.source_value, sc.source_concept_name,
                   sc.source_description, sc.freq,
                   ms.concept_id, c.concept_name, c.domain_id, c.vocabulary_id, c.concept_class_id,
                   c.concept_code, ms.confidence, ms.method, ms.pipeline, ms.rationale, ms.match_type,
                   ms.decision_path,
                   ms.target_domains,
                   CASE WHEN {mapping.in_review()} THEN 'pending' ELSE ms.status END AS status,
                   ms.created_at, ms.decided_at,
                   u.username AS decided_by,
                   COALESCE((
                       SELECT json_agg(json_build_object(
                           'concept_id', x.concept_id, 'concept_name', x.concept_name,
                           'concept_class_id', x.concept_class_id) ORDER BY x.concept_id)
                       FROM concept x WHERE x.concept_id = ANY(ms.extra_concept_ids)
                   ), '[]') AS extra_concepts
            FROM mapping_suggestion ms
            JOIN source_concepts sc ON sc.source_id = ms.source_id
            JOIN concept c ON c.concept_id = ms.concept_id
            LEFT JOIN app_user u ON u.id = ms.decided_by
            WHERE {where}
            ORDER BY {order}
            LIMIT :limit OFFSET :offset
            """
        ),
        {**params, "limit": per_page, "offset": (page - 1) * per_page},
    ).mappings()
    return {
        "items": [dict(r) for r in rows],
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
    }


# Suggestions waiting in Review: pending, or below a threshold that was lowered since
_WAITING_FROM = (
    "FROM mapping_suggestion ms JOIN source_concepts sc ON sc.source_id = ms.source_id"
    f" WHERE {mapping.in_review()}"
)


def _select_pending(
    session: Session,
    ids: list[int] | None,
    vocabulary_id: int | None,
    min_confidence: int | None,
    only_sources: list[int] | None = None,
) -> list[dict]:
    """Suggestions waiting in Review, locked; with ``only_sources``, only those of these (locked)
    terms."""
    sql = f"SELECT ms.* {_WAITING_FROM}"
    if ids:
        sql += " AND ms.id = ANY(:ids)"
        params: dict = {"ids": ids}
    elif vocabulary_id is not None:
        sql += " AND sc.source_vocabulary_id = :v AND ms.confidence >= :minc"
        params = {"v": vocabulary_id, "minc": min_confidence or 0}
    else:
        return []
    if only_sources is not None:
        sql += " AND ms.source_id = ANY(:only)"
        params["only"] = only_sources
    return [dict(r) for r in session.execute(text(sql + " FOR UPDATE OF ms"), params).mappings()]


def _pending_sources(
    session: Session, ids: list[int] | None, vocabulary_id: int | None, min_confidence: int | None
) -> list[int]:
    """The terms of the waiting suggestions _select_pending will take (read without locks)."""
    sql = f"SELECT ms.source_id {_WAITING_FROM}"
    if ids:
        sql += " AND ms.id = ANY(:ids)"
        params: dict = {"ids": ids}
    elif vocabulary_id is not None:
        sql += " AND sc.source_vocabulary_id = :v AND ms.confidence >= :minc"
        params = {"v": vocabulary_id, "minc": min_confidence or 0}
    else:
        return []
    return list(session.execute(text(sql), params).scalars())


def accept(
    session: Session,
    *,
    user_id: int,
    ids: list[int] | None = None,
    vocabulary_id: int | None = None,
    min_confidence: int | None = None,
) -> int:
    # The terms (and their vocabularies) before the suggestion rows: see mapping.lock_terms
    sources = _pending_sources(session, ids, vocabulary_id, min_confidence)
    mapping.lock_terms(session, sources)
    # A suggestion that appeared meanwhile for another term waits for the next accept
    rows = _select_pending(session, ids, vocabulary_id, min_confidence, only_sources=sources)
    for row in rows:
        mapping.map_concepts(
            session,
            row["source_id"],
            [row["concept_id"], *(row.get("extra_concept_ids") or [])],
            method=row["method"],
            user_id=user_id,
            confidence=row["confidence"],
            target_domains=row["target_domains"],
            pipeline=row["pipeline"],
            task_id=row["task_id"],
            rationale=row["rationale"],
            match_type=row.get("match_type"),
            commit=False,
        )
        # map_concepts removed the pending row; keep a decided record instead
        session.execute(
            text(
                """
                INSERT INTO mapping_suggestion
                    (source_id, concept_id, extra_concept_ids, confidence, method, pipeline,
                     target_domains, rationale, task_id, match_type, decision_path, status,
                     decided_by, created_at, decided_at)
                VALUES (:source_id, :concept_id, :extra_concept_ids, :confidence, :method, :pipeline,
                        :target_domains, :rationale, :task_id, :match_type, :decision_path,
                        'accepted', :u, :created_at, now())
                """
            ),
            # now(): the transaction's time, as for the mapping's audit row, so the decision
            # and the mapping it made share one moment in the term's history
            {**row, "u": user_id},
        )
    session.commit()
    _invalidate(session, [r["source_id"] for r in rows])
    return len(rows)


def reject(
    session: Session,
    *,
    user_id: int,
    ids: list[int] | None = None,
    vocabulary_id: int | None = None,
    min_confidence: int | None = None,
) -> int:
    rows = _select_pending(session, ids, vocabulary_id, min_confidence)
    if rows:
        session.execute(
            text(
                "UPDATE mapping_suggestion SET status = 'rejected', decided_by = :u, decided_at = now() "
                "WHERE id = ANY(:ids)"
            ),
            {"u": user_id, "ids": [r["id"] for r in rows]},
        )
    session.commit()
    _invalidate(session, [r["source_id"] for r in rows])
    return len(rows)


def _invalidate(session: Session, source_ids: list[int]) -> None:
    for vocabulary_id in mapping.vocabulary_of_sources(session, source_ids):
        mapping.invalidate_vocabulary(vocabulary_id)


CALIBRATION_TARGET = 0.99
# Decisions a confidence level needs to be judged on its own
CALIBRATION_MIN_SAMPLE = 100


def calibration(
    session: Session,
    vocabulary_id: int | None,
    target_precision: float = CALIBRATION_TARGET,
    min_sample: int = CALIBRATION_MIN_SAMPLE,
) -> dict:
    """Precision of auto-map suggestions per confidence level, from review decisions.

    A suggestion counts as correct when it was accepted. The recommended threshold is the lowest
    confidence whose own accepted share, over at least ``min_sample`` decisions, is at least
    ``target_precision``, as is that of every level above it (see below)."""
    where = "ms.status IN ('accepted', 'rejected')"
    params: dict = {}
    if vocabulary_id is not None:
        where += " AND sc.source_vocabulary_id = :v"
        params["v"] = vocabulary_id
    rows = session.execute(
        text(
            f"""
            SELECT ms.confidence, ms.method,
                   COUNT(*) FILTER (WHERE ms.status = 'accepted') AS accepted,
                   COUNT(*) FILTER (WHERE ms.status = 'rejected') AS rejected
            FROM mapping_suggestion ms JOIN source_concepts sc ON sc.source_id = ms.source_id
            WHERE {where}
            GROUP BY ms.confidence, ms.method
            ORDER BY ms.confidence DESC, ms.method
            """
        ),
        params,
    ).mappings()
    levels: dict[int, dict] = {}
    methods: dict[str, dict] = {}
    for r in rows:
        level = levels.setdefault(
            r["confidence"], {"confidence": r["confidence"], "accepted": 0, "rejected": 0}
        )
        level["accepted"] += r["accepted"]
        level["rejected"] += r["rejected"]
        method = methods.setdefault(
            r["method"], {"method": r["method"], "accepted": 0, "rejected": 0}
        )
        method["accepted"] += r["accepted"]
        method["rejected"] += r["rejected"]
    # A level with enough decisions is judged on its own, so confident picks cannot carry a poor
    # one: the recommendation is the lowest level that has at least min_sample
    # decisions and meets the target, with every such level above it meeting it too. Levels with
    # fewer decisions are judged together and must meet the target as a group, checked at each
    # of them from the top: once the group misses it, nothing lower is recommended, so good thin
    # levels lower down cannot outweigh a poor one above them.
    recommended = None
    accepted = decided = 0
    few_accepted = few_decided = 0
    above_ok = True
    for confidence in sorted(levels, reverse=True):
        level = levels[confidence]
        n = level["accepted"] + level["rejected"]
        accepted += level["accepted"]
        decided += n
        level["precision_at_or_above"] = accepted / decided
        if n < min_sample:
            few_accepted += level["accepted"]
            few_decided += n
            if few_accepted / few_decided < target_precision:
                above_ok = False
            continue
        meets = level["accepted"] / n >= target_precision
        if meets and above_ok:
            recommended = confidence
        above_ok = above_ok and meets
    for m in methods.values():
        total = m["accepted"] + m["rejected"]
        m["precision"] = m["accepted"] / total if total else None
    return {
        "decided": sum(lv["accepted"] + lv["rejected"] for lv in levels.values()),
        "target_precision": target_precision,
        "min_sample": min_sample,
        "recommended_threshold": recommended,
        "levels": sorted(levels.values(), key=lambda lv: -lv["confidence"]),
        "methods": sorted(methods.values(), key=lambda m: m["method"]),
    }
