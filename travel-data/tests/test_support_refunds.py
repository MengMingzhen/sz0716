"""Use SUPPORT_INTEGRATION=1 against disposable MySQL seeded with the support accounts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
import os
from uuid import uuid4

from fastapi import HTTPException
import pytest

from app import support_refunds as refunds
from app.database import db_cursor, fetch_all, fetch_one

integration = pytest.mark.skipif(os.getenv("SUPPORT_INTEGRATION") != "1", reason="requires isolated support schema")


def test_allocate_without_losing_or_duplicating_a_cent():
    assert refunds._allocate(Decimal("1.00"), {3: 1, 1: 1, 2: 1}) == {
        1: Decimal(".34"), 2: Decimal(".33"), 3: Decimal(".33")}
    assert refunds._allocate(Decimal(".01"), {2: 3, 3: 5, 1: 0}) == {1: 0, 2: 0, 3: Decimal(".01")}


@pytest.fixture
def scenario(monkeypatch):
    clock = [datetime(2031, 4, 1, 12)]
    monkeypatch.setattr(refunds, "local_now", lambda: clock[0])
    marker = uuid4().hex
    with db_cursor() as (_, cur):
        cur.execute("SELECT user_id FROM cs_accounts WHERE username='traveler'")
        user = cur.fetchone()["user_id"]
        cur.execute("SELECT id FROM cs_accounts WHERE username='staff'")
        staff = cur.fetchone()["id"]
        cur.execute("""INSERT INTO orders(order_no,user_id,order_type_code,status_code,currency_code,
                       goods_amount,coupon_discount_amount,payable_amount,paid_amount,source_channel_code,paid_at)
                       VALUES (%s,%s,'scenic_ticket','paid','CNY',200,40,160,160,'app',%s)""",
                    ("TEST" + marker, user, clock[0]))
        order = cur.lastrowid
        items = []
        for i in range(2):
            cur.execute("""INSERT INTO order_items(order_id,user_id,product_type_code,product_id,
                           product_name,sale_amount,status_code) VALUES(%s,%s,'scenic_ticket',1,%s,100,'paid')""",
                        (order, user, "验收票" + str(i + 1)))
            items.append(cur.lastrowid)
        cur.execute("""INSERT INTO payments(payment_no,order_id,user_id,payment_method_code,currency_code,
                       amount,status_code,paid_at) VALUES(%s,%s,%s,'alipay','CNY',160,'success',%s)""",
                    ("PAY" + marker, order, user, clock[0]))
        cur.execute("SELECT id FROM coupon_templates WHERE applicable_product_type='scenic_ticket' LIMIT 1")
        template = cur.fetchone()["id"]
        expires = clock[0] + timedelta(days=1)
        cur.execute("""INSERT INTO user_coupons(template_id,user_id,coupon_code,currency_code,discount_amount,
                       valid_from,valid_until,status_code,used_at) VALUES(%s,%s,%s,'CNY',40,%s,%s,'used',%s)""",
                    (template, user, marker, clock[0] - timedelta(days=1), expires, clock[0]))
        cur.execute("""INSERT INTO order_coupon_usages(order_id,user_id,template_id,user_coupon_id,
                       order_type_code,discount_amount) VALUES(%s,%s,%s,%s,'scenic_ticket',40)""",
                    (order, user, template, cur.lastrowid))
        usage = cur.lastrowid
    # Advancing this fixture clock must never advance unrelated demo applications.
    def candidates_for_this_order(sql, params):
        return [row for row in fetch_all(sql, params) if row["order_id"] == order]
    monkeypatch.setattr(refunds, "fetch_all", candidates_for_this_order)
    return user, order, items, staff, clock, usage, expires


def apply(user, order, item, amount, kind="full", key=None):
    with db_cursor() as (_, cur):
        return refunds.create_application(cur, user, order, item, amount, "行程调整", kind, key or uuid4().hex, {})


def claim(ticket, staff):
    with db_cursor() as (_, cur):
        cur.execute("UPDATE cs_tickets SET staff_id=%s,status='claimed' WHERE id=%s AND status='open'", (staff, ticket))


def returned(usage):
    return fetch_one("""SELECT uc.* FROM cs_coupon_returns r JOIN user_coupons uc
                        ON uc.id=r.returned_coupon_id WHERE r.usage_id=%s""", (usage,))


@integration
@pytest.mark.parametrize("expire", [False, True])
def test_full_refund_cash_coupon_and_retry(scenario, expire):
    user, order, items, staff, clock, usage, expires = scenario
    assert [r["remaining"] for r in refunds.quote(user, order)] == [80, 80]
    with pytest.raises(HTTPException):
        apply(user, order, items[0], 100)
    key = uuid4().hex
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, replayed = pool.map(lambda _: apply(user, order, items[0], 80, key=key), range(2))
    assert first == replayed
    assert first["deadline"] == "2031-04-03T12:00:00+08:00"
    claim(first["ticket_id"], staff)
    assert refunds.review(first["ticket_id"], staff, True, "资料相符")["status"] == "approved"
    assert returned(usage) is None
    refunds.process_due()
    assert refunds.snapshot(first["refund_request_id"])["status"] == "success"
    assert returned(usage) is None
    assert [r["remaining"] for r in refunds.quote(user, order)] == [0, 80]
    partial = apply(user, order, items[1], 30, "partial")
    claim(partial["ticket_id"], staff)
    refunds.review(partial["ticket_id"], staff, True, "资料相符")
    refunds.process_due()
    assert returned(usage) is None
    last = apply(user, order, items[1], 50)
    if expire:
        clock[0] += timedelta(hours=48)
        refunds.process_due()
        assert refunds.snapshot(last["refund_request_id"])["status"] == "pending"
        assert returned(usage) is None
        claim(last["ticket_id"], staff)
        refunds.review(last["ticket_id"], staff, True, "人工审核通过")
    else:
        claim(last["ticket_id"], staff)
        refunds.review(last["ticket_id"], staff, True, "凭证有效")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: refunds.process_due(), range(2)))
    assert refunds.snapshot(last["refund_request_id"])["status"] == "success"
    refund = fetch_one("SELECT COUNT(*) n,SUM(amount) total FROM refund_records WHERE order_id=%s", (order,))
    assert refund == {"n": 3, "total": Decimal("160")}
    coupon = returned(usage)
    assert coupon["valid_until"] == expires
    assert coupon["status_code"] == ("expired" if expire else "available")
    assert refunds.snapshot(last["refund_request_id"])["reviewer_id"] == staff
    refunds.process_due()
    assert returned(usage)["id"] == coupon["id"]
    assert [r["remaining"] for r in refunds.quote(user, order)] == [0, 0]


@integration
def test_single_review_deadline_and_interrupted_payout(scenario, monkeypatch):
    user, order, items, staff, clock, usage, _ = scenario
    first = apply(user, order, items[0], 80)
    claim(first["ticket_id"], staff)
    clock[0] += timedelta(hours=48) - timedelta(seconds=1)

    def reject():
        try:
            return refunds.review(first["ticket_id"], staff, False, "未提供凭证")["status"]
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: reject(), range(2)))
    assert sorted(map(str, outcomes)) == ["409", "rejected"]
    assert refunds.snapshot(first["refund_request_id"])["review_reason"] == "未提供凭证"
    assert refunds.quote(user, order)[0]["remaining"] == 80
    second = apply(user, order, items[0], 80)
    claim(second["ticket_id"], staff)
    clock[0] += timedelta(hours=48)
    refunds.process_due()
    refunds.process_due()
    assert refunds.snapshot(second["refund_request_id"])["status"] == "pending"
    assert fetch_one("SELECT COUNT(*) n FROM cs_audit WHERE ticket_id=%s AND action='refund_escalated'", (second["ticket_id"],))["n"] == 1
    decision = refunds.review(second["ticket_id"], staff, True, "超时后人工审核通过")
    assert decision["status"] == "approved" and decision["reviewer_id"] == staff
    from app import support_tickets
    with monkeypatch.context() as patch:
        def fail_after_cash_insert(*args, **kwargs):
            raise RuntimeError("模拟事务中断")
        patch.setattr(support_tickets, "audit", fail_after_cash_insert)
        refunds.process_due()
    assert refunds.snapshot(second["refund_request_id"])["status"] == "approved"
    assert fetch_one("SELECT COUNT(*) n FROM refund_records WHERE order_id=%s", (order,))["n"] == 0
    refunds.process_due()
    assert refunds.snapshot(second["refund_request_id"])["status"] == "success"
    assert returned(usage) is None


@integration
def test_historical_partial_refunds_limit_cash_and_require_payout_evidence(scenario):
    user, order, items, staff, _, usage, _ = scenario
    with db_cursor() as (_, cur):
        # Older imports may carry a partial refunded status and only summary amounts.
        cur.execute("UPDATE order_items SET status_code='refunded',refunded_amount=25 WHERE id=%s", (items[0],))
        cur.execute("UPDATE orders SET refunded_amount=25 WHERE id=%s", (order,))
    assert [r["remaining"] for r in refunds.quote(user, order)] == [55, 80]
    for item, amount in zip(items, (55, 80)):
        row = apply(user, order, item, amount)
        claim(row["ticket_id"], staff)
        refunds.review(row["ticket_id"], staff, True, "与历史实付核对")
        refunds.process_due()
    assert fetch_one("SELECT refunded_amount FROM orders WHERE id=%s", (order,))["refunded_amount"] == 160
    assert returned(usage) is None


@integration
def test_overdue_refund_can_be_rejected_without_payout(scenario):
    user, order, items, staff, clock, usage, _ = scenario
    request = apply(user, order, items[0], 80)
    claim(request["ticket_id"], staff)
    clock[0] += timedelta(hours=48)
    refunds.process_due()
    assert refunds.snapshot(request["refund_request_id"])["status"] == "pending"
    assert refunds.review(request["ticket_id"], staff, False, "人工核实不符合条件")["status"] == "rejected"
    refunds.process_due()
    assert fetch_one("SELECT COUNT(*) n FROM refund_records WHERE order_id=%s", (order,))["n"] == 0
    assert returned(usage) is None


@integration
def test_legacy_route_in_support_database_checks_identity_and_retries(scenario, client):
    from app.support_auth import COOKIE, token_hash
    user, order, items, staff, _, _, _ = scenario
    path = f"/api/v1/orders/{order}/items/{items[0]}/refund-requests"
    headers = {"X-User-Id": str(user), "Idempotency-Key": uuid4().hex}
    data = {"requestedAmount": 40, "reason": "行程调整"}
    assert client.post(path, headers=headers, json=data).status_code == 401
    for role, expected in (("staff", 403), ("traveler", 200)):
        token = uuid4().hex
        with db_cursor() as (_, cur):
            cur.execute("""INSERT INTO cs_logins(token_hash,account_id,expires_at)
                           SELECT %s,id,%s FROM cs_accounts WHERE username=%s""",
                        (token_hash(token), datetime.now() + timedelta(days=1), role))
        response = client.post(path, headers={**headers, "Cookie": f"{COOKIE}={token}"}, json=data)
        assert response.status_code == expected, response.text
    repeated = client.post(path, headers={**headers, "Cookie": f"{COOKIE}={token}"}, json=data)
    assert repeated.json() == response.json()
    row = refunds.snapshot(response.json()["refundRequestId"])
    assert row["ticket_id"] and row["status"] == "pending"
