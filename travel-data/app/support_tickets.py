import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from .database import db_cursor, fetch_all
from .errors import bad_request, conflict, forbidden, not_found
from .support_auth import participant, staff
from .utils import LOCAL_TZ, local_now
from datetime import datetime

router = APIRouter(prefix="/api/support/tickets")


def audit(cur, ticket_id, account_id, action, detail):
    cur.execute("INSERT INTO cs_audit(ticket_id,account_id,action,detail) VALUES (%s,%s,%s,%s)",
                (ticket_id, account_id, action, detail))


def open_ticket(cur, user_id, kind, title, description, order_id, context, request_key, refund_id=None):
    if order_id:
        cur.execute("SELECT id FROM orders WHERE id=%s AND user_id=%s", (order_id,user_id))
        if not cur.fetchone():
            raise not_found("订单不存在")
    cur.execute(
        "INSERT INTO cs_tickets(user_id,kind,title,description,order_id,context,request_key,refund_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)",
        (user_id,kind,title[:200],description,order_id,json.dumps(context,ensure_ascii=False,default=str),request_key,refund_id))
    ticket_id = cur.lastrowid
    if cur.rowcount == 1:
        audit(cur,ticket_id,None,"created",description)
    return ticket_id


def load_ticket(cur, ticket_id, actor, lock=False):
    cur.execute("SELECT * FROM cs_tickets WHERE id=%s" + (" FOR UPDATE" if lock else ""), (ticket_id,))
    row = cur.fetchone()
    if not row or (actor["role"] == "traveler" and row["user_id"] != actor["user_id"]):
        raise not_found("工单不存在")
    if actor["role"] == "staff" and row["staff_id"] not in (None,actor["id"]):
        raise forbidden("此工单已由其他客服领取")
    return row


def assert_assigned(ticket, actor):
    if actor["role"] == "staff" and ticket["staff_id"] != actor["id"]:
        raise conflict("请先领取工单")


def public_ticket(row, actor):
    from .support_refunds import snapshot
    row.pop("request_key", None)
    row["context"] = json.loads(row["context"]) if isinstance(row["context"], str) else row["context"]
    row["priority"] = "urgent" if (row["context"] or {}).get("priority") == "urgent" else "normal"
    row["service_group"] = (row["context"] or {}).get("service_group", "refund" if row["refund_id"] else "general")
    if row["refund_id"]:
        row["refund"] = snapshot(row["refund_id"])
        refund = row["refund"]
        refund["escalated"] = (refund["status"] == "pending" and
            datetime.fromisoformat(refund["deadline"]) <= local_now().replace(tzinfo=LOCAL_TZ))
        if refund["escalated"]:
            row["priority"] = "urgent"
    if actor["role"] == "traveler":
        row.pop("staff_id",None)
        row.pop("context",None)
        if row["refund_id"]:
            row["status"] = "closed" if row["status"] == "closed" else "open"
            if row.get("refund"):
                row["refund"] = {k:v for k,v in row["refund"].items() if k in {
                    "status","amount","reason","review_reason","deadline","refund_no","refund_request_no",
                    "refund_type","coupon_status","coupon_result","refunded_at","coupon_returns","coupon_message","escalated"}}
    return row


UNREAD = "(SELECT COUNT(*) FROM cs_messages m WHERE m.ticket_id=t.id AND m.sender_id<>%s AND m.read_at IS NULL)"


@router.get("")
def list_tickets(actor: dict = Depends(participant)):
    if actor["role"] == "traveler":
        cond, identity = "t.user_id=%s", actor["user_id"]
    else:
        cond, identity = "(t.staff_id IS NULL OR t.staff_id=%s)", actor["id"]
    rows = fetch_all(f"SELECT t.*,{UNREAD} AS unread_count FROM cs_tickets t WHERE {cond} "
                     "ORDER BY t.updated_at DESC,t.id DESC", (actor["id"],identity))
    tickets = [public_ticket(row,actor) for row in rows]
    if actor["role"] == "staff":
        tickets.sort(key=lambda ticket: ticket["status"] != "closed" and ticket["priority"] == "urgent", reverse=True)
    return tickets


@router.get("/{ticket_id}")
def detail(ticket_id: int, actor: dict = Depends(participant)):
    with db_cursor() as (_, cur):
        row = load_ticket(cur,ticket_id,actor)
        cur.execute("SELECT id,body,sender_id,request_key,created_at,read_at FROM cs_messages WHERE ticket_id=%s ORDER BY id", (ticket_id,))
        row["messages"] = cur.fetchall()
        row["unread_count"] = sum(m["sender_id"] != actor["id"] and not m["read_at"] for m in row["messages"])
        if actor["role"] == "staff":
            cur.execute("SELECT account_id,action,detail,created_at FROM cs_audit WHERE ticket_id=%s ORDER BY id", (ticket_id,))
            row["audit"] = cur.fetchall()
    return public_ticket(row, actor)


@router.post("/{ticket_id}/claim")
def claim(ticket_id: int, actor: dict = Depends(staff)):
    with db_cursor() as (_,cur):
        cur.execute("UPDATE cs_tickets SET staff_id=%s,status='claimed' WHERE id=%s AND status='open' AND staff_id IS NULL",
                    (actor["id"],ticket_id))
        if cur.rowcount:
            audit(cur,ticket_id,actor["id"],"claim","领取工单")
        else:
            cur.execute("SELECT staff_id,status FROM cs_tickets WHERE id=%s", (ticket_id,))
            found = cur.fetchone()
            if not found:
                raise not_found("工单不存在")
            if found["staff_id"] != actor["id"] or found["status"] != "claimed":
                raise conflict("该工单已领取或结单")
    return {"ok": True}


class Message(BaseModel):
    body: str = Field(min_length=1, max_length=8000)
    request_key: str = Field(min_length=1,max_length=120)


@router.post("/{ticket_id}/messages")
def send(ticket_id: int, payload: Message, actor: dict = Depends(participant)):
    body = payload.body.strip()
    if not body:
        raise bad_request("请输入留言")
    with db_cursor() as (_,cur):
        row = load_ticket(cur,ticket_id,actor,lock=True)
        assert_assigned(row,actor)
        cur.execute("SELECT id,body FROM cs_messages WHERE ticket_id=%s AND sender_id=%s AND request_key=%s",
                    (ticket_id,actor["id"],payload.request_key))
        previous = cur.fetchone()
        if previous:
            if previous["body"] != body:
                raise conflict("重试的留言内容不一致")
            return {"id":previous["id"]}
        if row["status"] == "closed":
            raise conflict("工单已结束")
        cur.execute("INSERT INTO cs_messages(ticket_id,sender_id,body,request_key) VALUES (%s,%s,%s,%s)",
                    (ticket_id,actor["id"],body,payload.request_key))
        message_id = cur.lastrowid
        cur.execute("UPDATE cs_tickets SET updated_at=%s WHERE id=%s",(local_now(),ticket_id))
        audit(cur,ticket_id,actor["id"],"message",f"留言 {message_id}")
    return {"id":message_id}


class ReadMessages(BaseModel):
    ids: list[int] = Field(max_length=500)


@router.post("/{ticket_id}/read")
def read(ticket_id: int, data: ReadMessages, actor: dict = Depends(participant)):
    with db_cursor() as (_,cur):
        row = load_ticket(cur,ticket_id,actor,lock=True)
        assert_assigned(row,actor)
        if data.ids:
            marks = ",".join(["%s"] * len(data.ids))
            cur.execute(f"UPDATE cs_messages SET read_at=%s WHERE ticket_id=%s AND sender_id<>%s "
                        f"AND read_at IS NULL AND id IN ({marks})",(local_now(),ticket_id,actor["id"],*data.ids))
    return {"ok":True}


class Resolution(BaseModel):
    reason: str = Field(min_length=1,max_length=2000)


class Review(BaseModel):
    approve: bool
    reason: str = Field(default="",max_length=2000)


@router.post("/{ticket_id}/review")
def approve(ticket_id: int, data: Review, actor: dict = Depends(staff)):
    from .support_refunds import review
    if not data.approve and not data.reason.strip():
        raise bad_request("请填写驳回原因")
    return review(ticket_id,actor["id"],data.approve,data.reason.strip())


@router.post("/{ticket_id}/close")
def close(ticket_id: int, data: Resolution, actor: dict = Depends(staff)):
    with db_cursor() as (_,cur):
        row = load_ticket(cur,ticket_id,actor,lock=True)
        assert_assigned(row,actor)
        if row["refund_id"]:
            raise conflict("请在退款审核区处理退款")
        reason = data.reason.strip()
        if not reason:
            raise bad_request("请填写处理结果")
        if row["status"] != "closed":
            cur.execute("INSERT INTO cs_messages(ticket_id,sender_id,body,request_key) VALUES (%s,%s,%s,'close-result')",
                        (ticket_id,actor["id"],reason))
            cur.execute("UPDATE cs_tickets SET status='closed' WHERE id=%s",(ticket_id,))
            audit(cur,ticket_id,actor["id"],"close",reason)
    return {"ok":True}
