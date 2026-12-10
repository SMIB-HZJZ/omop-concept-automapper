import asyncio
import logging

from fastapi import APIRouter, HTTPException, Path, Query, status
from sqlalchemy import text

from app.api.deps import AdminUser, CurrentUser, SessionDep
from app.api.routes._tasks import start_task
from app.core.db import session_scope
from app.core.redis import get_redis
from app.llm.prompts import vocabulary_context
from app.models import SourceVocabulary
from app.schemas.api import (
    AutomapRequest,
    Calibration,
    CountResult,
    DrugMatchRequest,
    DrugMatchResponse,
    MappingDetails,
    MapRequest,
    MapResult,
    Message,
    SourceFlag,
    SuggestionDecision,
    SuggestionPage,
    SuggestProgress,
    SuggestRequest,
    SuggestResponse,
    TaskRef,
    TermTranslation,
    TranslateRequest,
    UnmapRequest,
)
from app.services import mapping, suggestions
from app.services.atc7 import is_valid_atc7
from app.services.releases import LOCKED_MESSAGE
from app.services.settings_store import EffectiveConfig, get_effective_config
from app.vector.store import CollectionMissing
from app.worker.tasks.automap import run_automap
from app.workflows.builder import PipelineError, get_pipeline
from app.workflows.nodes.drug import MatchDrugParams, match_drug
from app.workflows.nodes.retrieve import excluded_drug_classes
from app.workflows.service import (
    build_context,
    build_drug_context,
    build_translator,
    default_pipeline,
    initial_state,
    run_pipeline,
)
from app.workflows.state import DEFAULT_CONFIDENCE_THRESHOLD
from app.workflows.steps import decision_path, step_label

logger = logging.getLogger(__name__)

router = APIRouter(tags=["mapping"])


@router.post("/mappings", response_model=MapResult)
def map_concepts(body: MapRequest, user: CurrentUser, session: SessionDep):
    source = mapping.get_source_concept(session, body.source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source concept {body.source_id} not found")
    found = mapping.existing_concept_ids(session, body.concept_ids)
    missing = [c for c in body.concept_ids if c not in found]
    if missing:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Concept ID(s) not found: {missing}")
    if not body.replace:
        # Serialise with other writers of this term, then check nobody mapped it meanwhile
        mapping.lock_terms(session, [body.source_id])
        current = mapping.current_mapping(session, body.source_id)
        # Changing one's own mapping is fine; another person's (or an automatic one) is asked
        if current and not mapping.all_mapped_by(session, [body.source_id], user.id):
            same = sorted(set(body.concept_ids)) == current["concept_ids"]
            if same and set(current["match_types"]) == {body.match_type}:
                # Exactly what is there already (e.g. a stale screen): keep it, and its author
                session.rollback()
                return MapResult(
                    count=len(current["concept_ids"]),
                    unchanged=True,
                    mapped_by=current["mapped_by"],
                )
            session.rollback()
            who = current["mapped_by"] or "an automatic step"
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                {
                    "code": "already_mapped",
                    "message": f"Already mapped by {who}; replace that mapping?",
                    "mapped_by": current["mapped_by"],
                    "mapped_at": current["mapped_at"].isoformat() if current["mapped_at"] else None,
                    "concept_ids": current["concept_ids"],
                    "match_types": current["match_types"],
                },
            )
    mapping.map_concepts(
        session,
        body.source_id,
        body.concept_ids,
        method="manual",
        user_id=user.id,
        match_type=body.match_type,
        decide_suggestions=True,
    )
    mapping.invalidate_vocabulary(source["source_vocabulary_id"])
    return MapResult(count=len(set(body.concept_ids)))


@router.post("/mappings/unmap", response_model=CountResult)
def unmap(body: UnmapRequest, user: CurrentUser, session: SessionDep):
    # Users may undo their own mappings (e.g. "Undo" after Confirm); bulk unmapping is for admins
    if user.role != "admin" and not mapping.all_mapped_by(session, body.source_ids, user.id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only admins can remove mappings made by someone else"
        )
    vocabularies = mapping.vocabulary_of_sources(session, body.source_ids)
    deleted = mapping.unmap(session, body.source_ids, user.id)
    for vocabulary_id in vocabularies:
        mapping.invalidate_vocabulary(vocabulary_id)
    return CountResult(count=deleted)


@router.post(
    "/source-vocabularies/{vocabulary_id}/automap",
    response_model=TaskRef,
    status_code=status.HTTP_202_ACCEPTED,
)
def automap(vocabulary_id: int, body: AutomapRequest, user: AdminUser, session: SessionDep):
    vocab = session.get(SourceVocabulary, vocabulary_id)
    if vocab is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"Source vocabulary {vocabulary_id} not found"
        )
    # Share lock until the task is recorded (start_task commits): a publish running at the same
    # time either finishes first (and the lock is seen here) or sees this task and refuses
    locked = session.execute(
        text("SELECT locked FROM source_vocabulary WHERE id = :v FOR SHARE"), {"v": vocabulary_id}
    ).scalar_one()
    if locked:
        raise HTTPException(status.HTTP_409_CONFLICT, LOCKED_MESSAGE.format(name=vocab.name))
    try:
        get_pipeline(body.pipeline)
    except PipelineError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    params = {"vocabulary_id": vocabulary_id, **body.model_dump(exclude={"mode"})}
    params["pipeline"] = body.pipeline or default_pipeline(body.drug_specific)
    if body.threshold is None:
        params["threshold"] = vocab.confidence_threshold
    return start_task(session, "automap.run", run_automap, params, user)


def _load_for_suggest(source_id: int) -> tuple[dict | None, EffectiveConfig]:
    with session_scope() as session:
        return mapping.get_source_concept(session, source_id), get_effective_config(session)


@router.put("/source-concepts/{source_id}/flag", response_model=Message)
def flag_source(source_id: int, body: SourceFlag, user: CurrentUser, session: SessionDep):
    if not mapping.set_flag(session, source_id, body.flag, body.note, user.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source concept {source_id} not found")
    return Message(message="Flag cleared" if body.flag is None else f"Flagged as {body.flag}")


@router.get("/source-concepts/{source_id}/mapping-details", response_model=MappingDetails)
def mapping_details(source_id: int, _: CurrentUser, session: SessionDep):
    """How a term got its mapping (Verify & publish): its concepts, the AI picks and decisions
    for it, and the audit trail of mapping writes."""
    details = mapping.get_mapping_details(session, source_id)
    if details is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source concept {source_id} not found")
    return details


_PROGRESS_ID = "^[0-9a-f-]{8,64}$"
_PROGRESS_TTL = 300


def _progress_key(progress_id: str) -> str:
    return f"suggest-step:{progress_id}"


@router.get("/suggest-progress/{progress_id}", response_model=SuggestProgress)
def suggest_progress(_: CurrentUser, progress_id: str = Path(pattern=_PROGRESS_ID)):
    """The step an AI suggest run (started with this ``progress`` id) is at, while it runs."""
    try:
        return SuggestProgress(step=get_redis().get(_progress_key(progress_id)))
    except Exception:
        return SuggestProgress(step=None)


def suggest_filters(
    source: dict, body: SuggestRequest, is_admin: bool
) -> tuple[list[str], list[str], str]:
    """Target domains, vocabularies and domain mode for AI suggest: the request's, except that a
    mapper (not an admin) of a vocabulary with locked filters gets the vocabulary's."""
    if source.get("filters_locked") and not is_admin:
        mode = source.get("domain_mode") or "prefer"
        domains = list(source.get("target_domains") or [])
        vocabularies = list(source.get("target_vocabularies") or [])
    else:
        mode, domains, vocabularies = body.domain_mode, body.domains, body.vocabularies
    if mode == "all":
        vocabularies = []
    return domains, vocabularies, mode


def suggest_threshold(source: dict, body: SuggestRequest, is_admin: bool) -> int:
    """The vocabulary's confidence threshold; an admin may ask for another one."""
    if is_admin and body.threshold is not None:
        return body.threshold
    return source.get("confidence_threshold") or DEFAULT_CONFIDENCE_THRESHOLD


@router.post("/source-concepts/{source_id}/suggest", response_model=SuggestResponse)
async def suggest(
    source_id: int,
    body: SuggestRequest,
    user: CurrentUser,
    progress: str | None = Query(
        None, pattern=_PROGRESS_ID, description="Id under which the current step can be polled"
    ),
):
    atc7 = [c.strip().upper() for c in (body.atc7_codes or []) if c.strip()]
    if any(not is_valid_atc7(c) for c in atc7):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid ATC7 code")
    # Blocking DB work runs in a thread; the event loop only awaits the (slow) LLM pipeline
    source, cfg = await asyncio.to_thread(_load_for_suggest, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source concept {source_id} not found")
    domains, vocabularies, domain_mode = suggest_filters(source, body, user.role == "admin")
    state = initial_state(
        source_id=source_id,
        source_value=source["source_value"],
        source_name=source["source_concept_name"],
        source_description=source.get("source_description"),
        query=body.query,
        domains=domains,
        vocabularies=vocabularies,
        drug_specific=source["is_drug"] if body.drug_specific is None else body.drug_specific,
        threshold=suggest_threshold(source, body, user.role == "admin"),
        atc7_codes=atc7 or None,
        drug_structure=source.get("drug_structure"),
        domain_mode=domain_mode,
        code_vocabularies=source.get("code_vocabularies") or [],
        vocabulary_context=vocabulary_context(
            source.get("vocabulary_name"), source.get("vocabulary_description")
        ),
        source_language=source.get("source_language"),
    )
    if body.query:
        # An edited search name is both the search query and the term the LLM judges
        state["source_name"] = body.query
    try:
        pipeline = body.pipeline or await asyncio.to_thread(
            default_pipeline, bool(state["drug_specific"])
        )
        compiled = await asyncio.to_thread(get_pipeline, pipeline)
        ctx = await asyncio.to_thread(build_context, cfg)
        if progress:
            key = _progress_key(progress)

            def on_step(_state, node_id, uses, detail):
                label = step_label(node_id, uses, detail)
                if label:
                    get_redis().set(key, label, ex=_PROGRESS_TTL)  # a local Redis: ~1 ms

            ctx.on_step = on_step
        result = await run_pipeline(state, ctx, compiled=compiled)
    except PipelineError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except CollectionMissing as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    selected = result.get("selected")
    return SuggestResponse(
        source_id=source_id,
        query=result.get("query") or state["query"],
        pipeline=result["meta"]["pipeline"],
        outcome=result.get("outcome", "no_match"),
        selected=({"rank": 0, "score": 0.0, **selected} if selected else None),
        selected_concepts=[
            {"rank": 0, "score": 0.0, **c} for c in result.get("selected_concepts") or []
        ],
        confidence=result.get("confidence"),
        rationale=result.get("rationale"),
        match_type=result.get("match_type"),
        decision_path=decision_path(result),
        candidates=result.get("candidates") or [],
        trace=result.get("trace") or [],
    )


def _drug_step_params() -> MatchDrugParams:
    """The drug step's settings in the default drug pipeline, so the panel decides like
    auto-mapping (e.g. whether branded drugs are left out)."""
    _graph, definition = get_pipeline(default_pipeline(True))
    for ref in definition.nodes.values():
        if ref.uses == "match_drug":
            return MatchDrugParams.model_validate(ref.params)
    return MatchDrugParams()


@router.get("/source-concepts/{source_id}/translation", response_model=TermTranslation)
async def translation(source_id: int, _: CurrentUser):
    """The term in English, for the mapping panel's extra search. Uses the same translator and
    vocabulary context as auto-mapping, so a term it has seen comes from the cache."""
    source, cfg = await asyncio.to_thread(_load_for_suggest, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source concept {source_id} not found")
    language = source.get("source_language")
    if language == "en":
        return TermTranslation(source_id=source_id, language="en")
    term = source["source_concept_name"] or ""
    if not term.strip():
        return TermTranslation(source_id=source_id)
    context = vocabulary_context(
        source.get("vocabulary_name"), source.get("vocabulary_description")
    )
    description = " ".join((source.get("source_description") or "").split()) or None
    return await _translate(cfg, term, context, language, source_id, description)


async def _translate(
    cfg: EffectiveConfig,
    term: str,
    context: str | None,
    language: str | None,
    source_id: int | None = None,
    description: str | None = None,
) -> TermTranslation:
    # Called as the translate step calls it: the cache key depends on the arguments
    args = (term, context) if context else (term,)
    kwargs = {"language": language} if language else {}
    if description:
        kwargs["description"] = description
    try:
        result = await build_translator(cfg).translate(*args, **kwargs)
    except Exception as exc:
        logger.warning("Translating %r failed: %s", term, exc)
        return TermTranslation(source_id=source_id, failed=True)
    english = (result.english or "").strip()
    same = english.lower() == term.strip().lower()
    return TermTranslation(
        source_id=source_id,
        english=None if same or not english else english,
        language=(result.language or "").lower() or language,
        cached=result.cached,
    )


@router.post("/translate", response_model=TermTranslation)
async def translate_text(body: TranslateRequest, _: CurrentUser):
    """Free text (the Search page) in English, with the translator auto-mapping uses (cached)."""
    text_ = body.text.strip()
    if not text_:
        return TermTranslation()
    cfg = await asyncio.to_thread(_load_config)
    return await _translate(cfg, text_, None, None)


def _load_config() -> EffectiveConfig:
    with session_scope() as session:
        return get_effective_config(session)


@router.post("/source-concepts/{source_id}/drug-match", response_model=DrugMatchResponse)
async def drug_match(source_id: int, body: DrugMatchRequest, _: CurrentUser):
    """Run auto-mapping's deterministic drug step for one term: its structure (provided, edited
    or parsed from the name by the LLM) matched on drug_strength, with the matching drugs."""
    source, cfg = await asyncio.to_thread(_load_for_suggest, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Source concept {source_id} not found")
    edited = body.structure is not None
    state = initial_state(
        source_id=source_id,
        source_value=source["source_value"],
        source_name=source["source_concept_name"],
        domains=["Drug"],
        drug_specific=True,
        threshold=10,
        drug_structure=(
            body.structure.model_dump(exclude_none=True) if edited else source.get("drug_structure")
        ),
    )
    # build_context reads the database and Redis: off the event loop
    ctx, params = await asyncio.to_thread(lambda: (build_drug_context(cfg), _drug_step_params()))
    if ctx.drug_matcher is None:
        return DrugMatchResponse(source_id=source_id, status="unavailable")
    # An edited structure is matched as it is, not replaced by a parse of the name
    params = params.model_copy(update={"parse_free_text": params.parse_free_text and not edited})
    _route, update = await match_drug(state, ctx, params)
    meta = update.get("meta") or {}
    concepts = update.get("selected_concepts") or (
        [update["selected"]] if update.get("selected") else update.get("structured_candidates")
    )
    origin = meta.get("drug_origin")
    return DrugMatchResponse(
        source_id=source_id,
        status=meta.get("drug_status", "none"),
        origin="edited" if edited and origin == "provided" else origin,
        structure=meta.get("drug_structure"),
        level=meta.get("drug_level"),
        reason=meta.get("drug_match"),
        summary=update.get("_summary"),
        resolved=meta.get("drug_match_resolved") or [],
        approximate=meta.get("drug_match_approximate") or [],
        search_text=meta.get("drug_search_text"),
        brand_in_name=meta.get("drug_brand_in_name"),
        exclude_classes=list(excluded_drug_classes({**state, "meta": meta})),
        candidates=[{"rank": i + 1, "score": 1.0, **c} for i, c in enumerate(concepts or [])],
    )


@router.get("/suggestions/calibration", response_model=Calibration)
def calibration(
    _: CurrentUser,
    session: SessionDep,
    vocabulary_id: int | None = Query(None),
    target_precision: float = Query(suggestions.CALIBRATION_TARGET, gt=0, le=1),
    min_sample: int = Query(suggestions.CALIBRATION_MIN_SAMPLE, ge=1),
):
    """How often reviewers accepted suggestions per confidence level; the recommended threshold
    is the lowest confidence with at least ``min_sample`` decisions of its own that meet the
    target, as do the levels above it (levels with fewer decisions judged together)."""
    return suggestions.calibration(session, vocabulary_id, target_precision, min_sample)


@router.get("/source-vocabularies/{vocabulary_id}/suggestions", response_model=SuggestionPage)
def list_suggestions(
    vocabulary_id: int,
    _: CurrentUser,
    session: SessionDep,
    status_: str = Query(
        "pending", alias="status", pattern="^(pending|accepted|rejected|below_threshold)$"
    ),
    min_confidence: int | None = Query(None, ge=1, le=10),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=500),
    sort: str = Query("confidence_desc"),
    source_id: int | None = Query(None, description="Only this source term's suggestions"),
    suggestion_id: int | None = Query(None, description="Only this suggestion"),
):
    return suggestions.list_suggestions(
        session,
        vocabulary_id,
        status=status_,
        min_confidence=min_confidence,
        page=page,
        per_page=per_page,
        sort=sort,
        source_id=source_id,
        suggestion_id=suggestion_id,
    )


def _decision_args(body: SuggestionDecision) -> dict:
    if not body.ids and body.vocabulary_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Provide suggestion ids or a vocabulary_id"
        )
    return {
        "ids": body.ids,
        "vocabulary_id": body.vocabulary_id,
        "min_confidence": body.min_confidence,
    }


@router.post("/suggestions/accept", response_model=CountResult)
def accept_suggestions(body: SuggestionDecision, user: CurrentUser, session: SessionDep):
    return CountResult(count=suggestions.accept(session, user_id=user.id, **_decision_args(body)))


@router.post("/suggestions/reject", response_model=CountResult)
def reject_suggestions(body: SuggestionDecision, user: CurrentUser, session: SessionDep):
    return CountResult(count=suggestions.reject(session, user_id=user.id, **_decision_args(body)))
