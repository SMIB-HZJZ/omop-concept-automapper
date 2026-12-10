"""Source vocabularies, mappings, statistics and the audit trail."""

import csv
import io
import math
from collections.abc import Iterator, Sequence
from decimal import Decimal

from sqlalchemy import text
from sqlmodel import Session

from app.core import cache
from app.core.db import session_scope
from app.models import SourceVocabulary
from app.services.atc7 import extract_atc7_codes_from_source


def vocab_ns(vocabulary_id: int) -> str:
    return f"mapping:{vocabulary_id}"


def invalidate_vocabulary(vocabulary_id: int | None = None) -> None:
    namespaces = ["vocabularies"]
    if vocabulary_id is not None:
        namespaces.append(vocab_ns(vocabulary_id))
    cache.invalidate(*namespaces)


def invalidate_all_mappings(session: Session) -> None:
    ids = session.execute(text("SELECT id FROM source_vocabulary")).scalars().all()
    invalidate_vocabulary()
    cache.invalidate(*(vocab_ns(i) for i in ids))


# --------------------------------------------------------------------------- vocabularies


@cache.cached("vocabularies")
def list_source_vocabularies(session: Session) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT v.id, v.name, v.description, v.is_drug, v.source_language, v.code_vocabularies,
                   v.created_at, v.locked, v.draft_note, v.target_domains, v.target_vocabularies,
                   v.domain_mode, v.filters_locked, v.confidence_threshold, v.review_from,
                   (SELECT MAX(number) FROM mapping_release r WHERE r.vocabulary_id = v.id)
                       AS latest_release,
                   COUNT(sc.source_id) AS concept_count,
                   COUNT(sc.source_id) FILTER (
                       WHERE EXISTS (SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)
                   ) AS mapped_count
            FROM source_vocabulary v
            LEFT JOIN source_concepts sc ON sc.source_vocabulary_id = v.id
            GROUP BY v.id
            ORDER BY v.id
            """
        )
    ).mappings()
    return [dict(r) for r in rows]


def create_vocabulary(
    session: Session,
    name: str,
    *,
    vocabulary_id: int | None = None,
    description: str | None = None,
    is_drug: bool = False,
    code_vocabularies: list[str] | None = None,
    source_language: str | None = None,
) -> SourceVocabulary:
    """Create a source vocabulary; without ``vocabulary_id`` it gets the next free id.

    The ids are small numbers people refer to (and that appear in the OMOP export), so they are
    allocated as max + 1 under a transaction lock rather than from a sequence."""
    if vocabulary_id is None:
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext('source_vocabulary_id'))"))
        vocabulary_id = session.execute(
            text("SELECT COALESCE(MAX(id), 0) + 1 FROM source_vocabulary")
        ).scalar_one()
    vocab = SourceVocabulary(
        id=vocabulary_id,
        name=name,
        description=description or None,
        is_drug=is_drug,
        code_vocabularies=list(code_vocabularies or []),
        source_language=source_language or None,
    )
    session.add(vocab)
    session.commit()
    session.refresh(vocab)
    invalidate_vocabulary(vocabulary_id)
    return vocab


def delete_vocabulary(session: Session, vocabulary_id: int) -> int:
    """Delete a source vocabulary with its concepts, mappings, audit rows, suggestions and
    releases (unlocked first: the lock trigger would refuse deleting its concepts)."""
    session.execute(
        text("UPDATE source_vocabulary SET locked = FALSE WHERE id = :v"), {"v": vocabulary_id}
    )
    deleted = session.execute(
        text("DELETE FROM source_concepts WHERE source_vocabulary_id = :v"), {"v": vocabulary_id}
    ).rowcount
    session.execute(text("DELETE FROM source_vocabulary WHERE id = :v"), {"v": vocabulary_id})
    session.commit()
    invalidate_vocabulary(vocabulary_id)
    return deleted


# --------------------------------------------------------------------------- reads


def in_review(ms: str = "ms", sc: str = "sc") -> str:
    """SQL condition: the suggestion row ``ms`` (of the term ``sc``) waits in Review.

    That is a pending pick (auto-map accepted it), or a pick under the threshold whose confidence
    reaches the vocabulary's current "review from", unless the term also has a pending one.
    Lowering "review from" thus sends earlier picks to Review, raising it takes them back; nothing
    is moved. A term has at most one pick of each kind, so at most one row matches."""
    return (
        f"({ms}.status = 'pending' OR ({ms}.status = 'below_threshold'"
        f" AND {ms}.confidence >= (SELECT tv.review_from FROM source_vocabulary tv"
        f" WHERE tv.id = {sc}.source_vocabulary_id)"
        f" AND NOT EXISTS (SELECT 1 FROM mapping_suggestion tp"
        f" WHERE tp.source_id = {ms}.source_id AND tp.status = 'pending')))"
    )


UNMAPPED_VIEWS = {
    # Default: what is left to do (flagged terms and terms waiting in Review are out of the way)
    "todo": "sc.flag IS NULL AND ms.id IS NULL",
    "suggested": "sc.flag IS NULL AND ms.id IS NOT NULL",
    "flagged": "sc.flag IS NOT NULL",
    "all": "TRUE",
}


def get_unmapped(
    session: Session,
    vocabulary_id: int,
    page: int,
    per_page: int,
    view: str = "todo",
    q: str | None = None,
) -> dict:
    where = (
        "sc.source_vocabulary_id = :v"
        " AND NOT EXISTS (SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)"
        f" AND {UNMAPPED_VIEWS.get(view, UNMAPPED_VIEWS['todo'])}"
    )
    params: dict = {"v": vocabulary_id}
    if q and q.strip():
        # lower() LIKE: served by the trigram indexes on both columns (migration 0018)
        where += " AND (lower(sc.source_concept_name) LIKE :q OR lower(sc.source_value) LIKE :q)"
        params["q"] = _search_params(q)["q"]
    joins = (
        "FROM source_concepts sc"
        f" LEFT JOIN mapping_suggestion ms ON ms.source_id = sc.source_id AND {in_review()}"
    )
    # The latest AI pick not waiting in Review: one under "review from", or one rejected in
    # Review (kept as a hint, marked rejected). Picks a manual mapping decided are not shown:
    # their term is mapped, or Undo has put the pick back
    low_join = (
        " LEFT JOIN LATERAL ("
        " SELECT l.id, l.concept_id, l.confidence, l.extra_concept_ids, l.status, l.decided_by"
        " FROM mapping_suggestion l"
        f" WHERE l.source_id = sc.source_id AND ((l.status = 'below_threshold' AND NOT {in_review('l')})"
        " OR (l.status = 'rejected' AND l.prior_status IS NULL))"
        " ORDER BY l.created_at DESC, l.id DESC LIMIT 1"
        " ) low ON TRUE"
        " LEFT JOIN concept lc ON lc.concept_id = low.concept_id"
        " LEFT JOIN app_user lu ON lu.id = low.decided_by"
    )
    total = session.execute(text(f"SELECT COUNT(*) {joins} WHERE {where}"), params).scalar_one()
    flagged = session.execute(
        text(
            """
            SELECT COUNT(*) FROM source_concepts sc
            WHERE sc.source_vocabulary_id = :v AND sc.flag IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)
            """
        ),
        {"v": vocabulary_id},
    ).scalar_one()
    todo = session.execute(
        text(
            f"""
            SELECT COUNT(*) {joins}
            WHERE sc.source_vocabulary_id = :v AND {UNMAPPED_VIEWS["todo"]}
              AND NOT EXISTS (SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)
            """
        ),
        {"v": vocabulary_id},
    ).scalar_one()
    pages = max(1, math.ceil(total / per_page))
    page = min(max(page, 1), pages)
    rows = session.execute(
        text(
            f"""
            SELECT sc.source_id, sc.source_value, sc.source_concept_name,
                   sc.source_vocabulary_id, sc.freq, 0 AS mapped_concepts,
                   ms.concept_id AS suggestion_concept_id, ms.confidence AS suggestion_confidence,
                   ms.id AS suggestion_id,
                   low.concept_id AS low_concept_id, lc.concept_name AS low_concept_name,
                   low.confidence AS low_confidence,
                   cardinality(low.extra_concept_ids) AS low_extra_count,
                   low.id AS low_suggestion_id, low.status AS low_status,
                   lu.username AS low_rejected_by,
                   sc.flag, sc.flag_note, sc.flagged_at, u.username AS flagged_by,
                   sc.drug_structure, sc.source_description
            {joins}{low_join}
            LEFT JOIN app_user u ON u.id = sc.flagged_by
            WHERE {where}
            ORDER BY sc.freq DESC NULLS LAST, sc.source_id
            LIMIT :limit OFFSET :offset
            """
        ),
        {**params, "limit": per_page, "offset": (page - 1) * per_page},
    ).mappings()
    items = []
    for r in rows:
        item = dict(r)
        item["atc7_codes"] = extract_atc7_codes_from_source(item["source_value"])
        items.append(item)
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
        "flagged": flagged,
        "todo": todo,
    }


def set_flag(
    session: Session, source_id: int, flag: str | None, note: str | None, user_id: int | None
) -> bool:
    """Flag a source term (or clear the flag with None). False when the term does not exist."""
    result = session.execute(
        text(
            """
            UPDATE source_concepts
            SET flag = :flag, flag_note = :note, flagged_by = :user,
                flagged_at = CASE WHEN CAST(:flag AS text) IS NULL THEN NULL ELSE now() END
            WHERE source_id = :id
            """
        ),
        {
            "flag": flag,
            "note": ((note or "").strip() or None) if flag else None,
            "user": user_id if flag else None,
            "id": source_id,
        },
    )
    session.commit()
    return result.rowcount > 0


def get_unmapped_concepts_for_automap(
    session: Session, vocabulary_id: int, limit: int | None = None, include_review: bool = False
) -> list[dict]:
    """Unmapped, unflagged terms, most frequent first; terms waiting in Review only with
    ``include_review`` (a re-run that replaces their picks)."""
    waiting = (
        ""
        if include_review
        else f"""AND NOT EXISTS (
                  SELECT 1 FROM mapping_suggestion ms
                  WHERE ms.source_id = sc.source_id AND {in_review()}
              )"""
    )
    rows = session.execute(
        text(
            f"""
            SELECT sc.source_id, sc.source_value, sc.source_concept_name, sc.freq, sc.drug_structure,
                   sc.source_description
            FROM source_concepts sc
            WHERE sc.source_vocabulary_id = :v AND sc.flag IS NULL
              AND NOT EXISTS (SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)
              {waiting}
            ORDER BY sc.freq DESC NULLS LAST, sc.source_id
            LIMIT :limit
            """
        ),
        {"v": vocabulary_id, "limit": limit},
    ).mappings()
    return [dict(r) for r in rows]


def get_source_concept(session: Session, source_id: int) -> dict | None:
    row = (
        session.execute(
            text(
                """
            SELECT sc.source_id, sc.source_value, sc.source_concept_name,
                   sc.source_vocabulary_id, sc.freq, v.is_drug, sc.drug_structure,
                   sc.source_description,
                   v.code_vocabularies, v.source_language, v.name AS vocabulary_name,
                   v.description AS vocabulary_description, v.target_domains,
                   v.target_vocabularies, v.domain_mode, v.filters_locked, v.confidence_threshold
            FROM source_concepts sc JOIN source_vocabulary v ON v.id = sc.source_vocabulary_id
            WHERE sc.source_id = :s
            """
            ),
            {"s": source_id},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


MAPPED_COLUMNS = [
    "source_id",
    "source_value",
    "source_concept_name",
    "concept_name",
    "concept_id",
    "domain_id",
    "freq",
    # After the Streamlit app's columns, so existing readers of the file keep working
    "match_type",
]


# NONE in a filter selects rows without a value (no match type, no user, no audit record); not
# an identifier, so it cannot collide with a real value (e.g. a user named "none")
NONE = "__none__"

_MAPPED_FROM = """
    FROM source_concepts sc
    JOIN source_standard_map ssm ON sc.source_id = ssm.source_id
    JOIN concept c ON ssm.concept_id = c.concept_id
    LEFT JOIN app_user u ON u.id = ssm.created_by
    LEFT JOIN app_user fu ON fu.id = sc.flagged_by
    -- How the mapping was made: the newest audit row for the pair that made it (none for a
    -- mapping that came with the import file)
    LEFT JOIN LATERAL (
        SELECT a.mapping_method, a.confidence_score FROM auto_mapping_audit a
        WHERE a.source_id = ssm.source_id AND a.concept_id = ssm.concept_id
          AND a.mapping_method NOT IN ('vocab_removed', 'unmapped')
        ORDER BY a.created_at DESC, a.audit_id DESC LIMIT 1
    ) au ON TRUE
    WHERE sc.source_vocabulary_id = :v
      AND (NOT CAST(:flagged AS boolean) OR sc.flag IS NOT NULL)
      AND (CAST(:q AS text) IS NULL
           OR lower(sc.source_value) LIKE :q OR lower(sc.source_concept_name) LIKE :q
           OR lower(c.concept_name) LIKE :q OR CAST(c.concept_id AS text) = :q_exact)
      AND (CAST(:domain AS text) IS NULL OR c.domain_id = :domain)
      AND (CAST(:match_type AS text) IS NULL
           OR (:match_type = '__none__' AND ssm.match_type IS NULL) OR ssm.match_type = :match_type)
      AND (CAST(:mapped_by AS text) IS NULL
           OR (:mapped_by = '__none__' AND u.username IS NULL) OR u.username = :mapped_by)
      AND (CAST(:method AS text) IS NULL
           OR (:method = '__none__' AND au.mapping_method IS NULL) OR au.mapping_method = :method)
"""
_MAPPED_SELECT = """
    SELECT sc.source_id, sc.source_value, sc.source_concept_name,
           c.concept_name, c.concept_id, c.domain_id, c.vocabulary_id, sc.freq,
           ssm.match_type, u.username AS mapped_by, ssm.created_at AS mapped_at,
           sc.flag, sc.flag_note, fu.username AS flagged_by, sc.flagged_at,
           au.mapping_method AS method, au.confidence_score AS confidence
"""
# Sort keys of the mapped list (API name: SQL expression)
MAPPED_SORTS = {
    "freq": "sc.freq",
    "source_value": "sc.source_value",
    "source_concept_name": "sc.source_concept_name",
    "concept_name": "c.concept_name",
    "concept_id": "c.concept_id",
    "domain_id": "c.domain_id",
    "match_type": "ssm.match_type",
    "mapped_by": "u.username",
    "mapped_at": "ssm.created_at",
    "method": "au.mapping_method",
    "confidence": "au.confidence_score",
}
_MAPPED_ORDER = " ORDER BY sc.freq DESC NULLS LAST, sc.source_id, c.concept_id"


def _mapped_order(sort: str, descending: bool) -> str:
    """ORDER BY for a whitelisted sort key; empty values last either way, then a stable order."""
    column = MAPPED_SORTS[sort]
    direction = "DESC" if descending else "ASC"
    return f" ORDER BY {column} {direction} NULLS LAST, sc.source_id, c.concept_id"


def _filter_params(
    domain: str | None = None,
    match_type: str | None = None,
    mapped_by: str | None = None,
    method: str | None = None,
) -> dict:
    return {
        "domain": domain or None,
        "match_type": match_type or None,
        "mapped_by": mapped_by or None,
        "method": method or None,
    }


def _search_params(q: str | None) -> dict:
    q = (q or "").strip()
    if not q:
        return {"q": None, "q_exact": None}
    escaped = q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    # A lower-case LIKE pattern (``%`` and ``_`` typed by the user match themselves)
    return {"q": f"%{escaped}%", "q_exact": q}


def get_mapped_page(
    session: Session,
    vocabulary_id: int,
    page: int,
    per_page: int,
    q: str | None = None,
    flagged: bool = False,
    *,
    sort: str = "freq",
    descending: bool = True,
    domain: str | None = None,
    match_type: str | None = None,
    mapped_by: str | None = None,
    method: str | None = None,
) -> dict:
    """One page of mapped rows (one row per source → standard concept pair); ``flagged``: only
    terms with a flag (e.g. a reviewer's question about the mapping). ``sort`` is a key of
    ``MAPPED_SORTS``; the filters take ``NONE`` for rows without the value."""
    params = {
        "v": vocabulary_id,
        "flagged": flagged,
        **_search_params(q),
        **_filter_params(domain, match_type, mapped_by, method),
    }
    total = session.execute(text("SELECT COUNT(*)" + _MAPPED_FROM), params).scalar_one()
    pages = max(1, math.ceil(total / per_page))
    page = min(max(page, 1), pages)
    order = _mapped_order(sort, descending)
    rows = session.execute(
        text(_MAPPED_SELECT + _MAPPED_FROM + order + " LIMIT :limit OFFSET :offset"),
        {**params, "limit": per_page, "offset": (page - 1) * per_page},
    ).mappings()
    return {
        "items": [_floats(dict(r)) for r in rows],
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
    }


def iter_mapped_csv(vocabulary_id: int) -> Iterator[str]:
    """CSV export with the same columns as the Streamlit app's download, streamed row by row.

    Uses its own session: the request's session may already be closed while the body streams."""
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer, fieldnames=MAPPED_COLUMNS, extrasaction="ignore", lineterminator="\n"
    )

    def flush() -> str:
        value = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return value

    writer.writeheader()
    yield flush()
    with session_scope() as session:
        result = session.execute(
            text(_MAPPED_SELECT + _MAPPED_FROM + _MAPPED_ORDER).execution_options(yield_per=5000),
            {"v": vocabulary_id, "flagged": False, **_search_params(None), **_filter_params()},
        ).mappings()
        for i, row in enumerate(result, 1):
            writer.writerow(row)
            if i % 5000 == 0:
                yield flush()
    yield flush()


@cache.cached(lambda session, vocabulary_id: vocab_ns(vocabulary_id))
def get_mapped_facets(session: Session, vocabulary_id: int) -> dict:
    """The values the mapped list can be filtered by, each with its number of mappings."""

    def counts(column: str) -> list[dict]:
        rows = session.execute(
            text(
                f"SELECT {column} AS value, COUNT(*) AS count"
                + _MAPPED_FROM
                + " GROUP BY 1 ORDER BY 2 DESC, 1 NULLS LAST"
            ),
            {"v": vocabulary_id, "flagged": False, **_search_params(None), **_filter_params()},
        ).mappings()
        return [dict(r) for r in rows]

    return {
        "domains": counts("c.domain_id"),
        "match_types": counts("ssm.match_type"),
        "mapped_by": counts("u.username"),
        "methods": counts("au.mapping_method"),
    }


def get_mapping_details(session: Session, source_id: int) -> dict | None:
    """Everything about how a term got its mapping: the term, its current concepts, the AI picks
    made for it (with their decisions) and the audit trail of mapping writes, oldest first."""
    term = (
        session.execute(
            text(
                """
                SELECT sc.source_id, sc.source_value, sc.source_concept_name,
                       sc.source_description, sc.freq, sc.source_vocabulary_id AS vocabulary_id,
                       v.name AS vocabulary_name, sc.flag, sc.flag_note,
                       fu.username AS flagged_by, sc.flagged_at
                FROM source_concepts sc
                JOIN source_vocabulary v ON v.id = sc.source_vocabulary_id
                LEFT JOIN app_user fu ON fu.id = sc.flagged_by
                WHERE sc.source_id = :s
                """
            ),
            {"s": source_id},
        )
        .mappings()
        .first()
    )
    if term is None:
        return None
    params = {"s": source_id}
    concepts = session.execute(
        text(
            """
            SELECT c.concept_id, c.concept_name, c.domain_id, c.vocabulary_id,
                   c.concept_class_id, c.concept_code, c.standard_concept, c.invalid_reason,
                   m.match_type, u.username AS mapped_by, m.created_at AS mapped_at
            FROM source_standard_map m JOIN concept c ON c.concept_id = m.concept_id
            LEFT JOIN app_user u ON u.id = m.created_by
            WHERE m.source_id = :s ORDER BY c.concept_id
            """
        ),
        params,
    ).mappings()
    picks = session.execute(
        text(
            """
            SELECT ms.id, ms.concept_id, c.concept_name, ms.confidence, ms.method, ms.pipeline,
                   ms.rationale, ms.decision_path, ms.match_type, ms.status, ms.prior_status,
                   ms.target_domains, ms.created_at, u.username AS decided_by, ms.decided_at,
                   COALESCE((
                       SELECT json_agg(json_build_object(
                           'concept_id', x.concept_id, 'concept_name', x.concept_name,
                           'concept_class_id', x.concept_class_id) ORDER BY x.concept_id)
                       FROM concept x WHERE x.concept_id = ANY(ms.extra_concept_ids)
                   ), '[]'::json) AS extra_concepts
            FROM mapping_suggestion ms JOIN concept c ON c.concept_id = ms.concept_id
            LEFT JOIN app_user u ON u.id = ms.decided_by
            WHERE ms.source_id = :s
            ORDER BY ms.created_at, ms.id
            """
        ),
        params,
    ).mappings()
    history = session.execute(
        text(
            """
            SELECT a.audit_id, a.concept_id, c.concept_name, a.confidence_score AS confidence,
                   a.mapping_method AS method, a.pipeline, a.rationale, a.match_type,
                   a.target_domains, u.username AS created_by,
                   -- A timestamp without zone, written by now() in the session's zone: read
                   -- back in that zone, so it orders and shows like the picks' times
                   CAST(a.created_at AS timestamptz) AS created_at
            FROM auto_mapping_audit a JOIN concept c ON c.concept_id = a.concept_id
            LEFT JOIN app_user u ON u.id = a.created_by
            WHERE a.source_id = :s
            ORDER BY a.created_at, a.audit_id
            """
        ),
        params,
    ).mappings()
    return {
        "term": dict(term),
        "concepts": [dict(r) for r in concepts],
        "suggestions": [dict(r) for r in picks],
        "history": [_floats(dict(r)) for r in history],
    }


@cache.cached(lambda session, vocabulary_id: vocab_ns(vocabulary_id))
def get_stats(session: Session, vocabulary_id: int) -> dict:
    counts = session.execute(
        text(
            """
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE EXISTS (
                       SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)) AS mapped,
                   COALESCE(SUM(sc.freq) FILTER (WHERE EXISTS (
                       SELECT 1 FROM source_standard_map m WHERE m.source_id = sc.source_id)), 0) AS mapped_freq,
                   COALESCE(SUM(sc.freq), 0) AS total_freq
            FROM source_concepts sc
            WHERE sc.source_vocabulary_id = :v
            """
        ),
        {"v": vocabulary_id},
    ).one()
    mapping_counts = session.execute(
        text(
            """
            SELECT COUNT(*) AS total_mappings, COUNT(DISTINCT ssm.concept_id) AS unique_concepts,
                   COALESCE(SUM(sc.freq), 0) AS mapping_freq
            FROM source_standard_map ssm JOIN source_concepts sc ON sc.source_id = ssm.source_id
            WHERE sc.source_vocabulary_id = :v
            """
        ),
        {"v": vocabulary_id},
    ).one()
    by_domain = session.execute(
        text(
            """
            SELECT c.domain_id, COUNT(*) AS count
            FROM source_standard_map ssm
            JOIN source_concepts sc ON sc.source_id = ssm.source_id
            JOIN concept c ON c.concept_id = ssm.concept_id
            WHERE sc.source_vocabulary_id = :v
            GROUP BY c.domain_id ORDER BY count DESC
            """
        ),
        {"v": vocabulary_id},
    ).mappings()
    pending = session.execute(
        text(
            f"""
            SELECT COUNT(*) FROM mapping_suggestion ms JOIN source_concepts sc ON sc.source_id = ms.source_id
            WHERE sc.source_vocabulary_id = :v AND {in_review()}
            """
        ),
        {"v": vocabulary_id},
    ).scalar_one()
    total, mapped = int(counts.total), int(counts.mapped)
    return {
        "total": total,
        "mapped": mapped,
        "unmapped": total - mapped,
        "percentage": (mapped / total * 100) if total else 0.0,
        "total_mappings": int(mapping_counts.total_mappings),
        "unique_concepts": int(mapping_counts.unique_concepts),
        # Same definition as the Streamlit app: sum of freq over all mapping rows
        "frequency_coverage": int(mapping_counts.mapping_freq),
        "mapped_frequency": int(counts.mapped_freq),
        "total_frequency": int(counts.total_freq),
        "pending_suggestions": int(pending),
        "by_domain": [dict(r) for r in by_domain],
    }


@cache.cached(lambda session, vocabulary_id: vocab_ns(vocabulary_id))
def get_audit_stats(session: Session, vocabulary_id: int) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT mapping_method,
                   COUNT(*) AS mapping_count,
                   AVG(confidence_score) AS avg_confidence,
                   MIN(confidence_score) AS min_confidence,
                   MAX(confidence_score) AS max_confidence
            FROM auto_mapping_audit ama
            JOIN source_concepts sc ON ama.source_id = sc.source_id
            WHERE sc.source_vocabulary_id = :v
            GROUP BY mapping_method
            ORDER BY mapping_count DESC
            """
        ),
        {"v": vocabulary_id},
    ).mappings()
    return [_floats(dict(r)) for r in rows]


def get_audit_recent(session: Session, vocabulary_id: int, limit: int = 10) -> list[dict]:
    rows = session.execute(
        text(
            """
            SELECT ama.audit_id, sc.source_id, sc.source_concept_name,
                   c.concept_id, c.concept_name AS mapped_concept_name,
                   ama.confidence_score, ama.mapping_method, ama.target_domains,
                   ama.pipeline, ama.rationale, u.username AS created_by, ama.created_at
            FROM auto_mapping_audit ama
            JOIN source_concepts sc ON ama.source_id = sc.source_id
            JOIN concept c ON ama.concept_id = c.concept_id
            LEFT JOIN app_user u ON u.id = ama.created_by
            WHERE sc.source_vocabulary_id = :v
            ORDER BY ama.created_at DESC, ama.audit_id DESC
            LIMIT :limit
            """
        ),
        {"v": vocabulary_id, "limit": limit},
    ).mappings()
    return [_floats(dict(r)) for r in rows]


def _floats(row: dict) -> dict:
    return {k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()}


# --------------------------------------------------------------------------- writes


def lock_vocabularies(session: Session, vocabulary_ids: Sequence[int]) -> None:
    """Share-lock source vocabulary rows, in id order. Every mapping writer takes this first,
    before any term, mapping or suggestion row: the lock trigger takes it too (migration 0019),
    and taking it last would deadlock against an OMOP vocabulary update that reopens a locked
    vocabulary (it updates the vocabulary row, then changes mappings and suggestions)."""
    if vocabulary_ids:
        session.execute(
            text("SELECT id FROM source_vocabulary WHERE id = ANY(:ids) ORDER BY id FOR SHARE"),
            {"ids": sorted(set(vocabulary_ids))},
        )


def lock_terms(session: Session, source_ids: Sequence[int]) -> None:
    """Lock source terms for writing: their vocabularies (shared) first, then the term rows in id
    order. Every writer of mappings or suggestions takes these before any mapping or suggestion
    row, so writers of the same term wait for each other instead of deadlocking (a manual map
    deletes the term's suggestions, an accept writes its mapping)."""
    ids = sorted(set(source_ids))
    if not ids:
        return
    lock_vocabularies(session, list(vocabulary_of_sources(session, ids)))
    session.execute(
        text(
            "SELECT 1 FROM source_concepts WHERE source_id = ANY(:ids) ORDER BY source_id FOR UPDATE"
        ),
        {"ids": ids},
    )


def vocabulary_of_sources(session: Session, source_ids: Sequence[int]) -> set[int]:
    if not source_ids:
        return set()
    rows = session.execute(
        text(
            "SELECT DISTINCT source_vocabulary_id FROM source_concepts WHERE source_id = ANY(:ids)"
        ),
        {"ids": list(source_ids)},
    ).scalars()
    return set(rows)


def existing_concept_ids(session: Session, concept_ids: Sequence[int]) -> set[int]:
    if not concept_ids:
        return set()
    rows = session.execute(
        text("SELECT concept_id FROM concept WHERE concept_id = ANY(:ids)"),
        {"ids": list(concept_ids)},
    ).scalars()
    return set(rows)


def map_concepts(
    session: Session,
    source_id: int,
    concept_ids: Sequence[int],
    *,
    method: str = "manual",
    user_id: int | None = None,
    confidence: float | None = None,
    target_domains: list[str] | None = None,
    pipeline: str | None = None,
    task_id: str | None = None,
    rationale: str | None = None,
    commit: bool = True,
    match_type: str | None = None,
    decide_suggestions: bool = False,
) -> bool:
    """Replace the mappings of one source concept and write one audit row per concept.

    Returns whether it wrote.

    With ``decide_suggestions`` (a mapping made by hand) the AI picks for the term are kept as
    decisions for threshold calibration instead of being dropped: see ``_decide_suggestions``.
    """
    concept_ids = list(dict.fromkeys(concept_ids))
    # Serialise writers of the same source concept (manual mapping vs. a running auto-map); a
    # no-op when the caller already holds the locks
    lock_terms(session, [source_id])
    # Concepts the new mapping drops show as unmapped in the term's history (see unmap)
    session.execute(
        text(
            """
            INSERT INTO auto_mapping_audit
                (source_id, concept_id, mapping_method, match_type, created_by)
            SELECT source_id, concept_id, 'unmapped', match_type, :u
            FROM source_standard_map
            WHERE source_id = :s AND NOT (concept_id = ANY(:ids))
            """
        ),
        {"s": source_id, "ids": concept_ids, "u": user_id},
    )
    session.execute(text("DELETE FROM source_standard_map WHERE source_id = :s"), {"s": source_id})
    if decide_suggestions:
        _decide_suggestions(session, source_id, concept_ids, user_id)
    else:
        # An accepted or auto-committed mapping supersedes a pending suggestion
        session.execute(
            text(
                "DELETE FROM mapping_suggestion "
                "WHERE source_id = :s AND status IN ('pending', 'below_threshold')"
            ),
            {"s": source_id},
        )
        # Picks decided by an earlier manual mapping are final now: undoing this mapping must
        # not bring back a pick that newer ones have replaced. 'final' (not NULL) keeps them
        # apart from decisions made in Review, e.g. in team activity
        session.execute(
            text(
                f"UPDATE mapping_suggestion SET prior_status = '{FINAL}' "
                f"WHERE source_id = :s AND prior_status IN {RESTORABLE}"
            ),
            {"s": source_id},
        )
    for concept_id in concept_ids:
        params = {"s": source_id, "c": concept_id, "u": user_id}
        session.execute(
            text(
                "INSERT INTO source_standard_map (source_id, concept_id, created_by, match_type) "
                "VALUES (:s, :c, :u, :match_type) ON CONFLICT DO NOTHING"
            ),
            {**params, "match_type": match_type},
        )
        session.execute(
            text(
                """
                INSERT INTO auto_mapping_audit
                    (source_id, concept_id, confidence_score, mapping_method, target_domains,
                     pipeline, task_id, rationale, created_by, match_type)
                VALUES (:s, :c, :conf, :method, :domains, :pipeline, :task, :rationale, :u,
                        :match_type)
                """
            ),
            {
                **params,
                "conf": confidence,
                "method": method,
                "domains": target_domains or [],
                "pipeline": pipeline,
                "task": task_id,
                "rationale": rationale,
                "match_type": match_type,
            },
        )
    if commit:
        session.commit()
    return True


def current_mapping(session: Session, source_id: int) -> dict | None:
    """The term's current mapping: its concept ids and match types, who made it and when; None
    if unmapped."""
    row = session.execute(
        text(
            """
            SELECT array_agg(m.concept_id ORDER BY m.concept_id) AS concept_ids,
                   array_agg(m.match_type ORDER BY m.concept_id) AS match_types,
                   (array_agg(u.username ORDER BY m.created_at DESC))[1] AS mapped_by,
                   MAX(m.created_at) AS mapped_at
            FROM source_standard_map m LEFT JOIN app_user u ON u.id = m.created_by
            WHERE m.source_id = :s
            """
        ),
        {"s": source_id},
    ).one()
    return dict(row._mapping) if row.concept_ids else None


def all_mapped_by(session: Session, source_ids: Sequence[int], user_id: int | None) -> bool:
    """Whether every current mapping of these source concepts was made by this user."""
    if not source_ids:
        return True
    return not session.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM source_standard_map WHERE source_id = ANY(:ids) "
            "AND created_by IS DISTINCT FROM :u)"
        ),
        {"ids": list(source_ids), "u": user_id},
    ).scalar_one()


# prior_status of a pick decided by a manual mapping: the status it had before, which unmap
# restores, or FINAL once a later mapping (Review accept, auto-map commit) superseded it
RESTORABLE = "('pending', 'below_threshold')"
FINAL = "final"


def _decide_suggestions(
    session: Session, source_id: int, concept_ids: list[int], user_id: int | None
) -> None:
    """Record what a mapping made by hand says about the AI picks for the term.

    A pending or below-threshold pick becomes accepted when the term was mapped to exactly its
    concepts and rejected otherwise, so calibration also sees confidence levels under the
    threshold (those picks never reach Review). Picks decided by an earlier manual mapping are
    decided again against the new one. ``prior_status`` keeps the pick's original status for
    ``unmap``."""
    rows = session.execute(
        text(
            "SELECT id, concept_id, extra_concept_ids FROM mapping_suggestion WHERE source_id = :s"
            f" AND (status IN {RESTORABLE} OR prior_status IN {RESTORABLE})"
        ),
        {"s": source_id},
    ).mappings()
    mapped = set(concept_ids)
    for row in rows.all():
        picked = {row["concept_id"], *(row["extra_concept_ids"] or [])}
        session.execute(
            text(
                "UPDATE mapping_suggestion SET prior_status = COALESCE(prior_status, status),"
                " status = :status, decided_by = :u, decided_at = now() WHERE id = :id"
            ),
            {
                "id": row["id"],
                "status": "accepted" if picked == mapped else "rejected",
                "u": user_id,
            },
        )


def _restore_suggestions(session: Session, source_ids: list[int]) -> None:
    """Undo ``_decide_suggestions`` for unmapped terms: their picks wait again (pending in Review,
    below threshold as a hint in Map) and no longer count in calibration. Only the newest pick of
    each kind comes back (one pending and one below-threshold pick per term): when a later
    auto-map run left one of the same kind, or a newer decided one exists, the older one goes.
    A pick whose concepts are no longer valid standard concepts (a vocabulary release since) is
    deleted rather than restored, so it cannot be accepted later; the older pick of its kind
    stays gone too."""
    session.execute(
        text(
            f"""
            DELETE FROM mapping_suggestion d
            WHERE d.source_id = ANY(:ids) AND d.prior_status IN {RESTORABLE} AND EXISTS (
                SELECT 1 FROM mapping_suggestion o
                WHERE o.source_id = d.source_id AND o.id <> d.id
                  AND (o.status = d.prior_status
                       OR (o.prior_status = d.prior_status AND o.id > d.id))
            )
            """
        ),
        {"ids": source_ids},
    )
    session.execute(
        text(
            f"""
            DELETE FROM mapping_suggestion d
            WHERE d.source_id = ANY(:ids) AND d.prior_status IN {RESTORABLE}
              AND EXISTS (
                SELECT 1 FROM unnest(d.concept_id || d.extra_concept_ids) AS p(concept_id)
                LEFT JOIN concept c ON c.concept_id = p.concept_id
                WHERE c.concept_id IS NULL OR c.standard_concept IS DISTINCT FROM 'S'
                   OR c.invalid_reason IS NOT NULL
              )
            """
        ),
        {"ids": source_ids},
    )
    session.execute(
        text(
            "UPDATE mapping_suggestion SET status = prior_status, prior_status = NULL,"
            " decided_by = NULL, decided_at = NULL"
            f" WHERE source_id = ANY(:ids) AND prior_status IN {RESTORABLE}"
        ),
        {"ids": source_ids},
    )


def unmap(session: Session, source_ids: Sequence[int], user_id: int | None = None) -> int:
    """Remove the terms' mappings; each removed mapping gets an 'unmapped' audit row, so a term's
    history shows the gap before a later mapping."""
    if not source_ids:
        return 0
    lock_terms(session, source_ids)
    _restore_suggestions(session, list(source_ids))
    session.execute(
        text(
            """
            INSERT INTO auto_mapping_audit
                (source_id, concept_id, mapping_method, match_type, created_by)
            SELECT source_id, concept_id, 'unmapped', match_type, :u
            FROM source_standard_map WHERE source_id = ANY(:ids)
            """
        ),
        {"ids": list(source_ids), "u": user_id},
    )
    deleted = session.execute(
        text("DELETE FROM source_standard_map WHERE source_id = ANY(:ids)"),
        {"ids": list(source_ids)},
    ).rowcount
    session.commit()
    return deleted


def update_non_standard_mappings(conn) -> dict[str, int]:
    """After a vocabulary release: mappings to concepts that are no longer standard (deprecated,
    upgraded or demoted) are replaced by the concepts' valid ``Maps to`` targets; the rest are
    removed, so their source concepts show up as unmapped again. Both are written to the audit
    trail. Pending suggestions that point to such concepts are dropped (raw psycopg connection).

    Replacements are logged as ``auto_vocab_update``: they count as unreviewed until accepted."""
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TEMP TABLE stale_map ON COMMIT DROP AS
            SELECT m.source_id, m.concept_id, m.match_type
            FROM source_standard_map m JOIN concept c ON c.concept_id = m.concept_id
            WHERE c.standard_concept IS DISTINCT FROM 'S' OR c.invalid_reason IS NOT NULL
            """
        )
        cur.execute(
            """
            CREATE TEMP TABLE stale_successor ON COMMIT DROP AS
            SELECT DISTINCT s.source_id, s.concept_id AS old_id, r.concept_id_2 AS new_id,
                   s.match_type
            FROM stale_map s
            JOIN concept_relationship r
              ON r.concept_id_1 = s.concept_id AND r.relationship_id = 'Maps to'
             AND r.invalid_reason IS NULL
            JOIN concept t ON t.concept_id = r.concept_id_2
             AND t.standard_concept = 'S' AND t.invalid_reason IS NULL
            """
        )
        # Released vocabularies are locked: the changes below go into their next release
        from app.services.releases import reopen_for_vocabulary_update

        reopened = reopen_for_vocabulary_update(cur)
        # Audited before the insert, and only where the term is not mapped to the successor
        # already: an existing mapping stays as it was made (its newest audit row says how)
        cur.execute(
            """
            INSERT INTO auto_mapping_audit
                (source_id, concept_id, mapping_method, rationale, match_type)
            SELECT s.source_id, s.new_id, 'auto_vocab_update',
                   'Vocabulary update: replaces concept ' || s.old_id || ', no longer standard',
                   s.match_type
            FROM stale_successor s
            WHERE NOT EXISTS (
                SELECT 1 FROM source_standard_map m
                WHERE m.source_id = s.source_id AND m.concept_id = s.new_id)
            """
        )
        cur.execute(
            """
            -- The successor stands for the same meaning: the match type carries over
            INSERT INTO source_standard_map (source_id, concept_id, match_type)
            SELECT DISTINCT ON (source_id, new_id) source_id, new_id, match_type
            FROM stale_successor
            ON CONFLICT (source_id, concept_id) DO NOTHING
            """
        )
        cur.execute("SELECT COUNT(*) FROM stale_map")
        stale = cur.fetchone()[0]
        cur.execute(
            """
            SELECT COUNT(*) FROM stale_map s WHERE NOT EXISTS (
                SELECT 1 FROM stale_successor x
                WHERE x.source_id = s.source_id AND x.old_id = s.concept_id)
            """
        )
        removed = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO auto_mapping_audit (source_id, concept_id, mapping_method, rationale)
            SELECT s.source_id, s.concept_id, 'vocab_removed',
                   'Vocabulary update: concept no longer standard and has no Maps to target'
            FROM stale_map s WHERE NOT EXISTS (
                SELECT 1 FROM stale_successor x
                WHERE x.source_id = s.source_id AND x.old_id = s.concept_id)
            """
        )
        cur.execute(
            """
            DELETE FROM source_standard_map m USING stale_map s
            WHERE m.source_id = s.source_id AND m.concept_id = s.concept_id
            """
        )
        cur.execute(
            """
            DELETE FROM mapping_suggestion ms
            WHERE ms.status IN ('pending', 'below_threshold') AND EXISTS (
                SELECT 1 FROM concept c
                WHERE c.concept_id = ANY(ms.extra_concept_ids || ms.concept_id)
                  AND (c.standard_concept IS DISTINCT FROM 'S' OR c.invalid_reason IS NOT NULL))
            """
        )
        suggestions = cur.rowcount
    return {
        "non_standard_mappings_replaced": stale - removed,
        "non_standard_mappings_removed": removed,
        "stale_suggestions_removed": suggestions,
        "released_vocabularies_reopened": reopened,
    }
