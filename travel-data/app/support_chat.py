"""Durable two-phase turns: commit business facts first, then compose or hand off."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import date as Date
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymysql import MySQLError

from .database import db_cursor
from .errors import conflict, not_found
from .support_auth import traveler
from .support_chat_graph import (graph, human_request, initial_state, urgent_hotel_request,
                                 order_list_category, order_deletion_request, product_overview_request,
                                 order_cancellation_request, human_hours_request)
from .support_chat_models import compose, interpret
from .support_tickets import open_ticket

router = APIRouter(prefix="/api/support/sessions", tags=["客服对话"])
logger = logging.getLogger(__name__)


class ObjectBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Order(ObjectBase):
    type: Literal["order"]
    id: int | None = Field(default=None, gt=0)
    order_no: str | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def has_reference(self):
        if not (self.id or self.order_no):
            raise ValueError("请提供订单编号")
        return self


class Product(ObjectBase):
    type: Literal["product"]
    kind: Literal["hotel", "scenic", "flight", "train", "bus", "transfer"]
    id: int = Field(gt=0)
    date: Date | None = None
    check_out: Date | None = None


class RefundItem(ObjectBase):
    type: Literal["refund_item"]
    id: int = Field(gt=0)


class Message(BaseModel):
    text: str = Field(default="", max_length=4000)
    object: (
        Annotated[Order | Product | RefundItem, Field(discriminator="type")] | None
    ) = None
    request_key: str = Field(
        min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._:-]+$"
    )
    confirm_token: str | None = Field(
        default=None, max_length=100, pattern=r"^[A-Za-z0-9_-]+$"
    )
    stream: bool = False

    @model_validator(mode="after")
    def not_empty(self):
        if not (self.text.strip() or self.object or self.confirm_token):
            raise ValueError("请输入消息或发送业务卡片")
        return self


def dump(value):
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


def unpack(value):
    return json.loads(value) if isinstance(value, (bytes, str)) else value


def session(cur, sid, owner, lock=False):
    cur.execute(
        "SELECT id,title,state,updated_at FROM support_chat_sessions WHERE id=%s AND user_id=%s"
        + (" FOR UPDATE" if lock else ""),
        (sid, owner),
    )
    row = cur.fetchone()
    if not row:
        raise not_found("会话不存在")
    row["state"] = unpack(row["state"])
    return row


def history(cur, sid, limit=None):
    sql = "SELECT id,message,response,created_at FROM support_chat_turns WHERE session_id=%s ORDER BY id"
    cur.execute(
        sql + (" DESC LIMIT %s" if limit else ""), (sid, limit) if limit else (sid,)
    )
    rows = list(cur.fetchall())
    if limit:
        rows.reverse()
    messages = []
    for r in rows:
        user = unpack(r["message"])
        base = {"created_at": str(r["created_at"])}
        messages.append({**base, "id": str(r["id"]) + "-u", "role": "user", **user})
        if r["response"]:
            result = unpack(r["response"])
            messages.append(
                {
                    **base,
                    "id": str(r["id"]) + "-a",
                    "role": "assistant",
                    "text": result["text"],
                    **{
                        k: result[k]
                        for k in ("card", "ticket_id", "refund_request_id", "trace_id")
                        if k in result
                    },
                }
            )
    return messages


@router.post("")
def create_session(actor: dict = Depends(traveler)):
    state = initial_state()
    with db_cursor() as (_, cur):
        cur.execute(
            "INSERT INTO support_chat_sessions(user_id,title,state) VALUES(%s,%s,%s)",
            (actor["user_id"], "新会话", dump(state)),
        )
        return {"id": cur.lastrowid, "title": "新会话", "state": state, "messages": []}


@router.get("")
def sessions(actor: dict = Depends(traveler)):
    with db_cursor() as (_, cur):
        cur.execute(
            "SELECT id,title,updated_at FROM support_chat_sessions WHERE user_id=%s ORDER BY updated_at DESC,id DESC",
            (actor["user_id"],),
        )
        return {"items": list(cur.fetchall())}


@router.get("/{sid}")
def get_session(sid: int, actor: dict = Depends(traveler)):
    with db_cursor() as (_, cur):
        row = session(cur, sid, actor["user_id"])
        row["messages"] = history(cur, sid)
        return row


def _persist_turn(sid, owner, data):
    obj = data.object.model_dump(mode="json", exclude_none=True) if data.object else {}
    msg = {"text": data.text.strip(), "object": obj or None}
    signature = hashlib.sha256(dump([msg, data.confirm_token]).encode()).hexdigest()
    direct_handoff = human_request(msg["text"]) or urgent_hotel_request(msg["text"])
    direct_list = bool(order_list_category(msg["text"], obj))
    direct_guidance = (order_deletion_request(msg["text"]) or product_overview_request(msg["text"], obj)
                       or order_cancellation_request(msg["text"]) or human_hours_request(msg["text"]))
    if data.confirm_token or direct_handoff or direct_list or direct_guidance:
        semantic, model_trace = {}, []
    else:
        with db_cursor() as (_, preview_cur):
            active = (session(preview_cur, sid, owner)["state"].get("active") or {}).get("title")
        semantic, model_trace = interpret(msg["text"], active)
    with db_cursor(read_committed=True) as (_, cur):
        record = session(cur, sid, owner, True)
        cur.execute(
            "SELECT id,request_hash FROM support_chat_turns WHERE session_id=%s AND request_key=%s",
            (sid, data.request_key),
        )
        previous = cur.fetchone()
        if previous:
            if signature != previous["request_hash"]:
                raise conflict("此请求编号已用于其他消息")
            return previous["id"]
        cur.execute(
            "SELECT id FROM support_chat_turns WHERE session_id=%s AND response IS NULL ORDER BY id LIMIT 1",
            (sid,),
        )
        pending = cur.fetchone()
        if pending:
            return ("pending", pending["id"])
        trace_id = uuid4().hex
        recent = history(cur, sid, 8)
        if semantic is None:
            ticket_id = open_ticket(cur, owner, "service", "模型服务异常 · 人工接续",
                                    "请核对此轮咨询并回复旅客", record["state"]["context"].get("order_id"),
                                    {"session_id": sid, "message": msg, "state": record["state"]},
                                    "model:" + data.request_key)
            record["state"]["context"]["handoff_ticket_id"] = ticket_id
            outcome = {"state": record["state"], "answer": f"本轮已转人工跟进，工单 #{ticket_id}。您可以在这里继续发送消息。",
                       "card": None, "route": "handoff", "result": {"ticket_id": ticket_id}, "trace": model_trace}
        else:
            outcome = graph.invoke(
            {
                "owner": owner,
                "session_id": sid,
                "cur": cur,
                "text": msg["text"],
                "obj": obj,
                "key": data.request_key,
                "token": data.confirm_token or "",
                "history": recent,
                "state": record["state"],
                "semantic": semantic,
            }
        )
        state = outcome["state"]
        task = state.get("active") or {}
        draft = {
            "text": outcome["answer"],
            "card": outcome.get("card"),
            "state": state,
            "trace_id": trace_id,
            "route": outcome["route"],
            "flow": task.get("title"),
            "waiting": task.get("waiting"),
            "model_done": bool(model_trace) or direct_handoff or direct_list or direct_guidance,
            **{
                k: v
                for k, v in outcome.get("result", {}).items()
                if k in ("ticket_id", "refund_request_id")
            },
        }
        cur.execute(
            "INSERT INTO support_chat_turns(session_id,request_key,request_hash,trace_id,message,draft,trace) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s)",
            (
                sid,
                data.request_key,
                signature,
                trace_id,
                dump(msg),
                dump(draft),
                dump(outcome["trace"] + model_trace if semantic is not None else model_trace),
            ),
        )
        tid = cur.lastrowid
        title = (msg["text"] or "业务卡片咨询")[:48] if not recent else record["title"]
        cur.execute(
            "UPDATE support_chat_sessions SET title=%s,state=%s,updated_at=CURRENT_TIMESTAMP(6) WHERE id=%s",
            (title, dump(state), sid),
        )
        return tid


def _deliver(sid, owner, tid):
    with db_cursor() as (_, cur):
        # The row is local to this turn. Independent sessions can continue during external calls.
        cur.execute(
            "SELECT id,message,draft,response,trace FROM support_chat_turns WHERE id=%s AND session_id=%s FOR UPDATE",
            (tid, sid),
        )
        row = cur.fetchone()
        if row["response"]:
            return unpack(row["response"])
        draft = unpack(row["draft"])
        reply, models = (draft["text"], []) if draft.get("model_done") else compose(draft)
        trace = unpack(row["trace"]) + models
        result = {
            k: v for k, v in draft.items() if k not in ("route", "flow", "waiting", "model_done")
        }
        if reply is None:
            existing = result.get("ticket_id")
            if not existing:
                context = {
                    "session_id": sid,
                    "message": unpack(row["message"]),
                    "state": draft["state"],
                    "checked": draft["text"],
                    "history": history(cur, sid, 8),
                    "trace_id": draft["trace_id"],
                    "next_step": "人工复核并答复旅客",
                }
                existing = open_ticket(
                    cur,
                    owner,
                    "service",
                    "模型服务异常 · 人工接续",
                    "请核对此轮咨询并回复旅客",
                    draft["state"]["context"].get("order_id"),
                    context,
                    "model:" + draft["trace_id"],
                )
                result["ticket_id"] = existing
            result["state"]["context"]["handoff_ticket_id"] = existing
            cur.execute("UPDATE support_chat_sessions SET state=%s WHERE id=%s",
                        (dump(result["state"]), sid))
            reply = (
                draft["text"] + f"\n本轮已转人工跟进，工单 #{existing}。您可以在这里继续发送消息。"
            )
            trace.append({"node": "handoff", "status": "ok", "ticket_id": existing})
        result["text"] = reply
        trace.append(
            {"node": "reply", "status": "ok", "text": reply, "flow": draft["flow"]}
        )
        cur.execute(
            "UPDATE support_chat_turns SET response=%s,trace=%s WHERE id=%s",
            (dump(result), dump(trace), tid),
        )
        return result


def reply_turn(sid, owner, data):
    try:
        row = _persist_turn(sid, owner, data)
        while isinstance(row, tuple):
            _deliver(sid, owner, row[1])
            row = _persist_turn(sid, owner, data)
        return _deliver(sid, owner, row)
    except (MySQLError, TimeoutError) as exc:
        logger.warning("会话 %s 保存或提交异常 %s", sid, type(exc).__name__)
        # A commit acknowledgment can be lost. Resolve by persisted request key before reporting failure.
        try:
            with db_cursor() as (_, cur):
                session(cur, sid, owner)
                cur.execute(
                    "SELECT id FROM support_chat_turns WHERE session_id=%s AND request_key=%s",
                    (sid, data.request_key),
                )
                committed = cur.fetchone()
            if committed:
                return _deliver(sid, owner, committed["id"])
        except (MySQLError, TimeoutError):
            pass
        raise HTTPException(
            503, "暂时无法确认本次状态。请保留原消息并点重试，系统会核对已受理的申请。"
        ) from exc


def human_active(sid, owner):
    with db_cursor() as (_, cur):
        state = session(cur, sid, owner)["state"]
        ticket_id = state.get("context", {}).get("handoff_ticket_id")
        if not ticket_id:
            return False
        cur.execute("SELECT status FROM cs_tickets WHERE id=%s AND user_id=%s", (ticket_id, owner))
        ticket = cur.fetchone()
        return bool(ticket and ticket["status"] in ("open", "claimed"))


@router.post("/{sid}/messages")
def post_message(
    sid: int, data: Message, request: Request, actor: dict = Depends(traveler)
):
    if human_active(sid, actor["user_id"]):
        raise HTTPException(409, "人工客服正在接管本次会话，请刷新后在原对话框继续发送。")
    result = reply_turn(sid, actor["user_id"], data)
    if not data.stream and "text/event-stream" not in request.headers.get("accept", ""):
        return result

    async def events():
        for char in result["text"]:
            yield "event: delta\ndata: " + dump({"text": char}) + "\n\n"
            await asyncio.sleep(0.006)
        yield "event: done\ndata: " + dump(result) + "\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
