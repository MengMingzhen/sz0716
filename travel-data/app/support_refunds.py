"""Cash refunds share the original order, payment and refund ledgers."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation
import logging
from uuid import uuid4

from .database import db_cursor, fetch_all
from .errors import bad_request, conflict, forbidden, not_found
from .utils import LOCAL_TZ, local_now

CENT = Decimal("0.01")
REFUNDABLE = {"paid", "ticketed", "completed", "refunded"}
logger = logging.getLogger(__name__)


def _allocate(paid, weights):
    """Largest-remainder allocation in whole cents, with item ID as the tie breaker."""
    cents = int(paid * 100)
    weights = {key: int(value * 100) for key, value in weights.items()}
    total = sum(weights.values())
    if not total:
        return {key: Decimal(0) for key in weights}
    quotients = {key: divmod(cents * weight, total) for key, weight in weights.items()}
    leftover = cents - sum(q for q, _ in quotients.values())
    extra = set(sorted(weights, key=lambda key: (-quotients[key][1], key))[:leftover])
    return {key: CENT * (q + (key in extra)) for key, (q, _) in quotients.items()}


def _order(cur, order_id, user_id, lock):
    cur.execute("SELECT * FROM orders WHERE id=%s AND user_id=%s" + lock, (order_id, user_id))
    order = cur.fetchone()
    if order is None:
        raise not_found("订单不存在")
    return order


def _balances(cur, order, lock="", exclude=None):
    # Locking reads see concurrent commits even when a caller already opened a
    # REPEATABLE READ snapshot before acquiring this order's serialization lock.
    order_id = order["id"]
    cur.execute("SELECT * FROM order_items WHERE order_id=%s ORDER BY id" + lock, (order_id,))
    items = cur.fetchall()
    weights = {item["id"]: item["sale_amount"] for item in items}
    for table in ("order_coupon_usages", "order_promotion_details"):
        cur.execute(f"SELECT order_item_id,discount_amount FROM {table} "
                    "WHERE order_id=%s AND order_item_id IS NOT NULL" + lock, (order_id,))
        for row in cur.fetchall():
            key = row["order_item_id"]
            weights[key] = max(0, weights[key] - row["discount_amount"])
    paid = order["paid_amount"] or Decimal(0)
    shares = _allocate(paid, weights)
    cur.execute("SELECT order_item_id,amount FROM refund_records "
                "WHERE order_id=%s AND status_code='success'" + lock, (order_id,))
    records = {key: Decimal(0) for key in weights}
    for row in cur.fetchall():
        records[row["order_item_id"]] += row["amount"]
    # Older imports can have summary figures without a corresponding record.
    refunded = {i["id"]: max(i["refunded_amount"] or 0, records[i["id"]]) for i in items}
    order_refunded = max(order["refunded_amount"] or 0, sum(refunded.values()))
    cur.execute("SELECT id,order_item_id,requested_amount,approved_amount FROM refund_requests "
                "WHERE order_id=%s AND status_code IN ('pending','approved')" + lock, (order_id,))
    pending = [r for r in cur.fetchall() if r["id"] != exclude]
    reserved = sum(r["approved_amount"] if r["approved_amount"] is not None else r["requested_amount"] for r in pending)
    occupied = {r["order_item_id"] for r in pending}
    rows = []
    for i in items:
        key = i["id"]
        available = max(0, min(shares[key] - refunded[key], paid - order_refunded - reserved))
        if key in occupied or i["status_code"] not in REFUNDABLE:
            available = 0
        rows.append({"item_id": key, "name": i["product_name"], "paid": shares[key],
                     "remaining": available, "refunded": refunded[key], "status": i["status_code"],
                     "in_progress": key in occupied, "cash_refunded": records[key]})
    return rows, order_refunded


def quote(user_id, order_id):
    with db_cursor() as (_, cur):
        rows, _ = _balances(cur, _order(cur, order_id, user_id, ""))
        return [{**r, **{k: float(r[k]) for k in ("paid", "remaining", "refunded", "cash_refunded")}} for r in rows]


def _snapshot(cur, refund_id, lock=""):
    cur.execute("""
        SELECT r.id AS refund_request_id,r.refund_request_no AS refund_no,r.order_id,
               r.order_item_id AS item_id,r.requested_amount AS amount,r.status_code AS status,
               r.requested_at,m.deadline,m.reason,m.refund_type,m.reviewer_id,m.review_reason,
               m.reviewed_at,t.id AS ticket_id,p.refund_no AS payout_no,p.processed_at AS paid_at
        FROM refund_requests r JOIN cs_refunds m ON m.refund_id=r.id
        JOIN cs_tickets t ON t.refund_id=r.id
        LEFT JOIN refund_records p ON p.refund_request_id=r.id AND p.status_code='success'
        WHERE r.id=%s""" + lock, (refund_id,))
    row = cur.fetchone()
    if row is None:
        raise not_found("退款申请不存在")
    cur.execute("""SELECT u.user_coupon_id,cr.returned_coupon_id,uc.valid_until,uc.status_code
                   FROM order_coupon_usages u LEFT JOIN cs_coupon_returns cr ON cr.usage_id=u.id
                   LEFT JOIN user_coupons uc ON uc.id=cr.returned_coupon_id
                   WHERE u.order_id=%s ORDER BY u.id""" + lock, (row["order_id"],))
    coupons = cur.fetchall()
    returns = []
    for coupon in coupons:
        if coupon["returned_coupon_id"] is not None:
            status = coupon["status_code"]
            if status == "available" and coupon["valid_until"] < local_now():
                status = "expired"
            returns.append({"coupon_id": coupon["returned_coupon_id"], "status": status,
                            "valid_until": coupon["valid_until"].replace(tzinfo=LOCAL_TZ).isoformat()})
    row["coupon_returns"] = returns
    if returns:
        labels = {"expired": "已过期", "available": "可使用", "used": "已使用"}
        row["coupon_message"] = "已返还" + "、".join(
            f"券 #{c['coupon_id']}（{labels[c['status']]}，原有效期至 {c['valid_until'][:10]}）" for c in returns)
    else:
        row["coupon_message"] = "整单实付全部退款到账后返券" if coupons else "本订单未使用优惠券"
    row["amount"] = float(row["amount"])
    row["refund_request_no"] = row["refund_no"]
    for field in ("deadline", "requested_at", "reviewed_at", "paid_at"):
        if row[field] is not None:
            row[field] = row[field].replace(tzinfo=LOCAL_TZ).isoformat()
    row["refunded_at"] = row["paid_at"]
    return row


def snapshot(refund_id):
    with db_cursor() as (_, cur):
        return _snapshot(cur, refund_id)


def _amount(value):
    try:
        result = Decimal(str(value))
        if result.is_finite() and 0 < result <= Decimal("9999999999.99") and result == result.quantize(CENT):
            return result
    except (ValueError, InvalidOperation):
        pass
    raise bad_request("退款金额必须大于零，且最多保留两位小数")


def _new_request(cur, order, item_id, amount, refund_type, now):
    rows, _ = _balances(cur, order, " FOR UPDATE")
    item = next((r for r in rows if r["item_id"] == item_id), None)
    if item is None:
        raise not_found("订单明细不存在")
    if item["in_progress"]:
        raise conflict("该订单明细存在进行中的退款申请")
    if amount > item["remaining"] or (refund_type == "full" and amount != item["remaining"]):
        raise conflict("申请金额与当前剩余可退实付金额不符，请重新确认")
    number = "RR" + uuid4().hex
    cur.execute("""
        INSERT INTO refund_requests(refund_request_no,order_id,order_item_id,user_id,
               requested_amount,status_code,requested_at,created_at,updated_at)
        VALUES (%s,%s,%s,%s,%s,'pending',%s,%s,%s)""",
        (number, order["id"], item_id, order["user_id"], amount, now, now, now))
    return cur.lastrowid, number, item


def create_application(cursor, user_id, order_id, item_id, amount, reason, refund_type, request_key, context):
    from .support_tickets import open_ticket

    amount = _amount(amount)
    reason = reason.strip()
    if not reason or refund_type not in {"full", "partial"}:
        raise bad_request("请确认退款原因及退款类型")
    if not request_key or len(request_key) > 160:
        raise bad_request("退款确认标识无效")
    order = _order(cursor, order_id, user_id, " FOR UPDATE")
    cursor.execute("SELECT refund_id FROM cs_refunds WHERE user_id=%s AND request_key=%s FOR UPDATE",
                   (user_id, request_key))
    previous = cursor.fetchone()
    if previous:
        row = _snapshot(cursor, previous["refund_id"], " FOR UPDATE")
        if (row["order_id"], row["item_id"], Decimal(str(row["amount"])), row["reason"], row["refund_type"]) != (
                order_id, item_id, amount, reason, refund_type):
            raise conflict("该确认标识已用于其他退款申请")
        return row
    now = local_now().replace(microsecond=0)
    refund_id, number, item = _new_request(cursor, order, item_id, amount, refund_type, now)
    cursor.execute("""
        INSERT INTO cs_refunds(refund_id,user_id,request_key,refund_type,reason,deadline)
        VALUES (%s,%s,%s,%s,%s,%s)""", (refund_id, user_id, request_key, refund_type, reason, now + timedelta(hours=48)))
    context = {**(context or {}), "item_id": item_id, "product_name": item["name"], "reason": reason,
               "refund_type": refund_type, "amount": float(amount), "refund_no": number}
    open_ticket(cursor, user_id, "refund", ("退款申请 · " + item["name"])[:200], reason,
                order_id, context, request_key, refund_id=refund_id)
    return _snapshot(cursor, refund_id, " FOR UPDATE")


def legacy_application(cur, user_id, order_id, item_id, amount, reason, request_key, support_enabled):
    if support_enabled:
        return create_application(cur, user_id, order_id, item_id, amount, reason, "partial", request_key, {})
    # The original data service can still run with only travel.sql installed.
    order = _order(cur, order_id, user_id, " FOR UPDATE")
    now = local_now()
    rid, number, _ = _new_request(cur, order, item_id, _amount(amount), "partial", now)
    return {"refund_request_id": rid, "refund_no": number, "order_id": order_id, "item_id": item_id,
            "amount": float(amount), "status": "pending", "requested_at": now.isoformat()}


def _decide(cur, row, approve, reason, account_id, now):
    from .support_tickets import audit

    status = "approved" if approve else "rejected"
    cur.execute("""UPDATE refund_requests SET status_code=%s,approved_amount=%s,processed_at=%s,
                   updated_at=%s WHERE id=%s""",
                (status, row["requested_amount"] if approve else None, now, now, row["id"]))
    cur.execute("UPDATE cs_refunds SET reviewer_id=%s,review_reason=%s,reviewed_at=%s WHERE refund_id=%s",
                (account_id, reason, now, row["id"]))
    if not approve:
        cur.execute("UPDATE cs_tickets SET status='closed' WHERE id=%s", (row["ticket_id"],))
    audit(cur, row["ticket_id"], account_id, "refund_" + status, reason)


def _review_row(cur, ticket_id):
    cur.execute("""SELECT r.id,r.order_id,r.user_id,r.requested_amount,r.status_code,m.deadline,
                   t.id AS ticket_id,t.status AS ticket_status,t.staff_id
                   FROM cs_tickets t JOIN refund_requests r ON r.id=t.refund_id
                   JOIN cs_refunds m ON m.refund_id=r.id WHERE t.id=%s FOR UPDATE""", (ticket_id,))
    row = cur.fetchone()
    if not row:
        raise not_found("退款工单不存在")
    return row


def review(ticket_id, account_id, approve: bool, reason: str):
    with db_cursor(read_committed=True) as (_, cur):
        row = _review_row(cur, ticket_id)
        if account_id is None or row["staff_id"] != account_id:
            raise forbidden("请先领取该退款工单")
        if row["status_code"] != "pending" or row["ticket_status"] != "claimed":
            raise conflict("该申请已有审核结果，请刷新查看")
        now = local_now()
        if now >= row["deadline"]:
            _escalate(cur, row)
        if not reason.strip() and not approve:
            raise bad_request("请填写驳回原因")
        _decide(cur, row, approve, reason.strip() or "客服审核通过", account_id, now)
        return _snapshot(cur, row["id"], " FOR UPDATE")


def _escalate(cur, row):
    """The ticket row is locked by _review_row; record one durable escalation."""
    from .support_tickets import audit
    cur.execute("SELECT id FROM cs_audit WHERE ticket_id=%s AND action='refund_escalated' LIMIT 1", (row["ticket_id"],))
    if not cur.fetchone():
        audit(cur, row["ticket_id"], None, "refund_escalated", "审核超过 48 小时，已升级人工优先处理，未自动批准")


def _return_coupons(cur, order_id, now):
    # Reissue the same entitlement so historical usage remains intact. The
    # original schema permits only one order_coupon_usages row per voucher ID.
    cur.execute("""SELECT u.id AS usage_id,u.user_coupon_id FROM order_coupon_usages u
                   LEFT JOIN cs_coupon_returns cr ON cr.usage_id=u.id
                   WHERE u.order_id=%s AND cr.usage_id IS NULL FOR UPDATE""", (order_id,))
    for usage in cur.fetchall():
        cur.execute("""
            INSERT INTO user_coupons(template_id,user_id,coupon_code,currency_code,min_spend_amount,
                   discount_amount,max_discount_amount,valid_from,valid_until,status_code,created_at,updated_at)
            SELECT template_id,user_id,%s,currency_code,min_spend_amount,discount_amount,
                   max_discount_amount,valid_from,valid_until,IF(valid_until < %s,'expired','available'),%s,%s
            FROM user_coupons WHERE id=%s""",
            ("RC" + uuid4().hex, now, now, now, usage["user_coupon_id"]))
        cur.execute("INSERT INTO cs_coupon_returns(usage_id,returned_coupon_id,returned_at) VALUES(%s,%s,%s)",
                    (usage["usage_id"], cur.lastrowid, now))


def _pay(cur, row, order, now):
    from .support_tickets import audit

    balances, total = _balances(cur, order, " FOR UPDATE", exclude=row["id"])
    item = next(i for i in balances if i["item_id"] == row["order_item_id"])
    amount = row["approved_amount"]
    if amount <= 0 or amount > item["remaining"]:
        raise conflict("历史退款金额与已批准金额不符，需要核对账目")
    cur.execute("""SELECT id FROM payments WHERE order_id=%s AND status_code='success'
                   ORDER BY id LIMIT 1""", (order["id"],))
    payment = cur.fetchone()
    cur.execute("""
        INSERT INTO refund_records(refund_no,refund_request_id,order_id,order_item_id,user_id,payment_id,
               currency_code,amount,status_code,processed_at,created_at,updated_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'success',%s,%s,%s)""",
        ("RF" + uuid4().hex, row["id"], order["id"], row["order_item_id"], order["user_id"],
         payment["id"] if payment else None, order["currency_code"], amount, now, now, now))
    item_total = item["refunded"] + amount
    cur.execute("""UPDATE order_items SET refunded_amount=%s,refunded_at=%s,
                   status_code=IF(%s,'refunded',status_code),updated_at=%s WHERE id=%s""",
                (item_total, now, item_total == item["paid"], now, item["item_id"]))
    cur.execute("UPDATE orders SET refunded_amount=%s,updated_at=%s WHERE id=%s",
                (total + amount, now, order["id"]))
    cur.execute("UPDATE refund_requests SET status_code='success',updated_at=%s WHERE id=%s",
                (now, row["id"]))
    cur.execute("UPDATE cs_tickets SET status='closed' WHERE id=%s", (row["ticket_id"],))
    # An inconsistent legacy over-refund on another line must not trigger a return.
    if total + amount == order["paid_amount"] and all(
        i["cash_refunded"] + (amount if i["item_id"] == item["item_id"] else 0) == i["paid"]
        for i in balances
    ):
        _return_coupons(cur, order["id"], now)
    audit(cur, row["ticket_id"], None, "refund_paid", f"模拟退款到账 {amount:.2f} 元")


def process_due():
    candidates = fetch_all("""
        SELECT r.id,r.order_id,r.user_id,t.id AS ticket_id
        FROM cs_refunds m JOIN refund_requests r ON r.id=m.refund_id
        JOIN cs_tickets t ON t.refund_id=r.id
        WHERE (r.status_code='pending' AND m.deadline<=%s AND NOT EXISTS
          (SELECT 1 FROM cs_audit a WHERE a.ticket_id=t.id AND a.action='refund_escalated'))
          OR r.status_code='approved'
        ORDER BY m.deadline,r.id""", (local_now(),))
    for candidate in candidates:
        try:
            with db_cursor(read_committed=True) as (_, cur):
                row = _review_row(cur, candidate["ticket_id"])
                now = local_now()
                if row["status_code"] == "pending" and now >= row["deadline"]:
                    _escalate(cur, row)
            # Commit the decision before simulating the transfer. A crashed worker
            # resumes approved rows and the payout transaction is all-or-nothing.
            with db_cursor(read_committed=True) as (_, cur):
                order = _order(cur, candidate["order_id"], candidate["user_id"], " FOR UPDATE")
                cur.execute("""SELECT r.*,t.id AS ticket_id FROM refund_requests r
                               JOIN cs_tickets t ON t.refund_id=r.id WHERE r.id=%s FOR UPDATE""", (candidate["id"],))
                row = cur.fetchone()
                if row["status_code"] == "approved":
                    _pay(cur, row, order, local_now())
        except Exception:
            logger.exception("退款任务失败，将在下一轮重试 refund_id=%s", candidate["id"])
