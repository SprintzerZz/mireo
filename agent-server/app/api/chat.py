from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.manager import get_user_agent_by_key
from app.db.models import Conversation, Message, User, utc_now
from app.db.session import get_db
from app.graph.state import GraphRuntimeDeps
from app.schemas.cards import CardPayload, ChatRequest, ChatResponse
from app.security.auth import get_current_user
from app.security.rate_limit import enforce_chat_rate_limit
from app.utils.ids import next_id

router = APIRouter(prefix="/api/v1", tags=["chat"])


async def _get_or_create_conversation(
    db: AsyncSession,
    user_id: int,
    conversation_id: int | None,
    agent_key: str = "supervisor",
) -> Conversation:
    if conversation_id is not None:
        conv = await db.scalar(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.user_id == user_id,
            )
        )
        if conv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found"
            )
        return conv

    normalized_key = (agent_key or "supervisor").strip() or "supervisor"
    existing = await db.scalar(
        select(Conversation)
        .where(
            Conversation.user_id == user_id,
            Conversation.agent_key == normalized_key,
        )
        .order_by(Conversation.updated_at.desc())
        .limit(1)
    )
    if existing is not None:
        return existing

    title = "私人总管"
    if normalized_key != "supervisor":
        custom = await get_user_agent_by_key(db, user_id, normalized_key)
        title = custom.name if custom is not None else normalized_key

    conv = Conversation(
        user_id=user_id,
        agent_key=normalized_key,
        title=title,
        thread_id=f"thr_{next_id()}",
    )
    db.add(conv)
    await db.flush()
    return conv


async def _run_chat_turn(
    *,
    request: Request,
    payload: ChatRequest,
    current_user: User,
    db: AsyncSession,
) -> ChatResponse:
    conv = await _get_or_create_conversation(
        db,
        current_user.id,
        payload.conversation_id,
        agent_key=payload.preferred_agent or "supervisor",
    )
    trace_id = f"tr_{uuid.uuid4().hex[:16]}"

    user_msg = Message(
        conversation_id=conv.id,
        user_id=current_user.id,
        role="user",
        content=payload.message,
        trace_id=trace_id,
    )
    db.add(user_msg)
    # Commit user input before invoking graph so user messages survive downstream failures
    await db.commit()

    deps = GraphRuntimeDeps(
        user_id=current_user.id,
        conversation_id=conv.id,
        thread_id=conv.thread_id,
        trace_id=trace_id,
        db=db,
        settings=request.app.state.settings,
        mcp=request.app.state.mcp,
        registry=request.app.state.registry,
        hub=request.app.state.hub,
        embedder=request.app.state.embedder,
        boxim=request.app.state.boxim,
        current_user_message_id=user_msg.id,
    )
    graph = request.app.state.graph
    result = await graph.ainvoke(
        {
            "user_message": payload.message,
            "preferred_agent": payload.preferred_agent,
        },
        config={"configurable": {"thread_id": conv.thread_id, "deps": deps}},
    )

    final_agent = result.get("final_agent_id", "supervisor")
    final_content = result.get("final_content", "")
    final_cards = [CardPayload.model_validate(c) for c in result.get("final_cards", [])]
    blackboard_id = (result.get("blackboard") or {}).get("db_record_id")

    assistant_msg = Message(
        conversation_id=conv.id,
        user_id=current_user.id,
        role="assistant",
        agent_id=final_agent,
        content=final_content,
        cards_json=[c.model_dump() for c in final_cards],
        trace_id=trace_id,
    )
    db.add(assistant_msg)
    conv.updated_at = utc_now()
    await db.commit()

    return ChatResponse(
        conversation_id=str(conv.id),
        message_id=str(assistant_msg.id),
        trace_id=trace_id,
        agent_id=final_agent,
        content=final_content,
        cards=final_cards,
        blackboard_id=blackboard_id,
    )


@router.post("/chat/send", response_model=ChatResponse)
async def chat_send(
    payload: ChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    _rate_limit=Depends(enforce_chat_rate_limit),
    db: AsyncSession = Depends(get_db),
):
    return await _run_chat_turn(request=request, payload=payload, current_user=current_user, db=db)


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    _rate_limit=Depends(enforce_chat_rate_limit),
    db: AsyncSession = Depends(get_db),
):
    """SSE endpoint for smooth Flutter chat streaming (meta -> delta -> cards -> done)."""
    response = await _run_chat_turn(
        request=request, payload=payload, current_user=current_user, db=db
    )

    async def event_generator() -> AsyncIterator[str]:
        meta = json.dumps(
            {
                "conversation_id": response.conversation_id,
                "message_id": response.message_id,
                "trace_id": response.trace_id,
                "agent_id": response.agent_id,
            },
            ensure_ascii=False,
        )
        yield f"event: meta\ndata: {meta}\n\n"

        # Stream content in responsive chunks for mobile UI rendering
        chunk_size = 24
        text = response.content
        for i in range(0, len(text), chunk_size):
            delta = json.dumps({"text": text[i : i + chunk_size]}, ensure_ascii=False)
            yield f"event: delta\ndata: {delta}\n\n"
            await asyncio.sleep(0.01)

        if response.cards:
            cards_payload = json.dumps(
                {"cards": [c.model_dump() for c in response.cards]},
                ensure_ascii=False,
            )
            yield f"event: cards\ndata: {cards_payload}\n\n"

        done = json.dumps({"blackboard_id": response.blackboard_id}, ensure_ascii=False)
        yield f"event: done\ndata: {done}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/conversations")
async def list_conversations(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = list(
        (
            await db.scalars(
                select(Conversation)
                .where(Conversation.user_id == current_user.id)
                .order_by(Conversation.updated_at.desc())
                .limit(50)
            )
        ).all()
    )
    return [
        {
            "conversation_id": str(c.id),
            "agent_key": c.agent_key,
            "title": c.title,
            "updated_at": c.updated_at.isoformat(),
        }
        for c in rows
    ]


@router.get("/conversations/by-agent/{agent_key}")
async def get_agent_conversation(
    agent_key: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Fetch (or lazily create) the dedicated conversation room & history for a specific Agent."""
    conv = await _get_or_create_conversation(
        db,
        current_user.id,
        conversation_id=None,
        agent_key=agent_key,
    )
    msgs = list(
        (
            await db.scalars(
                select(Message)
                .where(Message.conversation_id == conv.id, Message.user_id == current_user.id)
                .order_by(Message.created_at.asc())
                .limit(200)
            )
        ).all()
    )
    await db.commit()
    return {
        "conversation_id": str(conv.id),
        "agent_key": conv.agent_key,
        "title": conv.title,
        "messages": [
            {
                "message_id": str(m.id),
                "role": m.role,
                "agent_id": m.agent_id,
                "content": m.content,
                "cards": m.cards_json,
                "trace_id": m.trace_id,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ],
    }


@router.get("/conversations/{conversation_id}/messages")
async def list_messages(
    conversation_id: int,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conv = await db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == current_user.id,
        )
    )
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    msgs = list(
        (
            await db.scalars(
                select(Message)
                .where(Message.conversation_id == conv.id, Message.user_id == current_user.id)
                .order_by(Message.created_at.asc())
                .limit(200)
            )
        ).all()
    )
    return [
        {
            "message_id": str(m.id),
            "role": m.role,
            "agent_id": m.agent_id,
            "content": m.content,
            "cards": m.cards_json,
            "trace_id": m.trace_id,
            "created_at": m.created_at.isoformat(),
        }
        for m in msgs
    ]
