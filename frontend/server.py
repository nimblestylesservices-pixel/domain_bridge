"""Lightweight FastAPI adapter for the existing DomainBridge conversation engine.

Run locally from the repository root with:
    uvicorn frontend.server:app --reload --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import base64
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from build import build_engine
from core import config, voice
from core.engine import Engine, Reply, Session
from core.llm_router import LLMRouter

app = FastAPI(title="DomainBridge", version="1.0.0")
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
engine: Engine = build_engine()
sessions: dict[str, Session] = {}


class MessageInput(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=4000)


class ChoiceInput(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    choice_id: str = Field(min_length=1, max_length=160)


class GoalInput(BaseModel):
    session_id: str = Field(min_length=1, max_length=80)
    role_id: str = Field(min_length=1, max_length=100)


def _session(session_id: str | None = None) -> tuple[str, Session, Reply | None]:
    if session_id and session_id in sessions:
        return session_id, sessions[session_id], None
    sid = uuid.uuid4().hex
    session = engine.open(f"web:{sid}", "web")
    sessions[sid] = session
    return sid, session, engine.welcome(session)


def _pathway(session: Session) -> dict[str, Any] | None:
    if not session.store.goal_role or (session.pathway is None and session.mode != "planned"):
        return None
    pathway = engine.ensure_pathway(session)
    if not pathway:
        return None
    return {
        "role_name": pathway.role_name,
        "feasible": pathway.feasible,
        "weeks_needed": pathway.weeks_needed,
        "weeks_available": pathway.weeks_available,
        "pace_hours_per_week": pathway.pace_hours_per_week,
        "core_hours": pathway.core_hours,
        "confidence": pathway.confidence,
        "risk_level": pathway.risk_level,
        "advisory": pathway.advisory,
        "session_plan": pathway.session_plan,
        "notes": list(session.live_notes or []),
        "steps": [
            {
                "step_id": step.step_id,
                "skill_name": step.skill_name,
                "start_week": step.start_week,
                "end_week": step.end_week,
                "hours": step.hours,
                "completion_criteria": step.completion_criteria,
                "study_note": step.study_note,
                "beyond_timeframe": step.beyond_timeframe,
                "resource": step.resource,
                "alternatives": [a for a in step.alternatives if a.get("url")][:3],
                "search_links": step.search_links,
                "explainers": step.explainers,
            }
            for step in pathway.steps
        ],
    }


def _progress_view(session: Session) -> dict[str, Any] | None:
    summary = engine.progress_data(session)
    if not summary:
        return None
    values = session.store.values()
    levels = {0: "Not assessed", 1: "Starting out", 2: "Comfortable", 3: "Strong"}
    return {
        "percent": round(summary["percent"] * 100),
        "hours_credited": round(summary["hours_credited"], 1),
        "hours_needed": round(summary["hours_needed"], 1),
        "week_minutes": summary["week_minutes"],
        "week_target": summary["week_target"],
        "streak": summary["streak"],
        "status": summary["status"],
        "next_step": summary["next_step"].skill_name if summary["next_step"] else None,
        "steps": [{
            "skill_id": item["step"].skill_id,
            "skill_name": item["step"].skill_name,
            "percent": round(item["pct"] * 100),
            "status": item["status"],
            "level": int(values.get(f"skill:{item['step'].skill_id}", 0)),
            "level_label": levels.get(int(values.get(f"skill:{item['step'].skill_id}", 0)), "Not assessed"),
        } for item in summary["steps"]],
    }


def _state(session_id: str, session: Session, reply: Reply | None = None) -> dict[str, Any]:
    role = engine.registry.role(session.store.goal_role) if session.store.goal_role else None
    provider = engine.provider
    router = getattr(provider, "router", None)
    pathway = _pathway(session)
    member_key = engine._mk(session)
    progress = _progress_view(session) if member_key and pathway else None
    return {
        "session_id": session_id,
        "messages": list(reply.messages) if reply else [],
        "choices": [{"id": choice.id, "label": choice.label} for choice in (reply.choices if reply else [])],
        "attachments": [
            {"filename": item.filename, "mime": item.mime, "data": base64.b64encode(item.data).decode("ascii")}
            for item in (reply.attachments if reply else [])
        ],
        "goal": {"id": role.role_id, "name": role.name} if role else None,
        "roles": [{"id": r.role_id, "name": r.name} for r in engine.registry.all_roles()],
        "known": [
            {"label": (session.lib or engine.base_lib).get(dim).label,
             "value": (session.lib or engine.base_lib).label_for(dim, item.value)}
            for dim, item in session.store.items.items()
            if (session.lib or engine.base_lib).get(dim)
        ],
        "pathway": pathway,
        "progress": progress,
        "progress_tracking": bool(member_key),
        "voice_replies": session.voice_out,
        "model": {
            "name": provider.name,
            "enabled": bool(router and router.keys.get("groq")),
            "used_today": router.used_today() if router else 0,
            "daily_budget": router.budget if router else config.LLM_DAILY_BUDGET,
        },
    }


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/session")
def get_session(session_id: str | None = None):
    sid, session, greeting = _session(session_id)
    return _state(sid, session, greeting)


@app.post("/api/message")
def send_message(body: MessageInput):
    if body.session_id not in sessions:
        raise HTTPException(404, "Session expired. Refresh the page to start a new session.")
    session = sessions[body.session_id]
    try:
        reply = (engine.command(session, *body.text[1:].partition(" ")[::2])
                 if body.text.startswith("/") else engine.on_text(session, body.text.strip()))
    except Exception as exc:
        raise HTTPException(400, f"Could not process that message ({type(exc).__name__}).") from exc
    return _state(body.session_id, session, reply)


@app.post("/api/transcribe")
async def transcribe_audio(session_id: str = Form(...), audio: UploadFile = File(...)):
    if session_id not in sessions:
        raise HTTPException(404, "Session expired. Refresh the page to start a new session.")
    recording = await audio.read(15 * 1024 * 1024 + 1)
    if len(recording) > 15 * 1024 * 1024:
        raise HTTPException(413, "That recording is too large. Please record a shorter answer.")
    router = getattr(engine.provider, "router", None) or LLMRouter()
    text, error = voice.transcribe_ex(recording, audio.filename or "answer.webm", router=router)
    if not text:
        raise HTTPException(422, error or "I couldn't transcribe that recording. Please try again or type your answer.")
    return {"text": text}


@app.post("/api/choice")
def choose(body: ChoiceInput):
    if body.session_id not in sessions:
        raise HTTPException(404, "Session expired. Refresh the page to start a new session.")
    session = sessions[body.session_id]
    try:
        reply = engine.on_choice(session, body.choice_id)
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise HTTPException(400, "That option is no longer available. Please choose one of the current options.") from exc
    return _state(body.session_id, session, reply)


@app.post("/api/goal")
def change_goal(body: GoalInput):
    if body.session_id not in sessions:
        raise HTTPException(404, "Session expired. Refresh the page to start a new session.")
    try:
        reply = engine.change_goal(sessions[body.session_id], body.role_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(400, "That learning path could not be found.") from exc
    return _state(body.session_id, sessions[body.session_id], reply)


@app.get("/api/health")
def health():
    router = getattr(engine.provider, "router", None)
    return {"ok": True, "groq_key_configured": bool(config.GROQ_API_KEY),
            "model_provider": engine.provider.name,
            "groq_connection": "configured" if router and router.keys.get("groq") else "not configured"}
