"""Read-only Custom GPT Action for the approved university knowledge base."""

import os
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from homs_bot.answering import select_answer
from homs_bot.catalog import FIELD_LABELS_AR, load_catalog
from homs_bot.config import Settings
from homs_bot.db import Store
from homs_bot.matching import decide_hits, rank_intents
from homs_bot.models import StudentContext
from homs_bot.similarity import LexicalSimilarityIndex
from homs_bot.text_norm import normalize_arabic


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    confirmed_intent: str | None = Field(default=None, max_length=100)
    faculty_code: str | None = Field(default=None, max_length=80)
    academic_year: str | None = Field(default=None, max_length=80)
    study_system: str | None = Field(default=None, max_length=80)
    specialization_code: str | None = Field(default=None, max_length=80)


def lookup(store, settings, query):
    hits = rank_intents(normalize_arabic(query.question),
                        store.list_matchable_questions(False), LexicalSimilarityIndex())
    decision = decide_hits(hits, settings)
    if decision == "unmatched":
        return {"status": "unavailable"}
    hit = hits[0]
    if decision in {"clarify", "confirm"}:
        candidates = [item for item in hits[:3] if item.score >= settings.match_clarify]
        chosen = next((item for item in candidates if item.intent_id == query.confirmed_intent), None)
        if chosen is None:
            return {"status": "clarify", "choices": [
                {"code": item.intent_id, "label": item.intent_title} for item in candidates]}
        hit = chosen
    context = StudentContext(telegram_user_id=0, **query.model_dump(exclude={"question", "confirmed_intent"}))
    selection = select_answer(store.list_answers_with_sources(hit.intent_id), context,
                              datetime.now(ZoneInfo("Asia/Damascus")).date(), allow_synthetic=False)
    if selection.kind == "need_context":
        field = selection.field_name
        return {"status": "need_context", "field": field, "label": FIELD_LABELS_AR[field],
                "choices": [{"code": code, "label": load_catalog().label_for(field, code, context.faculty_code)}
                            for code in selection.options]}
    if selection.kind != "answer":
        return {"status": "conflict" if selection.kind == "conflict" else "unavailable"}
    answer = selection.pairs[0][0]
    return {"status": "answer", "answer": answer.body_ar, "answer_id": answer.id,
            "sources": [{"title": src.title, "issuer": src.issuer, "reference": src.reference,
                         "article_or_page": src.article_or_page} for _, src in selection.pairs]}


def create_app():
    settings = Settings.from_env()
    token = os.environ["HU_ACTION_KEY"]
    if len(token) < 32 or not token.isascii():
        raise ValueError("HU_ACTION_KEY must contain at least 32 ASCII characters")
    app = FastAPI(title="Homs University Answers", version="1.0",
                  servers=[{"url": os.environ["HU_ACTION_PUBLIC_URL"].rstrip("/")}])
    bearer = HTTPBearer(auto_error=False)

    @app.post("/lookup", operation_id="lookupUniversityAnswer",
              openapi_extra={"x-openai-isConsequential": False})
    def lookup_answer(query: Query, auth: HTTPAuthorizationCredentials | None = Security(bearer)) -> dict:
        if not auth or not secrets.compare_digest(auth.credentials.encode(), token.encode()):
            raise HTTPException(401, "Invalid action key")
        uri = Path(settings.db_path).resolve().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("BEGIN")
                return lookup(Store(conn), settings, query)
        except sqlite3.Error:
            raise HTTPException(503, "Knowledge base unavailable") from None

    return app
